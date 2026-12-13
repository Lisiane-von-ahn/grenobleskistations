"""Import scheduled bus trips from the public Isère and M Réso GTFS feeds."""

import csv
import io
import statistics
import zipfile
from collections import defaultdict
from datetime import datetime, time, timedelta
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from django.db import transaction
from django.utils import timezone

from .models import BusLine
from .station_directory import distance_km

PARIS = ZoneInfo('Europe/Paris')
FEEDS = {
    'transaltitude': ('https://api.oura3.cityway.fr/dataflow/offre-tc/download?dataFormat=gtfs&provider=TRANSALTITUDE',
                      'https://transport.data.gouv.fr/datasets/desserte-des-stations-de-ski-iseroises-transaltitude-38'),
    'isere': ('https://api.oura3.cityway.fr/dataflow/offre-tc/download?dataFormat=gtfs&provider=ISERE',
              'https://transport.data.gouv.fr/datasets/reseau-interurbain-cars-region-isere-38-1'),
    'tougo': ('https://data.mobilites-m.fr/api/gtfs/GSV',
              'https://transport.data.gouv.fr/datasets/horaires-theoriques-du-reseau-tougo'),
    'tag': ('https://data.mobilites-m.fr/api/gtfs/SEM',
            'https://transport.data.gouv.fr/datasets/horaires-theoriques-du-reseau-tag'),
}
GRENOBLE = (45.191, 5.714)
# These regional buses start at the Bourg-d'Oisans interchange, not Grenoble.
BOURG_OISANS = (45.058427, 6.028627)
ORIGINS = {("Alpe d'Huez", 'T76'): BOURG_OISANS, ('Vaujany', 'T71'): BOURG_OISANS}
BUS_TYPES = {'3', '200', '201', '202', '700', '701', '702', '704', '705', '706', '707', '708', '709', '710', '711', '712'}
SEASONAL_DESTINATIONS = {
    'TA2A': 'Les 2 Alpes', 'TAAH': "Alpe d'Huez", 'TAGV': 'Gresse-en-Vercors',
    'TAVA': 'Vaujany', 'TAME': 'Autrans-Méaudre en Vercors', 'TALA': 'Lans-en-Vercors',
    'TACO': 'Villard-de-Lans / Corrençon', 'TAAU': 'Auris-en-Oisans', 'TAOZ': 'Oz 3300',
}
DAYS = 14
MAX_ZIP = 48_000_000


def rows(archive, name, optional=False):
    try:
        member = archive.getinfo(name + '.txt')
    except KeyError:
        if optional:
            return
        raise
    if member.file_size > 250_000_000:
        raise ValueError(f'GTFS {name} too large')
    with archive.open(member) as stream:
        yield from csv.DictReader(io.TextIOWrapper(stream, encoding='utf-8-sig', newline=''))


def service_days(archive, today):
    days = [today + timedelta(days=index) for index in range(DAYS)]
    active = defaultdict(set)
    flags = ('monday', 'tuesday', 'wednesday', 'thursday', 'friday', 'saturday', 'sunday')
    for row in rows(archive, 'calendar', optional=True):
        for day in days:
            key = day.strftime('%Y%m%d')
            if row['start_date'] <= key <= row['end_date'] and row[flags[day.weekday()]] == '1':
                active[row['service_id']].add(day)
    dates = {day.strftime('%Y%m%d'): day for day in days}
    for row in rows(archive, 'calendar_dates', optional=True):
        day = dates.get(row['date'])
        if day is not None:
            if row['exception_type'] == '1':
                active[row['service_id']].add(day)
            elif row['exception_type'] == '2':
                active[row['service_id']].discard(day)
    return active


def seconds(value):
    hour, minute, second = map(int, value.split(':'))
    if hour < 0 or not (0 <= minute < 60 and 0 <= second < 60):
        raise ValueError('Invalid GTFS time')
    return hour * 3600 + minute * 60 + second


