"""Refresh named resort services from OpenStreetMap."""

import json
import math
import unicodedata
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

from django.db import transaction

from .management.commands.refresh_accommodations import OVERPASS_URLS
from .models import ServiceStore


CATEGORIES = {
    'amenity': {'restaurant': 'Restaurant', 'cafe': 'Café', 'fast_food': 'Restauration rapide',
                'pharmacy': 'Pharmacie', 'doctors': 'Médecin', 'arts_centre': 'Centre culturel',
                'theatre': 'Théâtre', 'cinema': 'Cinéma'},
    'shop': {'sports': 'Magasin / Location', 'ski': 'Magasin / Location',
             'supermarket': 'Supermarché', 'convenience': 'Épicerie', 'bakery': 'Boulangerie'},
    'tourism': {'museum': 'Musée', 'gallery': 'Galerie', 'information': 'Office de tourisme'},
    'office': {'ski_school': 'École de ski'},
}


def normalized(value):
    return ''.join(c for c in unicodedata.normalize('NFKD', value.casefold()) if c.isascii() and c.isalnum())


def distance_km(lat, lon, other_lat, other_lon):
    return 111.2 * math.hypot(lat - other_lat, (lon - other_lon) * math.cos(math.radians(lat)))


def _download(stations):
    selectors = [
        f'nwr["{key}"~"^({"|".join(values)})$"]["name"](around:4500,{s.latitude},{s.longitude});'
        for s in stations for key, values in CATEGORIES.items()
    ]
    selectors += [
        f'nwr["{key}"]["name"](around:4500,{s.latitude},{s.longitude});'
        for s in stations for key in ('disused:amenity', 'disused:shop', 'disused:tourism', 'disused:office')
    ]
    query = '[out:json][timeout:90];(' + ''.join(selectors) + ');out center tags;'
    error = None
    for url in OVERPASS_URLS:
        try:
            request = Request(url, data=urlencode({'data': query}).encode(),
                              headers={'User-Agent': 'GrenobleSki/1.0 (https://grenobleski.fr)'})
            with urlopen(request, timeout=100) as response:
                raw = response.read(12_000_001)
            if len(raw) > 12_000_000:
                raise ValueError('OSM response too large')
            data = json.loads(raw)
            if data.get('remark') or not isinstance(data.get('elements'), list):
                raise ValueError('Incomplete OSM response')
            return data['elements']
        except (OSError, ValueError) as exc:
            error = exc
    raise ValueError('No complete service directory received') from error


def _address(tags):
    street = ' '.join(filter(None, (tags.get('addr:housenumber'), tags.get('addr:street'))))
    city = ' '.join(filter(None, (tags.get('addr:postcode'), tags.get('addr:city'))))
    return ', '.join(filter(None, (street, city)))[:255]


def refresh_services(stations, *, dry_run=False):
    if not stations:
        return 0, 0
    return reconcile_services(stations, _download(stations), dry_run=dry_run)


@transaction.atomic
def reconcile_services(stations, elements, *, dry_run=False):
    existing = list(ServiceStore.objects.filter(ski_station__in=stations))
    managed = {row.source_note.split(' | ', 1)[0]: row for row in existing if (row.source_note or '').startswith('OSM:')}
    by_name = {}
    for row in existing:
        by_name.setdefault((row.ski_station_id, normalized(row.name)), []).append(row)
    updated = removed = 0
    for element in elements:
        tags = element.get('tags') or {}
        elem_type, elem_id = element.get('type'), element.get('id')
        if elem_type not in {'node', 'way', 'relation'} or not isinstance(elem_id, int):
            continue
        key = f'OSM:{elem_type}/{elem_id}'
        row = managed.get(key)
        if any(f'disused:{tag}' in tags for tag in CATEGORIES) and not any(
            tags.get(tag) in allowed for tag, allowed in CATEGORIES.items()
        ):
            if row and row.pk:
                if not dry_run:
                    row.delete()
                removed += 1
            continue
        category = next((values[tags[tag]] for tag, values in CATEGORIES.items() if tags.get(tag) in values), None)
        name = (tags.get('name') or '').strip()
        point = element.get('center', element)
        if not category or not name or not normalized(name) or 'lat' not in point or 'lon' not in point:
            continue
        lat, lon = float(point['lat']), float(point['lon'])
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            continue
        nearest = min(stations, key=lambda s: distance_km(lat, lon, float(s.latitude), float(s.longitude)))
        station = row.ski_station if row else nearest
        matches = by_name.get((station.pk, normalized(name)), [])
        if row is None and len(matches) > 1:
            continue
        if row is None and matches and (matches[0].source_note or '').startswith('OSM:'):
            continue
        row = row or (matches[0] if matches else ServiceStore(ski_station=station))
        website = tags.get('contact:website') or tags.get('website') or ''
        if urlsplit(website).scheme not in {'http', 'https'} or len(website) > 200:
            website = ''
        row.name, row.type, row.latitude, row.longitude = name[:100], category, lat, lon
        row.address = _address(tags) or row.address
        row.website_url = website or row.website_url
        row.phone = (tags.get('contact:phone') or tags.get('phone') or '')[:40] or row.phone
        hours = tags.get('opening_hours', '')
        row.opening_hours = hours if 0 < len(hours) <= 100 else None
        row.source_note = f'{key} | https://www.openstreetmap.org/{elem_type}/{elem_id}'
        if not dry_run:
            row.save()
        by_name[(station.pk, normalized(name))] = [row]
        managed[key] = row
        updated += 1
    return updated, removed