def parse_feed(archive, stations, today, legacy, *, seasonal=False):
    names = {station.pk: station.name for station in stations}
    active = service_days(archive, today)
    if not any(active.values()):
        raise ValueError('No valid service in the next 14 days')
    routes = {r['route_id']: r['route_short_name'].strip() for r in rows(archive, 'routes')
              if r['route_type'] in BUS_TYPES and r['route_short_name'].strip()
              and not any('scol' in (r.get(field) or '').casefold() for field in ('network_id', 'route_desc', 'route_long_name'))}
    trips = {t['trip_id']: (routes[t['route_id']], active[t['service_id']])
             for t in rows(archive, 'trips') if t['route_id'] in routes and active[t['service_id']]}
    stops = {s['stop_id']: (s['stop_name'], float(s['stop_lat']), float(s['stop_lon']))
             for s in rows(archive, 'stops') if s.get('stop_lat') and s.get('stop_lon')}
    destinations = defaultdict(list)
    grenoble_stops = set()
    for stop_id, (_, lat, lon) in stops.items():
        if distance_km(lat, lon, *GRENOBLE) <= 0.8:
            grenoble_stops.add(stop_id)
        for station in stations:
            distance = distance_km(lat, lon, float(station.latitude), float(station.longitude))
            if distance <= 3:
                destinations[stop_id].append((station.pk, distance))
    legacy_origins = {}
    for key, line in legacy.items():
        if line.departure_latitude is not None and line.departure_longitude is not None:
            legacy_origins[key] = float(line.departure_latitude), float(line.departure_longitude)
    for station in stations:
        for (name, line), origin in ORIGINS.items():
            if station.name == name:
                legacy_origins[station.pk, line] = origin
    times = defaultdict(list)
    for row in rows(archive, 'stop_times'):
        if row['trip_id'] in trips and row['stop_id'] in stops:
            times[row['trip_id']].append(row)

    matches = defaultdict(list)
    for trip, path in times.items():
        line, dates = trips[trip]
        path.sort(key=lambda r: int(r['stop_sequence']))
        candidates = {}
        for end, row in enumerate(path):
            if row.get('drop_off_type') not in (None, '', '0') or not row.get('arrival_time'):
                continue
            for station_id, distance in destinations[row['stop_id']]:
                if station_id not in candidates or distance < candidates[station_id][0]:
                    candidates[station_id] = (distance, end)
        for station_id, (_, end) in candidates.items():
            if seasonal and SEASONAL_DESTINATIONS.get(line) != names[station_id]:
                continue
            origin = legacy_origins.get((station_id, line), GRENOBLE)
            for start, row in enumerate(path[:end]):
                stop_id = row['stop_id']
                if origin == GRENOBLE:
                    eligible = stop_id in grenoble_stops
                else:
                    eligible = distance_km(*stops[stop_id][1:], *origin) <= 0.8
                if not eligible or row.get('pickup_type') not in (None, '', '0') or not row.get('departure_time'):
                    continue
                departure, arrival = seconds(row['departure_time']), seconds(path[end]['arrival_time'])
                if 0 < arrival - departure <= 6 * 3600:
                    route = tuple(stops[item['stop_id']] for item in path[start:end + 1])
                    matches[station_id, line].append((dates, departure, arrival, route))
                    break
    return matches


def _fields(feed, paths, today):
    # First/last refer to one published operating day. The full dated schedule is in notes.
    endpoints = defaultdict(list)
    for path in paths:
        route = path[3]
        endpoints[route[0], route[-1]].append(path)
    paths = max(endpoints.values(), key=lambda group: sum(len(path[0]) for path in group))
    by_day = defaultdict(set)
    for dates, departure, _, _ in paths:
        for day in dates:
            actual = datetime.combine(day, time(), tzinfo=PARIS) + timedelta(seconds=departure)
            if today <= actual.date() < today + timedelta(days=DAYS):
                by_day[actual.date()].add(actual.time())
    if not by_day:
        return None
    first_day = min(by_day)
    departures = sorted(by_day[first_day])
    _, _, _, route = max(paths, key=lambda item: (len(item[0]), len(item[3])))
    stops = [
        {'name': name, 'latitude': lat, 'longitude': lon, 'order': index + 1,
         'kind': 'departure' if index == 0 else 'arrival' if index == len(route) - 1 else 'intermediate'}
        for index, (name, lat, lon) in enumerate(route)
    ]
    schedule = '\n'.join(
        f"{day:%d/%m/%Y} : " + ', '.join(t.strftime('%H:%M') for t in sorted(courses))
        for day, courses in sorted(by_day.items())
    )
    name, lat, lon = route[0]
    if distance_km(lat, lon, *BOURG_OISANS) <= 0.8:
        name = f"Bourg-d’Oisans · {name}"
    elif distance_km(lat, lon, *GRENOBLE) <= 0.8:
        name = f"Grenoble · {name}" if 'grenoble' not in name.casefold() else name
    return {
        'departure_stop': name[:100], 'arrival_stop': route[-1][0][:100],
        'departure_latitude': route[0][1], 'departure_longitude': route[0][2],
        'arrival_latitude': route[-1][1], 'arrival_longitude': route[-1][2],
        'detailed_route': stops, 'route_points': ' → '.join(name for name, _, _ in route)[:255],
        'first_departure': departures[0], 'last_departure': departures[-1],
        'frequency': f'{len(departures)} départ(s) le {first_day:%d/%m/%Y}',
        'travel_time': f'{round(statistics.median((a - d) / 60 for _, d, a, _ in paths))} min',
        'notes': f'GTFS:{feed} | Horaires théoriques (Europe/Paris)\n{schedule}',
        'next_departure_at': None, 'live_status': '', 'live_updated_at': None,
    }


def download(url):
    request = Request(url, headers={'User-Agent': 'GrenobleSki/1.0 (https://grenobleski.fr)'})
    with urlopen(request, timeout=60) as response:
        payload = response.read(MAX_ZIP + 1)
    if len(payload) > MAX_ZIP:
        raise ValueError('GTFS archive too large')
    return zipfile.ZipFile(io.BytesIO(payload))


def refresh_transit(stations, *, dry_run=False, report=print):
    today = timezone.now().astimezone(PARIS).date()
    existing = {(row.ski_station_id, row.bus_number): row for row in
                BusLine.objects.filter(ski_station__in=stations).order_by('-pk')}
    claimed = set()
    failures = 0
    for feed, (url, source) in FEEDS.items():
        try:
            with download(url) as archive:
                matches = parse_feed(archive, stations, today, existing, seasonal=feed == 'transaltitude')
        except (OSError, ValueError, KeyError, zipfile.BadZipFile) as exc:
            report(f'GTFS {feed}: unavailable ({type(exc).__name__}); existing rows retained')
            failures += 1
            continue
        with transaction.atomic():
            count = 0
            for key, paths in sorted(matches.items()):
                if key in claimed or len(key[1]) > 120:
                    continue
                fields = _fields(feed, paths, today)
                if fields is None:
                    continue
                row = existing.get(key) or BusLine(ski_station_id=key[0], bus_number=key[1])
                for name, value in fields.items():
                    setattr(row, name, value)
                if not row.itinerary_url:
                    row.itinerary_url = source
                if not dry_run:
                    row.save()
                claimed.add(key)
                count += 1
            if not dry_run:
                for key, row in existing.items():
                    if key not in claimed and (row.notes or '').startswith(f'GTFS:{feed} |'):
                        row.first_departure = row.last_departure = row.next_departure_at = None
                        row.frequency = row.travel_time = None
                        row.notes = f'GTFS:{feed} | Aucun horaire vérifié pour les 14 prochains jours.'
                        row.save(update_fields=['first_departure', 'last_departure', 'next_departure_at',
                                                'frequency', 'travel_time', 'notes'])
        report(f'GTFS {feed}: {count} matched station connections')
    # The resort publishes this seasonal timetable separately from the static feeds.
    chamrousse = next((station for station in stations if station.name == 'Chamrousse'), None)
    if chamrousse and not dry_run:
        with transaction.atomic():
            key = (chamrousse.pk, 'N93')
            row = existing.get(key)
            if row and key not in claimed and not (row.notes or '').startswith('GTFS:'):
                row.itinerary_url = 'https://www.chamrousse.com/bus-hiver.html'
                row.first_departure = row.last_departure = row.next_departure_at = None
                row.frequency = row.travel_time = None
                row.notes = 'Horaires et dates de circulation : consultez le tableau officiel N93 sur le site de Chamrousse.'
                row.save(update_fields=['itinerary_url', 'first_departure', 'last_departure',
                                        'next_departure_at', 'frequency', 'travel_time', 'notes'])
    return failures
