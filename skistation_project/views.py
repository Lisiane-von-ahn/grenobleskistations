from django.shortcuts import render, get_object_or_404, redirect
from django.http import Http404, HttpResponse, HttpResponseRedirect, JsonResponse
from django.views.decorators.cache import cache_control, never_cache
from django.views.decorators.clickjacking import xframe_options_sameorigin
from django.views.decorators.http import require_GET, require_POST, require_http_methods
from django.conf import settings
from django.contrib.auth import login
from api.discovery import estimate_ski_crowd, ski_assessment
from api.snow_depth import observed_snow_depth, station_snow_depths
from api.models import (
    SkiStation,
    SkiStationCamera,
    BusLine,
    ServiceStore,
    SkiCircuit,
    SkiMaterialListing,
    PisteConditionReport,
    SnowConditionUpdate,
    CrowdStatusUpdate,
    Message,
    MarketplaceSavedFilter,
    MarketplaceDeal,
    MarketplaceUserRating,
    SkiPartnerPost,
    CarpoolReservation,
    SkiPartnerReport,
    SkiStory,
    SkiStoryComment,
    SkiStoryLike,
    SkiNewsItem,
    UserProfile,
    UserFriend,
    FriendInvitation,
    InstructorProfile,
    InstructorService,
    AccommodationPlace,
)
from django.db.models import Sum
from django.db.models import Q
from django.db.models import Avg
from django.db.models import Count
from django.db.models import Min
from django.db.models import Value
from django.db.models import IntegerField
from django.db.models import OuterRef
from django.db.models import Subquery
from django.db.models.functions import Coalesce
from django.urls import reverse
from django.contrib.auth.forms import UserCreationForm
from django.contrib.auth.models import User
from rest_framework.authtoken.models import Token
from django.core.paginator import Paginator
from .station_routes import GOOGLE_ROUTE_MODES, ROUTE_ICONS, calculate_station_route
from .forms import (
    SkiMaterialListingForm,
    ProfileForm,
    PisteConditionReportForm,
    SnowConditionUpdateForm,
    InstructorProfileForm,
    InstructorServiceForm,
    generate_unique_organization_name,
    get_marketplace_choices,
)
from allauth.socialaccount.providers.google.views import OAuth2LoginView
from allauth.socialaccount.providers.google.views import OAuth2CallbackView
from allauth.socialaccount.adapter import DefaultSocialAccountAdapter
from allauth.account.adapter import DefaultAccountAdapter
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.db import transaction
import base64
from io import BytesIO
from html import escape
import json
import os
from datetime import timedelta, date, datetime
from urllib.parse import quote_plus, urlencode
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
import re
from PIL import Image, ImageDraw, ImageOps
from django.utils.translation import check_for_language
from django.utils import translation
from django.utils.translation import gettext as _
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils import timezone
from allauth.socialaccount.models import SocialAccount


PARTNER_POST_ACTIVE_LIMIT = 5
PARTNER_POST_COOLDOWN_MINUTES = 5


def _mask_sensitive_contact_data(text):
    if not text:
        return text
    # Hide direct contact details in public posts to keep messaging inside platform chat.
    value = re.sub(r'[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}', '[email masque]', text)
    value = re.sub(r'(?:\+?\d[\d\s().-]{7,}\d)', '[telephone masque]', value)
    return value


def _partner_organizer_display(user):
    first = (user.first_name or '').strip()
    last = (user.last_name or '').strip()
    if first or last:
        return f"{first} {last}".strip()
    return user.username


def _carpool_keyword_filter():
    return (
        Q(is_carpool=True)
        | Q(title__icontains='covoitur')
        | Q(message__icontains='covoitur')
        | Q(title__icontains='carpool')
        | Q(message__icontains='carpool')
        | Q(title__icontains='trajet')
        | Q(message__icontains='trajet')
        | Q(title__icontains='voiture')
        | Q(message__icontains='voiture')
        | Q(title__icontains='ride share')
        | Q(message__icontains='ride share')
    )


def _send_platform_message(sender, recipient, subject, body):
    if not sender or not recipient or sender.id == recipient.id:
        return
    Message.objects.create(
        sender=sender,
        recipient=recipient,
        subject=(subject or 'Notification covoiturage')[:255],
        body=(body or '')[:4000],
    )


def _notify_carpool_watchers(post, author):
    """Notify users who opted into carpool alerts, without exposing contact details."""
    candidates = User.objects.filter(
        is_active=True,
        profile__seeking_carpool=True,
    ).exclude(id=author.id)
    if post.ski_station_id:
        candidates = candidates.filter(
            Q(profile__favorite_stations__id=post.ski_station_id) | Q(profile__favorite_stations__isnull=True)
        )
    for recipient in candidates.distinct()[:100]:
        mode_label = 'propose' if post.carpool_mode == SkiPartnerPost.CARPOOL_OFFER else 'recherche'
        _send_platform_message(
            sender=author,
            recipient=recipient,
            subject='Nouvelle alerte covoiturage',
            body=f"Une annonce {mode_label} un covoiturage vient d'être publiée : « {post.title} ». Consultez la rubrique Covoiturage pour répondre.",
        )


def _build_ski_story_placeholder(caption, station_name):
    img = Image.new('RGB', (900, 560), (18, 61, 115))
    draw = ImageDraw.Draw(img)
    draw.polygon([(0, 560), (0, 350), (320, 430), (900, 280), (900, 560)], fill=(244, 250, 255))
    draw.polygon([(60, 330), (190, 250), (320, 340)], fill=(180, 214, 241))
    draw.polygon([(350, 300), (570, 180), (860, 325)], fill=(162, 199, 232))
    draw.rectangle((0, 480, 900, 560), fill=(10, 38, 74))
    title = station_name or 'Ski Grenoble'
    text = f"{title[:36]} | {(caption or 'Story ski')[:34]}"
    draw.text((24, 512), text, fill=(237, 246, 255))
    buffer = BytesIO()
    img.save(buffer, format='PNG')
    return buffer.getvalue()


def _ensure_ski_profile_picture(user):
    profile, _ = UserProfile.objects.get_or_create(user=user)
    if profile.profile_picture:
        return

    img = Image.new('RGB', (128, 128), (20, 114, 177))
    draw = ImageDraw.Draw(img)
    draw.ellipse((12, 12, 116, 116), outline=(240, 250, 255), width=5)
    draw.line((38, 92, 90, 92), fill=(255, 255, 255), width=5)
    draw.line((45, 34, 83, 74), fill=(255, 255, 255), width=6)
    draw.line((83, 34, 45, 74), fill=(255, 255, 255), width=6)
    buffer = BytesIO()
    img.save(buffer, format='PNG')
    profile.profile_picture = buffer.getvalue()
    profile.save(update_fields=['profile_picture'])


def _fetch_google_place_rating(station):
    api_key = (getattr(settings, 'GOOGLE_PLACES_API_KEY', '') or '').strip()
    if not api_key:
        return None

    query = f"{station.name} ski resort"
    params = urlencode(
        {
            'query': query,
            'location': f"{station.latitude},{station.longitude}",
            'radius': 30000,
            'type': 'tourist_attraction',
            'key': api_key,
        }
    )
    url = f"https://maps.googleapis.com/maps/api/place/textsearch/json?{params}"
    request = Request(url, headers={'User-Agent': 'GrenobleSki/1.0'})

    try:
        with urlopen(request, timeout=2.5) as response:
            payload = json.loads(response.read().decode('utf-8'))
    except (HTTPError, URLError, TimeoutError, ValueError):
        return None

    if payload.get('status') not in ('OK', 'ZERO_RESULTS'):
        return None
    results = payload.get('results') or []
    if not results:
        return None

    first = results[0]
    place_id = first.get('place_id', '')
    return {
        'name': first.get('name') or station.name,
        'rating': first.get('rating'),
        'review_count': first.get('user_ratings_total', 0),
        'place_id': place_id,
        'maps_url': f"https://www.google.com/maps/place/?q=place_id:{place_id}" if place_id else '',
    }


def _safe_news_link(news_item):
    raw_link = (getattr(news_item, 'link', '') or '').strip()
    if raw_link.startswith(('http://', 'https://')):
        return raw_link
    if raw_link.startswith('//'):
        return f"https:{raw_link}"
    if raw_link and not raw_link.startswith('/') and '.' in raw_link:
        return f"https://{raw_link}"

    query = (getattr(news_item, 'title', '') or '').strip()
    source_name = (getattr(news_item, 'source_name', '') or '').strip()
    fallback_query = ' '.join(part for part in [query, source_name, 'ski'] if part).strip() or 'actualite ski'
    return f"https://www.google.com/search?q={quote_plus(fallback_query)}"


def _build_circuit_breakdown(circuits_by_difficulty, total_pistes):
    difficulty_order = ['Débutant', 'Intermédiaire', 'Avancé']
    difficulty_styles = {
        'Débutant': 'bg-success',
        'Intermédiaire': 'bg-warning',
        'Avancé': 'bg-danger',
    }

    circuit_breakdown = []
    for difficulty in difficulty_order:
        count = int(circuits_by_difficulty.get(difficulty, 0) or 0)
        share = round((count / total_pistes) * 100) if total_pistes else 0
        circuit_breakdown.append({
            'difficulty': difficulty,
            'label': difficulty,
            'num_pistes': count,
            'share': share,
            'color_class': difficulty_styles.get(difficulty, 'bg-secondary'),
        })

    for difficulty in sorted(circuits_by_difficulty.keys()):
        if difficulty in difficulty_order:
            continue
        count = int(circuits_by_difficulty.get(difficulty, 0) or 0)
        share = round((count / total_pistes) * 100) if total_pistes else 0
        circuit_breakdown.append({
            'difficulty': difficulty,
            'label': difficulty,
            'num_pistes': count,
            'share': share,
            'color_class': 'bg-secondary',
        })

    return circuit_breakdown


def _build_circuit_breakdown_summary(circuit_breakdown):
    visible_items = [item for item in circuit_breakdown if int(item.get('num_pistes', 0) or 0) > 0]
    if not visible_items:
        return ''
    return ' | '.join(f"{item['label']}: {item['num_pistes']}" for item in visible_items)


def _build_bus_route_stops(line):
    detailed_route = getattr(line, 'detailed_route', None) or []
    cleaned_stops = []

    for index, stop in enumerate(detailed_route):
        if not isinstance(stop, dict):
            continue
        lat = stop.get('latitude')
        lng = stop.get('longitude')
        if lat is None or lng is None:
            continue
        cleaned_stops.append(
            {
                'name': stop.get('name') or f'Arret {index + 1}',
                'latitude': float(lat),
                'longitude': float(lng),
                'kind': stop.get('kind') or 'intermediate',
                'order': stop.get('order') or (index + 1),
            }
        )

    if cleaned_stops:
        return cleaned_stops

    departure_lat = getattr(line, 'departure_latitude', None)
    departure_lng = getattr(line, 'departure_longitude', None)
    arrival_lat = getattr(line, 'arrival_latitude', None) or getattr(line.ski_station, 'latitude', None)
    arrival_lng = getattr(line, 'arrival_longitude', None) or getattr(line.ski_station, 'longitude', None)

    if None in (departure_lat, departure_lng, arrival_lat, arrival_lng):
        return []

    route_names = [segment.strip() for segment in (getattr(line, 'route_points', '') or '').split('→') if segment.strip()]
    stop_names = [line.departure_stop]
    for name in route_names[1:-1]:
        if name not in stop_names:
            stop_names.append(name)
    if line.arrival_stop not in stop_names:
        stop_names.append(line.arrival_stop)

    segment_count = max(len(stop_names) - 1, 1)
    generated = []
    for index, name in enumerate(stop_names):
        ratio = index / segment_count
        kind = 'intermediate'
        if index == 0:
            kind = 'departure'
        elif index == len(stop_names) - 1:
            kind = 'arrival'

        generated.append(
            {
                'name': name,
                'latitude': float(departure_lat) + ((float(arrival_lat) - float(departure_lat)) * ratio),
                'longitude': float(departure_lng) + ((float(arrival_lng) - float(departure_lng)) * ratio),
                'kind': kind,
                'order': index + 1,
            }
        )

    return generated


def _webcam_media(camera):
    # Only embed the known provider. Other cameras can supply a still or a direct link.
    embed_url = (
        camera.camera_url
        if camera.camera_type == 'embedded'
        and re.fullmatch(r'https://www\.skaping\.com(?:/[a-zA-Z0-9_-]+){2,}/?', camera.camera_url)
        else ''
    )
    from urllib.parse import urlsplit
    camera_uri = urlsplit(camera.camera_url)
    image_source = (
        camera.camera_type == 'snapshot'
        or camera_uri.path.lower().endswith(('.jpg', '.jpeg', '.png', '.webp'))
        or (camera_uri.hostname == 'live.neos360.com' and camera_uri.path.startswith('/villard_de_lans/webcam/'))
    )
    preview = camera.thumbnail_url or (camera.camera_url if image_source else '')
    return {'camera': camera, 'embed': embed_url, 'preview': preview if preview.startswith('https://') else ''}


def home(request):
    circuit_total_subquery = (
        SkiCircuit.objects.filter(ski_station=OuterRef('pk'))
        .values('ski_station')
        .annotate(total=Coalesce(Sum('num_pistes'), Value(0)))
        .values('total')[:1]
    )

    queryset = SkiStation.objects.select_related('live_status').annotate(
        num_circuits=Coalesce(Subquery(circuit_total_subquery, output_field=IntegerField()), Value(0)),
        service_count=Count('servicestore', distinct=True),
        instructor_service_count=Value(0, output_field=IntegerField()),
    )

    random_ski_stations = list(queryset.order_by('?'))
    featured_stations = random_ski_stations[:5]
    now = timezone.now()
    recent_snow = SnowConditionUpdate.objects.filter(
        ski_station=OuterRef('pk'), created_at__range=(now - timedelta(hours=24), now),
        snow_depth_cm__isnull=False,
    ).order_by('-created_at', '-pk')
    nearest_stations = list(queryset.annotate(
        recent_snow_depth=Subquery(recent_snow.values('snow_depth_cm')[:1]),
    ).order_by('distanceFromGrenoble', 'name')[:5])
    snow_depths = station_snow_depths(nearest_stations, now=now)
    for station in nearest_stations:
        station.snow_depth_reading = snow_depths[station.pk]

    map_stations = list(queryset.order_by('distanceFromGrenoble', 'name'))

    station_ids = [station.id for station in map_stations]
    circuits_by_station = {}
    if station_ids:
        for station_id, difficulty, num_pistes in SkiCircuit.objects.filter(
            ski_station_id__in=station_ids
        ).values_list('ski_station_id', 'difficulty', 'num_pistes'):
            circuits_by_station.setdefault(station_id, {})[difficulty] = int(num_pistes or 0)

    breakdown_by_station_id = {}
    summary_by_station_id = {}
    for station in map_stations:
        total_pistes = int(station.num_circuits or 0)
        station_breakdown = _build_circuit_breakdown(
            circuits_by_station.get(station.id, {}),
            total_pistes,
        )
        station.circuit_breakdown = station_breakdown
        station.circuit_breakdown_summary = _build_circuit_breakdown_summary(station_breakdown)
        breakdown_by_station_id[station.id] = station_breakdown
        summary_by_station_id[station.id] = station.circuit_breakdown_summary

    for station in random_ski_stations:
        station.circuit_breakdown = breakdown_by_station_id.get(station.id, [])
        station.circuit_breakdown_summary = summary_by_station_id.get(station.id, '')

    webcams = [
        _webcam_media(camera)
        for camera in SkiStationCamera.objects.filter(is_active=True).select_related('ski_station')
        .defer('ski_station__image').order_by('ski_station__distanceFromGrenoble', 'ski_station__name', 'name', 'pk')
    ]
    webcams.sort(key=lambda item: not bool(item['embed'] or item['preview']))
    selected_webcam = next(
        (item for item in webcams if str(item['camera'].pk) == request.GET.get('webcam')),
        webcams[0] if webcams else None,
    )

    return render(
        request,
        'index.html',
        {
            'ski_stations': random_ski_stations,
            'featured_stations': featured_stations,
            'culture_news': SkiNewsItem.objects.filter(category='culture', culture_source__is_active=True).order_by('-published_at')[:6],
            'all': queryset,
            'nearest_stations': nearest_stations,
            'webcams': webcams,
            'selected_webcam': selected_webcam,
            'map_stations': map_stations,
        },
    )


@require_GET
@cache_control(private=True, max_age=3600)
def ski_station_photo(request, station_id):
    station = get_object_or_404(SkiStation.objects.only('image'), pk=station_id)
    if not station.image:
        raise Http404

    data = bytes(station.image)
    try:
        with Image.open(BytesIO(data), formats=('JPEG', 'PNG', 'WEBP', 'GIF')) as photo:
            content_type = Image.MIME[photo.format]
            width = request.GET.get('width')
            if width in {'480', '960', '1440'}:
                photo = ImageOps.exif_transpose(photo)
                max_width = int(width)
                photo.thumbnail((max_width, max_width), Image.Resampling.LANCZOS)
                buffer = BytesIO()
                photo.save(buffer, format='WEBP', quality=83, method=4)
                data, content_type = buffer.getvalue(), 'image/webp'
    except (OSError, Image.DecompressionBombError) as error:
        raise Http404 from error
    return HttpResponse(data, content_type=content_type, headers={'X-Content-Type-Options': 'nosniff'})


@never_cache
@require_http_methods(['GET', 'POST'])
def ski_station_route(request, station_id):
    station = get_object_or_404(SkiStation.objects.defer('image'), pk=station_id)
    mode = request.POST.get('mode', 'DRIVE')
    origin = request.POST.get('origin', '').strip() or 'Grenoble, France'
    from datetime import datetime
    from zoneinfo import ZoneInfo
    returning = request.POST.get('direction') == 'return'
    departure_value = request.POST.get('departure_time', '').strip()
    departure_time = None
    if departure_value:
        try:
            departure_time = datetime.fromisoformat(departure_value).replace(tzinfo=ZoneInfo('Europe/Paris'))
        except ValueError:
            return HttpResponse(status=400)
        if departure_time < timezone.now():
            return HttpResponse('Choisissez une date de départ future.', status=400)
    presentation = request.POST.get('presentation', 'steps')
    if mode not in GOOGLE_ROUTE_MODES or presentation not in ('map', 'steps') or len(origin) > 120:
        return HttpResponse(status=400)
    route = (
        calculate_station_route(
            station, origin, mode, getattr(request, 'LANGUAGE_CODE', 'fr'), show_map=presentation == 'map', departure_time=departure_time, returning=returning,
        )
        if request.method == 'POST' else None
    )
    return render(request, 'station_route.html', {
        'route_base': 'partials/route_embedded_base.html' if request.GET.get('embedded') == '1' else 'base.html',
        'station': station,
        'mode': mode,
        'origin': origin,
        'modes': [
            (value, label, ROUTE_ICONS[value])
            for value, label in zip(GOOGLE_ROUTE_MODES, (_('Voiture'), _('Bus / transport'), _('Vélo'), _('À pied')))
        ],
        'presentation': presentation,
        'departure_value': departure_value,
        'returning': returning,
        'route_start': station.name if returning else origin,
        'route_end': origin if returning else station.name,
        'route': route,
        'routes_available': bool(settings.GOOGLE_ROUTES_API_KEY),
        'bus_lines': station.bus_lines.all(),
    })


def ski_station_detail(request, station_id):
    ski_station = get_object_or_404(
        SkiStation.objects.select_related('live_status').prefetch_related('bus_lines')
        .annotate(num_circuits=Coalesce(Sum('skicircuit__num_pistes'), Value(0))),
        id=station_id,
    )
    bus_lines = BusLine.objects.filter(ski_station=ski_station)
    service_stores = ServiceStore.objects.filter(ski_station=ski_station)
    ski_circuits = SkiCircuit.objects.filter(ski_station=ski_station)

    circuits_by_difficulty = {
        difficulty: num_pistes
        for difficulty, num_pistes in ski_circuits.values_list('difficulty', 'num_pistes')
    }
    total_pistes = int(ski_station.num_circuits or 0)
    circuit_breakdown = _build_circuit_breakdown(circuits_by_difficulty, total_pistes)

    trend = request.GET.get('trend', '24h')
    if trend not in ('3h', '24h'):
        trend = '24h'
    window_delta = timedelta(hours=3 if trend == '3h' else 24)
    now = timezone.now()
    window_start = now - window_delta

    if request.method == 'POST' and request.user.is_authenticated:
        form_type = request.POST.get('form_type', '').strip()

        if form_type == 'piste_report':
            piste_form_post = PisteConditionReportForm(request.POST)
            if piste_form_post.is_valid():
                PisteConditionReport.objects.update_or_create(
                    ski_station=ski_station,
                    user=request.user,
                    defaults={
                        'piste_rating': piste_form_post.cleaned_data['piste_rating'],
                        'comment': piste_form_post.cleaned_data.get('comment', '').strip(),
                        'crowd_level': PisteConditionReport.CROWD_NORMAL,
                    },
                )
                messages.success(request, _('Avis piste enregistre.'))
            else:
                messages.error(request, _('Veuillez verifier le formulaire piste.'))
            return redirect(f"{reverse('ski_station_detail', args=[station_id])}?trend={trend}")

        if form_type == 'crowd_update':
            crowd_level = request.POST.get('crowd_level', '').strip()
            valid_levels = {choice[0] for choice in PisteConditionReport.CROWD_CHOICES}
            if crowd_level in valid_levels:
                CrowdStatusUpdate.objects.create(
                    ski_station=ski_station,
                    user=request.user,
                    crowd_level=crowd_level,
                )
                messages.success(request, _('Affluence mise a jour.'))
            else:
                messages.error(request, _('Valeur d\'affluence invalide.'))
            return redirect(f"{reverse('ski_station_detail', args=[station_id])}?trend={trend}#affluence")

        if form_type == 'snow_update':
            snow_form_post = SnowConditionUpdateForm(request.POST, request.FILES)
            if snow_form_post.is_valid():
                update = snow_form_post.save(commit=False)
                update.ski_station = ski_station
                update.user = request.user
                image_file = snow_form_post.cleaned_data.get('image_file')
                if image_file:
                    update.image = image_file.read()
                update.save()
                messages.success(request, _('Actualisation neige publiee.'))
            else:
                messages.error(request, _('Veuillez verifier le formulaire neige.'))
            return redirect(f"{reverse('ski_station_detail', args=[station_id])}?trend={trend}")

    user_piste_report = None
    if request.user.is_authenticated:
        user_piste_report = PisteConditionReport.objects.filter(
            ski_station=ski_station,
            user=request.user,
        ).first()

    piste_form = PisteConditionReportForm(instance=user_piste_report)
    snow_form = SnowConditionUpdateForm()

    snow_updates = SnowConditionUpdate.objects.filter(ski_station=ski_station).select_related('user').order_by('-created_at')[:20]
    piste_reports = PisteConditionReport.objects.filter(ski_station=ski_station).select_related('user').order_by('-created_at')[:20]
    crowd_updates = CrowdStatusUpdate.objects.filter(ski_station=ski_station)
    window_crowd = crowd_updates.filter(created_at__range=(window_start, now))
    crowd_counts = dict(window_crowd.values('crowd_level').annotate(total=Count('id')).order_by()
                        .values_list('crowd_level', 'total'))
    crowd_total = sum(crowd_counts.values())
    crowd_rows = [
        {'key': key, 'label': label, 'count': crowd_counts.get(key, 0)}
        for key, label in [('quiet', _('Peu de gens')), ('normal', _('Agréable')), ('busy', _('Bondé'))]
    ]

    avg_rating = PisteConditionReport.objects.filter(ski_station=ski_station).aggregate(avg=Avg('piste_rating')).get('avg')
    report_count = PisteConditionReport.objects.filter(ski_station=ski_station).count()

    live_status = getattr(ski_station, 'live_status', None)
    live_is_recent = live_status is not None and ski_assessment(live_status, now=now) != 'stale'
    if observed_snow_depth(ski_station, now) is None:
        ski_station.recent_snow_depth = SnowConditionUpdate.objects.filter(
            ski_station=ski_station, created_at__range=(now - timedelta(hours=24), now), snow_depth_cm__isnull=False,
        ).order_by('-created_at', '-pk').values_list('snow_depth_cm', flat=True).first()
    snow_depth = station_snow_depths([ski_station], now=now)[ski_station.pk]
    last_crowd = window_crowd.order_by('-created_at', '-pk').first()
    crowd_estimate = estimate_ski_crowd(getattr(ski_station, 'live_status', None), now=now)
    crowd_labels = {row['key']: row['label'] for row in crowd_rows}
    for slot in crowd_estimate.get('slots', ()):
        slot['label'] = crowd_labels[slot['level']]
    google_place_rating = _fetch_google_place_rating(ski_station)
    station_news_items = list(
        SkiNewsItem.objects.filter(ski_station=ski_station, category='ski')
        .order_by('-is_highlighted', '-published_at')[:8]
    )
    station_news_is_global = False
    if not station_news_items:
        # Google News items often concern the Grenoble ski area without naming a
        # specific resort. Keep the station feed useful while clearly indicating
        # that these are regional mountain updates.
        station_news_items = list(
            SkiNewsItem.objects.select_related('ski_station').filter(category='ski')
            .order_by('-is_highlighted', '-published_at')[:8]
        )
        station_news_is_global = bool(station_news_items)
    station_highlighted_news = [row for row in station_news_items if row.is_highlighted][:3]
    for news in station_news_items:
        news.safe_link = _safe_news_link(news)
    for news in station_highlighted_news:
        news.safe_link = _safe_news_link(news)

    context = {
        'station': ski_station,
        'cameras': [_webcam_media(camera) for camera in ski_station.cameras.filter(is_active=True)],
        'bus_lines': bus_lines,
        'service_stores': service_stores,
        'ski_circuits': ski_circuits,
        'circuit_breakdown': circuit_breakdown,
        'piste_form': piste_form,
        'snow_form': snow_form,
        'piste_reports': piste_reports,
        'snow_updates': snow_updates,
        'piste_average_rating': avg_rating,
        'piste_average_rating_rounded': int(round(avg_rating)) if avg_rating else 0,
        'piste_report_count': report_count,
        'piste_trend': trend,
        'station_temperature': live_status.temperature_c if live_is_recent else None,
        'station_snow_depth': snow_depth,
        'recent_bulletin': live_status if live_is_recent else None,
        'crowd_rows': crowd_rows,
        'crowd_estimate': crowd_estimate,
        'crowd_total': crowd_total,
        'last_crowd': last_crowd,
        'crowd_history': window_crowd.order_by('-created_at', '-pk')[:12],
        'google_place_rating': google_place_rating,
        'station_news_items': station_news_items,
        'station_highlighted_news': station_highlighted_news,
        'station_news_is_global': station_news_is_global,
    }

    return render(request, 'details.html', context)


def ski_station_search(request):
    query = SkiStation.objects.select_related('live_status').annotate(camera_count=Count('cameras', filter=Q(cameras__is_active=True)))
    name = request.GET.get('q', '').strip()[:100]
    webcam_only = request.GET.get('webcams') == '1'
    sort = request.GET.get('sort', 'distance')
    if name:
        query = query.filter(name__icontains=name)
    if webcam_only:
        query = query.filter(camera_count__gt=0)

    for parameter, lookup in (
        ('capacity', 'capacity__gte'), ('distance', 'distanceFromGrenoble__lte'), ('altitude', 'altitude__gte'),
    ):
        raw_value = request.GET.get(parameter, '')
        if re.fullmatch(r'[0-9]{1,9}', raw_value):
            query = query.filter(**{lookup: int(raw_value)})

    sort_field = {'distance': 'distanceFromGrenoble', 'altitude': '-altitude', 'name': 'name'}.get(
        sort, 'distanceFromGrenoble',
    )
    return render(request, 'search.html', {
        'ski_stations': query.order_by(sort_field, 'name', 'pk'),
        'search_name': name,
        'webcam_only': webcam_only,
        'station_sort': sort,
    })


def service_search(request):
    ski_stations = SkiStation.objects.order_by('name')

    search_query = request.GET.get('q', '').strip()
    service_type = request.GET.get('type', '').strip()
    selected_service_category = request.GET.get('service_category', '').strip()
    ski_station_id = request.GET.get('ski_station', '').strip()
    my_instructor_offers = request.GET.get('my_instructor_offers', '').strip()

    service_types = list(ServiceStore.objects.values_list('type', flat=True).distinct().order_by('type'))
    # Fixed category display order
    SERVICE_CATEGORIES_ORDER = ['Information', 'École de ski', 'Magasin / Location', 'Restaurant', 'Secours']
    stored_categories = set(service_types)
    service_categories = [c for c in SERVICE_CATEGORIES_ORDER if c in stored_categories]
    # append any extra categories not in the fixed list
    for c in sorted(stored_categories):
        if c not in service_categories:
            service_categories.append(c)

    services_qs = ServiceStore.objects.select_related('ski_station').order_by('ski_station__name', 'type', 'name')

    if search_query:
        services_qs = services_qs.filter(
            Q(name__icontains=search_query)
            | Q(type__icontains=search_query)
            | Q(address__icontains=search_query)
            | Q(ski_station__name__icontains=search_query)
        )
    if service_type:
        services_qs = services_qs.filter(type=service_type)
    if selected_service_category:
        services_qs = services_qs.filter(type=selected_service_category)
    if ski_station_id:
        services_qs = services_qs.filter(ski_station_id=ski_station_id)

    selected_station = None
    if ski_station_id:
        selected_station = SkiStation.objects.filter(id=ski_station_id).first()

    # Annotate each service with computed display attributes
    services_list = list(services_qs)
    for svc in services_list:
        address = (svc.address or '').strip()
        svc.address_display = address or 'Adresse non renseignée'
        if svc.website_url:
            svc.preferred_url = svc.website_url
        else:
            addr_query = quote_plus(f"{svc.name} {address}")
            svc.preferred_url = f"https://www.google.com/search?q={addr_query}"
        lat = float(svc.latitude)
        lng = float(svc.longitude)
        svc.google_maps_url = f"https://www.google.com/maps/search/?api=1&query={lat},{lng}"
        svc.search_url = f"https://www.google.com/search?q={quote_plus(svc.name + ' ' + (svc.ski_station.name if svc.ski_station else ''))}"
        svc.category_label = svc.type or 'Service'

    # Station service stats table
    all_stations_qs = SkiStation.objects.order_by('name')
    station_service_stats = []
    for station in all_stations_qs:
        counts_by_cat = {
            row['type']: row['cnt']
            for row in ServiceStore.objects.filter(ski_station=station).values('type').annotate(cnt=Count('id'))
        }
        total = sum(counts_by_cat.values())
        if total == 0:
            continue
        ordered_counts = [counts_by_cat.get(cat, 0) for cat in service_categories]
        station_service_stats.append({
            'station': station,
            'ordered_counts': ordered_counts,
            'total': total,
        })
    station_service_stats.sort(key=lambda r: r['total'], reverse=True)

    # Instructor services
    instructor_services_qs = (
        InstructorService.objects.select_related('instructor', 'instructor__user', 'ski_station')
        .filter(is_active=True)
    )
    if search_query:
        instructor_services_qs = instructor_services_qs.filter(
            Q(title__icontains=search_query)
            | Q(description__icontains=search_query)
            | Q(ski_station__name__icontains=search_query)
            | Q(instructor__user__username__icontains=search_query)
        )
    if ski_station_id:
        instructor_services_qs = instructor_services_qs.filter(ski_station_id=ski_station_id)
    if my_instructor_offers and request.user.is_authenticated:
        instructor_services_qs = instructor_services_qs.filter(instructor__user=request.user)

    context = {
        'services': services_list,
        'service_types': service_types,
        'service_categories': service_categories,
        'ski_stations': ski_stations,
        'search_query': search_query,
        'selected_service_category': selected_service_category,
        'selected_station': selected_station,
        'station_service_stats': station_service_stats,
        'instructor_services': list(instructor_services_qs[:60]),
    }

    return render(request, 'services.html', context)

def bus_lines(request):
    def _extract_url(text):
        if not text:
            return None
        match = re.search(r'https?://\S+', str(text))
        return match.group(0) if match else None

    def _line_url(line):
        # Try explicit URL fields first when available in the model instance.
        for field_name in ('website_url', 'line_url', 'info_url', 'url'):
            value = getattr(line, field_name, None)
            if value:
                return value

        # Try extracting a URL embedded in textual fields.
        for text_field in ('route_points', 'frequency', 'travel_time'):
            embedded = _extract_url(getattr(line, text_field, None))
            if embedded:
                return embedded

        # Fallback: search the official mobility provider with line + destination.
        query = quote_plus(f"metromobilite ligne {line.bus_number} {line.arrival_stop or ''}")
        return f"https://www.google.com/search?q={query}"

    all_lines = BusLine.objects.select_related('ski_station').all().order_by('bus_number')
    stations = SkiStation.objects.order_by('name')

    departure = request.GET.get('departure', '').strip() or 'Grenoble Gare Routiere'
    station_id = request.GET.get('station', '').strip()
    schedule = request.GET.get('schedule', '').strip().lower()

    lines = all_lines
    selected_station = None

    if station_id:
        try:
            selected_station = stations.get(id=station_id)
            lines = lines.filter(ski_station=selected_station)
        except SkiStation.DoesNotExist:
            selected_station = None

    if schedule == 'weekday':
        lines = lines.exclude(frequency__icontains='week-end').exclude(frequency__icontains='weekend')
    elif schedule == 'weekend':
        lines = lines.filter(Q(frequency__icontains='week-end') | Q(frequency__icontains='weekend'))

    bus_lines_data = []
    bus_map_points = []
    bus_map_routes = []
    for line in lines:
        official_url = getattr(line, 'itinerary_url', None) or _line_url(line)
        route_stops = _build_bus_route_stops(line)
        item = {
            'id': line.id,
            'bus_number': line.bus_number,
            'departure_stop': line.departure_stop,
            'arrival_stop': line.arrival_stop,
            'frequency': line.frequency,
            'travel_time': line.travel_time,
            'route_points': getattr(line, 'route_points', ''),
            'ski_station': line.ski_station,
            'line_url': reverse('bus_line_detail', args=[line.id]),
            'official_url': official_url,
            'first_departure': getattr(line, 'first_departure', None),
            'last_departure': getattr(line, 'last_departure', None),
            'itinerary_url': getattr(line, 'itinerary_url', None),
            'notes': getattr(line, 'notes', None),
        }
        bus_lines_data.append(item)

        if route_stops:
            bus_map_routes.append(
                {
                    'id': line.id,
                    'line': line.bus_number,
                    'station_name': line.ski_station.name if line.ski_station else '',
                    'line_url': reverse('bus_line_detail', args=[line.id]),
                    'stops': route_stops,
                }
            )

        dep_lat = getattr(line, 'departure_latitude', None)
        dep_lng = getattr(line, 'departure_longitude', None)
        if dep_lat is not None and dep_lng is not None:
            bus_map_points.append(
                {
                    'line': line.bus_number,
                    'station_name': line.ski_station.name if line.ski_station else '',
                    'departure_stop': line.departure_stop,
                    'route_points': getattr(line, 'route_points', ''),
                    'lat': dep_lat,
                    'lng': dep_lng,
                }
            )

    transit_url = None
    driving_url = None
    if selected_station:
        destination = f"{selected_station.latitude},{selected_station.longitude}"
        origin = quote_plus(departure)
        transit_url = f"https://www.google.com/maps/dir/?api=1&origin={origin}&destination={destination}&travelmode=transit"
        driving_url = f"https://www.google.com/maps/dir/?api=1&origin={origin}&destination={destination}&travelmode=driving"

    context = {
        'bus_lines': bus_lines_data,
        'stations': stations,
        'selected_station': selected_station,
        'departure': departure,
        'schedule': schedule,
        'transit_url': transit_url,
        'driving_url': driving_url,
        'bus_map_points': bus_map_points,
        'bus_map_routes_json': json.dumps(bus_map_routes),
    }

    return render(request, 'bus.html', context)


def bus_line_detail(request, line_id):
    line = get_object_or_404(BusLine.objects.select_related('ski_station'), id=line_id)
    route_stops = _build_bus_route_stops(line)

    context = {
        'line': line,
        'station': line.ski_station,
        'route_stops': route_stops,
        'route_stops_json': json.dumps(route_stops),
        'official_itinerary_url': getattr(line, 'itinerary_url', None),
    }
    return render(request, 'bus_line_detail.html', context)

def terms_and_conditions(request):
    return render(request, 'terms.html')


def privacy_policy(request):
    return render(request, 'privacy.html')


@require_GET
def ads_txt(request):
    content = (settings.ADS_TXT_CONTENT or '').strip()
    if not content:
        # Keep endpoint present even before publisher data is configured.
        content = '# ADS_TXT_CONTENT not configured'
    lines = [line.rstrip() for line in content.splitlines() if line.strip()]
    body = '\n'.join(lines) + '\n'
    return HttpResponse(body, content_type='text/plain; charset=utf-8')

def register(request):
    if request.method == 'POST':
        form = UserCreationForm(request.POST, request.FILES)
        if form.is_valid():
            form.save()
            return redirect('login')  # Redirect to login after registration
    else:
        form = UserCreationForm()

    return render(request, 'register.html', {'form': form})

class CustomGoogleLoginView(OAuth2LoginView):
    def get(self, request, *args, **kwargs):
        adapter = DefaultSocialAccountAdapter()
        return super().get(request, *args, **kwargs)
    
class CustomGoogleCallbackView(OAuth2CallbackView):
    def get(self, request, *args, **kwargs):
        # Custom logic, if needed
        return super().get(request, *args, **kwargs)    
    
class CustomAccountAdapter(DefaultAccountAdapter):
    def save_user(self, request, user, form, commit=True):
        # Set the username to the email
        print("teste");
        user.username = user.email
        return super().save_user(request, user, form, commit)


@require_GET
def set_language_view(request):
    lang_code = request.GET.get('language', '').strip()
    next_url = request.GET.get('next', '/')
    if not url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
        next_url = '/'

    response = HttpResponseRedirect(next_url)
    if check_for_language(lang_code):
        translation.activate(lang_code)
        request.session[settings.LANGUAGE_COOKIE_NAME] = lang_code
        response.set_cookie(settings.LANGUAGE_COOKIE_NAME, lang_code)
    return response


@require_GET
def suggest_organization_name(request):
    return JsonResponse({'organization_name': generate_unique_organization_name()})


@login_required(login_url='account_login')
def mobile_auth_complete(request):
    token, _ = Token.objects.get_or_create(user=request.user)

    display_name = f"{(request.user.first_name or '').strip()} {(request.user.last_name or '').strip()}".strip()
    if not display_name:
        display_name = (request.user.email or request.user.username or '').strip()

    app_redirect_base = os.getenv('MOBILE_APP_AUTH_REDIRECT', 'grenobleski://auth').strip() or 'grenobleski://auth'
    separator = '&' if '?' in app_redirect_base else '?'
    payload = urlencode(
        {
            'token': token.key,
            'email': request.user.email or '',
            'name': display_name,
        }
    )
    deep_link_url = f"{app_redirect_base}{separator}{payload}"

    if app_redirect_base.startswith(('http://', 'https://')):
        response = HttpResponse(status=302)
        response['Location'] = deep_link_url
        return response

    escaped_url = escape(deep_link_url, quote=True)
    return HttpResponse(
        f"""<!doctype html>
<html lang=\"en\">
    <head>
        <meta charset=\"utf-8\">
        <meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">
        <meta http-equiv=\"refresh\" content=\"0;url={escaped_url}\">
        <title>Open GrenobleSki</title>
        <style>
            body {{ font-family: Arial, sans-serif; background: #f5f7fb; color: #172033; margin: 0; }}
            main {{ max-width: 32rem; margin: 10vh auto; background: #fff; padding: 2rem; border-radius: 1rem; box-shadow: 0 20px 40px rgba(23, 32, 51, 0.12); }}
            a {{ display: inline-block; margin-top: 1rem; padding: 0.9rem 1.2rem; background: #0f766e; color: #fff; text-decoration: none; border-radius: 0.75rem; font-weight: 600; }}
            p {{ line-height: 1.5; }}
        </style>
    </head>
    <body>
        <main>
            <h1>Open GrenobleSki</h1>
            <p>If the app does not open automatically, tap the button below.</p>
            <a href=\"{escaped_url}\">Open the app</a>
        </main>
        <script>
            const target = {deep_link_url!r};
            window.location.replace(target);
            setTimeout(() => window.location.href = target, 700);
        </script>
    </body>
</html>""",
        content_type='text/html; charset=utf-8',
    )


@require_GET
def mobile_token_login(request):
    token_value = (request.GET.get('token') or '').strip()
    next_url = (request.GET.get('next') or '/').strip() or '/'

    if not url_has_allowed_host_and_scheme(
        next_url,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ) and not next_url.startswith('/'):
        next_url = '/'

    if not token_value:
        return redirect(f"{reverse('account_login')}?next={quote_plus(next_url)}")

    token = Token.objects.select_related('user').filter(key=token_value).first()
    if token is None:
        return redirect(f"{reverse('account_login')}?next={quote_plus(next_url)}")

    login(request, token.user, backend='skistation_project.backends.EmailOrUsernameModelBackend')
    return redirect(next_url)
    
@login_required(login_url='login')
def ski_material_listings(request):
    saved_filters_qs = MarketplaceSavedFilter.objects.filter(user=request.user).order_by('-updated_at')
    max_saved_filters = 10

    if request.method == 'POST' and request.POST.get('filter_action'):
        filter_action = request.POST.get('filter_action', '').strip()
        filter_query = request.POST.get('filter_query', '').strip()

        if filter_action == 'save':
            filter_name = request.POST.get('filter_name', '').strip()
            if not filter_name:
                messages.error(request, _('Nom de filtre requis.'))
            else:
                MarketplaceSavedFilter.objects.update_or_create(
                    user=request.user,
                    name=filter_name[:40],
                    defaults={'query': filter_query[:500]},
                )

                # Keep only the most recent N saved filters per user.
                stale_ids = list(
                    MarketplaceSavedFilter.objects.filter(user=request.user)
                    .order_by('-updated_at')
                    .values_list('id', flat=True)[max_saved_filters:]
                )
                if stale_ids:
                    MarketplaceSavedFilter.objects.filter(id__in=stale_ids).delete()

                messages.success(request, _('Filtre enregistre.'))

        if filter_action == 'delete':
            filter_name = request.POST.get('filter_name', '').strip()
            MarketplaceSavedFilter.objects.filter(user=request.user, name=filter_name).delete()
            messages.success(request, _('Filtre supprime.'))

        redirect_query = f"?{filter_query}" if filter_query else ''
        return redirect(f"{reverse('ski_material_listings')}{redirect_query}")

    base_queryset = SkiMaterialListing.objects.select_related('user', 'ski_station').prefetch_related('images').order_by('-posted_at')
    filtered_listings = base_queryset

    preset = request.GET.get('preset', '').strip().lower()
    q = request.GET.get('q', '').strip()
    transaction_type = request.GET.get('transaction_type', '').strip()
    material_type = request.GET.get('material_type', '').strip()
    condition = request.GET.get('condition', '').strip()
    city = request.GET.get('city', '').strip()
    min_price = request.GET.get('min_price', '').strip()
    max_price = request.GET.get('max_price', '').strip()
    mine_only = request.GET.get('my_listings', '').strip().lower() in ('1', 'true', 'yes')
    sort = request.GET.get('sort', 'recent').strip() or 'recent'
    per_page_raw = request.GET.get('per_page', '9').strip()

    # Fast presets for common marketplace journeys on mobile and desktop.
    if preset == 'weekend':
        if not transaction_type:
            transaction_type = 'rent'
        if not max_price:
            max_price = '120'
        if 'sort' not in request.GET:
            sort = 'price_asc'
    elif preset == 'budget':
        if not max_price:
            max_price = '200'
        if condition == '':
            condition = 'good'
        if 'sort' not in request.GET:
            sort = 'price_asc'
    elif preset == 'premium':
        if not condition:
            condition = 'excellent'
        if 'sort' not in request.GET:
            sort = 'price_desc'
    elif preset == 'safety':
        if not material_type:
            material_type = 'helmet'
        if not transaction_type:
            transaction_type = 'rent'

    if q:
        filtered_listings = filtered_listings.filter(
            Q(title__icontains=q)
            | Q(description__icontains=q)
            | Q(city__icontains=q)
            | Q(brand__icontains=q)
            | Q(size__icontains=q)
            | Q(user__username__icontains=q)
            | Q(ski_station__name__icontains=q)
        )
    if transaction_type:
        filtered_listings = filtered_listings.filter(transaction_type=transaction_type)
    if material_type:
        filtered_listings = filtered_listings.filter(material_type=material_type)
    if condition:
        filtered_listings = filtered_listings.filter(condition=condition)
    if city:
        filtered_listings = filtered_listings.filter(city__icontains=city)
    if min_price:
        filtered_listings = filtered_listings.filter(price__gte=min_price)
    if max_price:
        filtered_listings = filtered_listings.filter(price__lte=max_price)

    if request.method == 'POST':
        form = SkiMaterialListingForm(request.POST, request.FILES)
        if form.is_valid():
            listing = form.save(commit=False)
            listing.user = request.user  # Set the current user as the listing creator
            listing.save()

            uploaded_images = request.FILES.getlist('images')
            if not listing.image and uploaded_images:
                first_image = uploaded_images[0].read()
                if first_image:
                    listing.image = first_image
                    listing.save(update_fields=['image'])
                uploaded_images[0].seek(0)
            form.save_extra_images(listing, uploaded_images)

            return redirect('ski_material_listings')
    else:
        form = SkiMaterialListingForm()

    choice_labels = get_marketplace_choices(translation.get_language())

    sort_choices = {
        'recent': '-posted_at',
        'oldest': 'posted_at',
        'price_asc': 'price',
        'price_desc': '-price',
        'title_asc': 'title',
    }
    if sort not in sort_choices:
        sort = 'recent'

    try:
        per_page = int(per_page_raw)
    except (TypeError, ValueError):
        per_page = 9
    if per_page not in (9, 18, 30):
        per_page = 9

    my_filtered_qs = filtered_listings.filter(user=request.user)
    marketplace_filtered_qs = filtered_listings.exclude(user=request.user)

    visible_queryset = my_filtered_qs if mine_only else marketplace_filtered_qs
    visible_queryset = visible_queryset.order_by(sort_choices[sort], '-id')

    paginator = Paginator(visible_queryset, per_page)
    page_obj = paginator.get_page(request.GET.get('page'))

    seller_ids = {item.user_id for item in page_obj.object_list}
    seller_rating_map = {
        row['rated_user']: {
            'avg': row['avg'],
            'count': row['count'],
        }
        for row in MarketplaceUserRating.objects.filter(rated_user_id__in=seller_ids)
        .values('rated_user')
        .annotate(avg=Avg('score'), count=Count('id'))
    }
    for item in page_obj.object_list:
        stats = seller_rating_map.get(item.user_id)
        item.seller_rating_avg = stats['avg'] if stats else None
        item.seller_rating_count = stats['count'] if stats else 0

    query_params = request.GET.copy()
    query_params.pop('page', None)
    pagination_query = query_params.urlencode()

    transaction_totals = {
        item['transaction_type']: item['total']
        for item in filtered_listings.values('transaction_type').annotate(total=Count('id'))
    }
    material_totals = {
        item['material_type']: item['total']
        for item in filtered_listings.values('material_type').annotate(total=Count('id'))
    }

    transaction_stats = [
        {
            'code': code,
            'label': label,
            'total': transaction_totals.get(code, 0),
        }
        for code, label in choice_labels['transaction_type']
    ]
    material_stats = [
        {
            'code': code,
            'label': label,
            'total': material_totals.get(code, 0),
        }
        for code, label in choice_labels['material_type']
    ]

    visible_total_count = visible_queryset.count()
    facilities = {
        'with_photo_count': filtered_listings.exclude(image__isnull=True).count(),
        'with_station_count': filtered_listings.exclude(ski_station__isnull=True).count(),
        'mine_count': my_filtered_qs.count(),
        'market_count': marketplace_filtered_qs.count(),
    }

    return render(
        request,
        'ski_material_listings.html',
        {
            'form': form,
            'listings': filtered_listings,
            'listings_page': page_obj,
            'mine_only': mine_only,
            'visible_total_count': visible_total_count,
            'selected_transaction_type': transaction_type,
            'selected_material_type': material_type,
            'selected_condition': condition,
            'query_text': q,
            'preset': preset,
            'sort': sort,
            'per_page': per_page,
            'min_price': min_price,
            'max_price': max_price,
            'city': city,
            'pagination_query': pagination_query,
            'current_filter_query': pagination_query,
            'saved_filters': saved_filters_qs,
            'saved_filters_limit': max_saved_filters,
            'transaction_stats': transaction_stats,
            'material_stats': material_stats,
            'facilities': facilities,
            'material_choices': choice_labels['material_type'],
            'condition_choices': choice_labels['condition'],
            'transaction_choices': choice_labels['transaction_type'],
        },
    )

def listing_detail(request, id):
    listing = get_object_or_404(SkiMaterialListing, id=id)
    gallery_images = listing.images.all()
    seller_pending_deals = MarketplaceDeal.objects.none()

    if request.method == 'POST' and request.user.is_authenticated and request.user != listing.user:
        form_type = request.POST.get('form_type', '').strip()

        # Backward compatibility: legacy templates/tests post only `body` without form_type.
        if not form_type and (request.POST.get('body') or '').strip():
            form_type = 'contact'

        if form_type == 'contact':
            body = request.POST.get('body', '').strip()
            if body:
                Message.objects.create(
                    sender=request.user,
                    recipient=listing.user,
                    subject=f"A propos de: {listing.title}",
                    body=body,
                )
                messages.success(request, 'Message envoye au vendeur.')
            return redirect('listing_detail', id=listing.id)

        if form_type == 'deal_request':
            MarketplaceDeal.objects.get_or_create(
                listing=listing,
                buyer=request.user,
                defaults={'seller': listing.user},
            )
            messages.success(request, 'Demande de transaction envoyee.')
            return redirect('listing_detail', id=listing.id)

        if form_type == 'deal_confirm_buyer':
            deal, _ = MarketplaceDeal.objects.get_or_create(
                listing=listing,
                buyer=request.user,
                defaults={'seller': listing.user},
            )
            deal.buyer_confirmed = True
            deal.save(update_fields=['buyer_confirmed', 'updated_at'])
            messages.success(request, 'Vous avez confirme la transaction.')
            return redirect('listing_detail', id=listing.id)

        if form_type == 'rating':
            try:
                score = int(request.POST.get('score', '').strip())
            except (TypeError, ValueError):
                score = 0
            comment = request.POST.get('comment', '').strip()
            verified_deal = MarketplaceDeal.objects.filter(
                listing=listing,
                buyer=request.user,
                seller=listing.user,
                buyer_confirmed=True,
                seller_confirmed=True,
            ).exists()
            if not verified_deal:
                messages.error(request, 'La note est disponible uniquement pour une transaction confirmee par les deux parties.')
            elif score not in (1, 2, 3, 4, 5):
                messages.error(request, 'Note invalide.')
            else:
                MarketplaceUserRating.objects.update_or_create(
                    listing=listing,
                    rater=request.user,
                    defaults={
                        'rated_user': listing.user,
                        'score': score,
                        'comment': comment[:300],
                    },
                )
                messages.success(request, 'Merci pour votre note.')
            return redirect('listing_detail', id=listing.id)

    if request.method == 'POST' and request.user.is_authenticated and request.user == listing.user:
        form_type = request.POST.get('form_type', '').strip()
        if form_type == 'deal_confirm_seller':
            deal_id = request.POST.get('deal_id', '').strip()
            deal = MarketplaceDeal.objects.filter(id=deal_id, listing=listing, seller=request.user).first()
            if deal:
                deal.seller_confirmed = True
                deal.save(update_fields=['seller_confirmed', 'updated_at'])
                messages.success(request, 'Transaction confirmee cote vendeur.')
            return redirect('listing_detail', id=listing.id)

    seller_rating_stats = MarketplaceUserRating.objects.filter(rated_user=listing.user).aggregate(
        avg=Avg('score'),
        count=Count('id'),
    )

    score_rows = MarketplaceUserRating.objects.filter(rated_user=listing.user).values('score').annotate(total=Count('id'))
    score_count_map = {row['score']: row['total'] for row in score_rows}
    total_scores = seller_rating_stats.get('count') or 0
    seller_rating_breakdown = []
    for score in (5, 4, 3, 2, 1):
        score_total = score_count_map.get(score, 0)
        pct = int(round((score_total * 100) / total_scores)) if total_scores else 0
        seller_rating_breakdown.append({'score': score, 'total': score_total, 'pct': pct})

    existing_user_rating = None
    user_deal = None
    can_rate = False
    if request.user.is_authenticated and request.user != listing.user:
        existing_user_rating = MarketplaceUserRating.objects.filter(listing=listing, rater=request.user).first()
        user_deal = MarketplaceDeal.objects.filter(listing=listing, buyer=request.user).first()
        can_rate = bool(user_deal and user_deal.buyer_confirmed and user_deal.seller_confirmed)

    if request.user.is_authenticated and request.user == listing.user:
        seller_pending_deals = MarketplaceDeal.objects.filter(listing=listing, seller=request.user).select_related('buyer')[:20]

    listing_ratings = MarketplaceUserRating.objects.filter(listing=listing).select_related('rater')[:10]

    return render(
        request,
        'listing_detail.html',
        {
            'listing': listing,
            'gallery_images': gallery_images,
            'seller_rating_avg': seller_rating_stats.get('avg'),
            'seller_rating_count': seller_rating_stats.get('count') or 0,
            'seller_rating_breakdown': seller_rating_breakdown,
            'existing_user_rating': existing_user_rating,
            'user_deal': user_deal,
            'can_rate': can_rate,
            'seller_pending_deals': seller_pending_deals,
            'listing_ratings': listing_ratings,
        },
    )


def ski_partners(request):
    kind = request.GET.get('kind', '').strip().lower()
    station_id = request.GET.get('station', '').strip()
    level = request.GET.get('level', '').strip()
    city = request.GET.get('city', '').strip()

    posts = SkiPartnerPost.objects.filter(is_active=True).select_related('user', 'ski_station').annotate(report_count=Count('reports'))
    posts = posts.filter(report_count__lt=3)
    if kind == 'carpool':
        posts = posts.filter(_carpool_keyword_filter())
    if station_id:
        posts = posts.filter(ski_station_id=station_id)
    if level:
        posts = posts.filter(skill_level=level)
    if city:
        posts = posts.filter(city__icontains=city)

    if request.method == 'POST' and request.user.is_authenticated:
        form_type = request.POST.get('form_type', '').strip()
        if form_type == 'delete':
            post_id = request.POST.get('post_id', '').strip()
            post = SkiPartnerPost.objects.filter(id=post_id, user=request.user).first()
            if post:
                post.delete()
                messages.success(request, 'Annonce partenaire supprimee.')
            return redirect('covoiturage' if kind == 'carpool' else 'ski_partners')

        if form_type == 'report':
            post_id = request.POST.get('post_id', '').strip()
            reason = request.POST.get('reason', '').strip()
            post = SkiPartnerPost.objects.filter(id=post_id, is_active=True).first()
            if post and post.user_id != request.user.id:
                SkiPartnerReport.objects.update_or_create(
                    post=post,
                    reporter=request.user,
                    defaults={'reason': reason[:220]},
                )
                report_count = SkiPartnerReport.objects.filter(post=post).count()
                if report_count >= 3:
                    post.is_active = False
                    post.save(update_fields=['is_active'])
                messages.success(request, 'Signalement enregistre.')
            return redirect('covoiturage' if kind == 'carpool' else 'ski_partners')

        if form_type == 'reserve' and kind == 'carpool':
            post_id = request.POST.get('post_id', '').strip()
            seats_requested = request.POST.get('seats', '1').strip()
            try:
                seats_requested = max(1, int(seats_requested))
            except ValueError:
                seats_requested = 1

            post = SkiPartnerPost.objects.filter(id=post_id, is_active=True).first()
            if not post or not post.is_carpool:
                messages.error(request, 'Covoiturage introuvable.')
                return redirect('covoiturage')
            if post.user_id == request.user.id:
                messages.error(request, 'Impossible de reserver votre propre trajet.')
                return redirect('covoiturage')

            if seats_requested > int(post.total_seats or 0):
                messages.error(request, f'Impossible de demander plus de {int(post.total_seats or 0)} place(s).')
                return redirect('covoiturage')

            CarpoolReservation.objects.update_or_create(
                post=post,
                user=request.user,
                defaults={
                    'seats_reserved': seats_requested,
                    'status': CarpoolReservation.STATUS_PENDING,
                },
            )
            _send_platform_message(
                sender=request.user,
                recipient=post.user,
                subject=f'Demande de reservation: {post.title}',
                body=(
                    f"{request.user.username} a demande {seats_requested} place(s) pour votre covoiturage "
                    f"\"{post.title}\"."
                ),
            )
            messages.success(request, 'Demande de reservation envoyee. En attente de validation.')
            return redirect('covoiturage')

        if form_type == 'cancel_reserve' and kind == 'carpool':
            post_id = request.POST.get('post_id', '').strip()
            reservation = CarpoolReservation.objects.filter(
                post_id=post_id,
                user=request.user,
                status__in=[CarpoolReservation.STATUS_PENDING, CarpoolReservation.STATUS_ACTIVE],
            ).first()
            if reservation:
                reservation.status = CarpoolReservation.STATUS_CANCELLED
                reservation.save(update_fields=['status', 'updated_at'])
                _send_platform_message(
                    sender=request.user,
                    recipient=reservation.post.user,
                    subject=f'Annulation de reservation: {reservation.post.title}',
                    body=(
                        f"{request.user.username} a annule sa reservation de {reservation.seats_reserved} place(s) "
                        f"sur votre covoiturage \"{reservation.post.title}\"."
                    ),
                )
                messages.success(request, 'Demande/reservation annulee.')
            return redirect('covoiturage')

        if form_type == 'approve_reserve' and kind == 'carpool':
            post_id = request.POST.get('post_id', '').strip()
            reservation_id = request.POST.get('reservation_id', '').strip()

            with transaction.atomic():
                post = (
                    SkiPartnerPost.objects.select_for_update()
                    .filter(id=post_id, is_active=True, is_carpool=True, user=request.user)
                    .first()
                )
                reservation = (
                    CarpoolReservation.objects.select_for_update()
                    .filter(id=reservation_id, post_id=post_id, status=CarpoolReservation.STATUS_PENDING)
                    .select_related('user', 'post')
                    .first()
                )
                if not post or not reservation:
                    messages.error(request, 'Demande de reservation introuvable.')
                    return redirect('covoiturage')

                seats_taken = int(
                    CarpoolReservation.objects.filter(post=post, status=CarpoolReservation.STATUS_ACTIVE)
                    .exclude(id=reservation.id)
                    .aggregate(total=Sum('seats_reserved'))['total']
                    or 0
                )
                seats_left = max(int(post.total_seats or 0) - seats_taken, 0)
                if int(reservation.seats_reserved or 0) > seats_left:
                    messages.error(request, f'Impossible de valider: seulement {seats_left} place(s) restante(s).')
                    return redirect('covoiturage')

                reservation.status = CarpoolReservation.STATUS_ACTIVE
                reservation.save(update_fields=['status', 'updated_at'])

            _send_platform_message(
                sender=request.user,
                recipient=reservation.user,
                subject=f'Reservation approuvee: {reservation.post.title}',
                body=(
                    f"Votre demande de {reservation.seats_reserved} place(s) pour \"{reservation.post.title}\" "
                    'a ete approuvee par l\'organisateur.'
                ),
            )
            messages.success(request, 'Demande approuvee.')
            return redirect('covoiturage')

        if form_type == 'reject_reserve' and kind == 'carpool':
            post_id = request.POST.get('post_id', '').strip()
            reservation_id = request.POST.get('reservation_id', '').strip()
            reservation = CarpoolReservation.objects.filter(
                id=reservation_id,
                post_id=post_id,
                post__user=request.user,
                post__is_carpool=True,
                status=CarpoolReservation.STATUS_PENDING,
            ).select_related('user', 'post').first()
            if reservation:
                reservation.status = CarpoolReservation.STATUS_REJECTED
                reservation.save(update_fields=['status', 'updated_at'])
                _send_platform_message(
                    sender=request.user,
                    recipient=reservation.user,
                    subject=f'Reservation refusee: {reservation.post.title}',
                    body=(
                        f"Votre demande de reservation pour \"{reservation.post.title}\" a ete refusee."
                    ),
                )
                messages.success(request, 'Demande refusee.')
            return redirect('covoiturage')

    post_list = list(posts[:60])
    for post in post_list:
        post.organizer_display = _partner_organizer_display(post.user)
        if post.is_carpool:
            post.my_reservation = (
                CarpoolReservation.objects.filter(
                    post=post,
                    user=request.user,
                    status__in=[CarpoolReservation.STATUS_PENDING, CarpoolReservation.STATUS_ACTIVE],
                ).first()
                if request.user.is_authenticated
                else None
            )
            post.pending_reservations = (
                list(
                    CarpoolReservation.objects.filter(
                        post=post,
                        status=CarpoolReservation.STATUS_PENDING,
                    )
                    .select_related('user')
                    .order_by('created_at')[:20]
                )
                if request.user.is_authenticated and request.user.id == post.user_id
                else []
            )

    # Statistiques top stations/services
    top_stations_services = (
        SkiStation.objects.annotate(count=Count('servicestore', distinct=True))
        .order_by('-count', 'name')[:5]
        .values('name', 'count')
    )
    total_partners = SkiPartnerPost.objects.filter(is_active=True).count()
    total_carpools = SkiPartnerPost.objects.filter(
        is_active=True,
    ).filter(_carpool_keyword_filter()).count()

    return render(
        request,
        'ski_partners.html',
        {
            'partner_posts': post_list,
            'stations': SkiStation.objects.order_by('name'),
            'selected_station': station_id,
            'selected_level': level,
            'selected_city': city,
            'level_choices': SkiPartnerPost.LEVEL_CHOICES,
            'top_stations_services': top_stations_services,
            'total_partners': total_partners,
            'total_carpools': total_carpools,
            'is_carpool_page': kind == 'carpool',
            'kind': kind,
        },
    )


def covoiturage(request):
    request.GET = request.GET.copy()
    request.GET['kind'] = 'carpool'
    return ski_partners(request)


@login_required
def my_carpool_reservations(request):
    if request.method == 'POST':
        form_type = (request.POST.get('form_type') or '').strip()
        if form_type == 'cancel':
            reservation_id = (request.POST.get('reservation_id') or '').strip()
            reservation = CarpoolReservation.objects.filter(
                id=reservation_id,
                user=request.user,
                status__in=[CarpoolReservation.STATUS_PENDING, CarpoolReservation.STATUS_ACTIVE],
            ).select_related('post').first()
            if reservation:
                reservation.status = CarpoolReservation.STATUS_CANCELLED
                reservation.save(update_fields=['status', 'updated_at'])
                _send_platform_message(
                    sender=request.user,
                    recipient=reservation.post.user,
                    subject=f'Annulation de reservation: {reservation.post.title}',
                    body=(
                        f"{request.user.username} a annule sa reservation ({reservation.seats_reserved} place(s)) "
                        f"pour votre covoiturage \"{reservation.post.title}\"."
                    ),
                )
                messages.success(request, 'Demande/reservation annulee.')
            return redirect('my_carpool_reservations')

    reservations = list(
        CarpoolReservation.objects.filter(
            user=request.user,
            status__in=[CarpoolReservation.STATUS_PENDING, CarpoolReservation.STATUS_ACTIVE],
            post__is_active=True,
            post__is_carpool=True,
        )
        .select_related('post', 'post__ski_station', 'post__user')
        .order_by('post__departure_datetime', '-created_at')[:120]
    )

    now_dt = timezone.now()
    upcoming_count = sum(
        1 for reservation in reservations if reservation.post.departure_datetime and reservation.post.departure_datetime >= now_dt
    )

    return render(
        request,
        'my_carpool_reservations.html',
        {
            'reservations': reservations,
            'upcoming_count': upcoming_count,
        },
    )


@login_required
def ski_partner_publish(request):
    kind = (request.GET.get('kind') or request.POST.get('kind') or '').strip().lower()
    is_carpool_mode = kind == 'carpool'

    if request.method == 'POST':
        title = request.POST.get('title', '').strip()
        message_body = request.POST.get('message', '').strip()
        skill_level = request.POST.get('skill_level', SkiPartnerPost.LEVEL_INTERMEDIATE).strip()
        preferred_date = request.POST.get('preferred_date', '').strip() or None
        city_post = request.POST.get('city', '').strip()
        station_post = request.POST.get('ski_station', '').strip() or None
        departure_city = request.POST.get('departure_city', '').strip()
        departure_date = request.POST.get('departure_date', '').strip()
        departure_time = request.POST.get('departure_time', '').strip()
        vehicle_image_url = request.POST.get('vehicle_image_url', '').strip()
        carpool_mode = request.POST.get('carpool_mode', SkiPartnerPost.CARPOOL_OFFER).strip()
        total_seats_raw = request.POST.get('total_seats', '1').strip()

        try:
            total_seats = max(1, int(total_seats_raw or '1'))
        except ValueError:
            total_seats = 1

        valid_levels = {choice[0] for choice in SkiPartnerPost.LEVEL_CHOICES}
        if carpool_mode not in {choice[0] for choice in SkiPartnerPost.CARPOOL_MODE_CHOICES}:
            carpool_mode = SkiPartnerPost.CARPOOL_OFFER
        title = _mask_sensitive_contact_data(title[:120])
        message_body = _mask_sensitive_contact_data(message_body)

        active_count = SkiPartnerPost.objects.filter(user=request.user, is_active=True).count()
        latest_post = SkiPartnerPost.objects.filter(user=request.user).order_by('-created_at').first()
        too_soon = bool(
            latest_post and latest_post.created_at >= timezone.now() - timedelta(minutes=PARTNER_POST_COOLDOWN_MINUTES)
        )

        if not title or not message_body:
            messages.error(request, 'Titre et description requis.')
        elif skill_level not in valid_levels:
            messages.error(request, 'Niveau invalide.')
        elif active_count >= PARTNER_POST_ACTIVE_LIMIT:
            messages.error(request, 'Limite atteinte: desactivez/supprimez une sortie active avant d\'en publier une nouvelle.')
        elif too_soon:
            messages.error(request, 'Publication trop rapide. Merci d\'attendre quelques minutes avant une nouvelle annonce.')
        elif preferred_date:
            try:
                parsed_date = datetime.strptime(preferred_date, '%d/%m/%Y').date()
            except ValueError:
                try:
                    parsed_date = date.fromisoformat(preferred_date)
                except ValueError:
                    parsed_date = None
            if not parsed_date:
                messages.error(request, 'Date invalide.')
                return redirect('ski_partner_publish')
            if parsed_date < timezone.localdate():
                messages.error(request, 'La date de sortie doit etre aujourd\'hui ou plus tard.')
                return redirect('ski_partner_publish')
            preferred_date = parsed_date

        departure_dt = None
        if is_carpool_mode:
            if not departure_city:
                messages.error(request, 'Ville de depart requise pour un covoiturage.')
                return redirect('ski_partner_publish')
            if not departure_date or not departure_time:
                messages.error(request, 'Date et heure de depart requises pour un covoiturage.')
                return redirect('ski_partner_publish')
            try:
                try:
                    parsed_departure_date = datetime.strptime(departure_date, '%d/%m/%Y').date()
                except ValueError:
                    parsed_departure_date = date.fromisoformat(departure_date)
                departure_dt = timezone.make_aware(datetime.combine(
                    parsed_departure_date,
                    datetime.strptime(departure_time, '%H:%M').time(),
                ))
            except ValueError:
                messages.error(request, 'Date/heure de depart invalide.')
                return redirect('ski_partner_publish')
            if departure_dt < timezone.now():
                messages.error(request, 'Le depart doit etre dans le futur.')
                return redirect('ski_partner_publish')

        post = SkiPartnerPost.objects.create(
            user=request.user,
            ski_station_id=int(station_post) if station_post and station_post.isdigit() else None,
            title=title,
            message=message_body,
            city=city_post[:80],
            skill_level=skill_level,
            preferred_date=preferred_date,
            is_carpool=is_carpool_mode,
            carpool_mode=carpool_mode if is_carpool_mode else SkiPartnerPost.CARPOOL_OFFER,
            departure_city=(departure_city or city_post)[:80] if is_carpool_mode else '',
            departure_datetime=departure_dt,
            total_seats=total_seats if is_carpool_mode else 1,
            vehicle_image_url=vehicle_image_url if is_carpool_mode else '',
        )
        if is_carpool_mode:
            _notify_carpool_watchers(post, request.user)
        messages.success(request, 'Sortie partenaire publiee.')
        return redirect('covoiturage' if is_carpool_mode else 'ski_partners')

    return render(
        request,
        'ski_partner_publish.html',
        {
            'stations': SkiStation.objects.order_by('name'),
            'level_choices': SkiPartnerPost.LEVEL_CHOICES,
            'is_carpool_mode': is_carpool_mode,
        },
    )


def trail_maps(request):
    return render(request, 'trail_maps.html', {'trail_destinations': [
        ('Fort de la Bastille', 'Fort de la Bastille, Grenoble', 'easy'),
        ('Mont Jalla', 'Mont Jalla, Grenoble', 'medium'),
        ('Quais de l’Isère', 'Quai Stéphane Jay, Grenoble', 'easy'),
        ('Le Moucherotte', 'Le Moucherotte, France', 'hard'),
    ]})


def mountain_tips(request):
    language = getattr(request, 'LANGUAGE_CODE', 'fr')
    tips = {
        'fr': [('Avant de partir', 'Consultez la météo, la neige, le vent et les alertes officielles.'), ('Équipement', 'Prenez eau, téléphone chargé, vêtements adaptés et une carte hors connexion.'), ('Sur le terrain', 'Restez sur l’itinéraire choisi, prévenez un proche et renoncez si les conditions changent.')],
        'en': [('Before leaving', 'Check weather, snow, wind and official alerts.'), ('Equipment', 'Carry water, a charged phone, suitable layers and an offline map.'), ('On the trail', 'Stay on your route, tell someone your plan and turn back if conditions change.')],
        'pt': [('Antes de sair', 'Consulte o tempo, a neve, o vento e os alertas oficiais.'), ('Equipamento', 'Leve água, telefone carregado, roupa adequada e mapa offline.'), ('No percurso', 'Siga a rota, avise alguém e volte se as condições mudarem.')],
        'it': [('Prima di partire', 'Controlla meteo, neve, vento e allerte ufficiali.'), ('Equipaggiamento', 'Porta acqua, telefono carico, abbigliamento adatto e una mappa offline.'), ('Sul sentiero', 'Segui il percorso, informa qualcuno e torna indietro se le condizioni cambiano.')],
        'es': [('Antes de salir', 'Consulta el tiempo, la nieve, el viento y las alertas oficiales.'), ('Equipo', 'Lleva agua, teléfono cargado, ropa adecuada y un mapa sin conexión.'), ('En el sendero', 'Sigue la ruta, avisa a alguien y regresa si cambian las condiciones.')],
        'de': [('Vor dem Aufbruch', 'Prüfe Wetter, Schnee, Wind und offizielle Warnungen.'), ('Ausrüstung', 'Nimm Wasser, ein geladenes Telefon, passende Kleidung und eine Offline-Karte mit.'), ('Unterwegs', 'Bleib auf deiner Route, informiere jemanden und kehre bei Wetterwechsel um.')],
    }.get(language, [])
    return render(request, 'mountain_tips.html', {'tips': tips})


def accommodations(request):
    def parse_stay_date(value):
        value = (value or '').strip()[:10]
        for date_format in ('%d/%m/%Y', '%Y-%m-%d'):
            try:
                parsed = datetime.strptime(value, date_format).date()
                return parsed.isoformat(), parsed.strftime('%d/%m/%Y')
            except ValueError:
                continue
        return '', ''

    destination = (request.GET.get('destination') or 'Grenoble').strip()[:120]
    checkin, checkin_display = parse_stay_date(request.GET.get('checkin'))
    checkout, checkout_display = parse_stay_date(request.GET.get('checkout'))
    guests = max(1, min(int(request.GET.get('guests') or 2), 16)) if (request.GET.get('guests') or '2').isdigit() else 2
    rooms = max(1, min(int(request.GET.get('rooms') or 1), 8)) if (request.GET.get('rooms') or '1').isdigit() else 1
    lodging_type = (request.GET.get('lodging_type') or '').strip()[:30]
    amenities = request.GET.getlist('amenities')
    max_price = request.GET.get('max_price', '').strip()
    sort = request.GET.get('sort', 'recommended').strip()
    try:
        max_price_value = int(max_price) if max_price else 500
    except ValueError:
        max_price_value = 500
    fallback_catalog = [
        {'name': 'OKKO Hotels Grenoble Centre', 'destination': 'Grenoble', 'type': 'hotel', 'price': 118, 'rating': 8.5, 'reviews': 991, 'distance': 0, 'ski_minutes': 35, 'amenities': ['pet-friendly'], 'provider': 'booking', 'provider_url': 'https://www.booking.com/hotel/fr/okko-hotels-grenoble-jardin-hoche.fr.html', 'photos': ['https://hapi.mmcreation.com/hapidam/f8521bfa-5ad0-4688-85c8-b67836f820ac/okko-hotels-officielles-grenoble-jardin-hoche-029.jpg?w=960&h=960&mode=ratio&coi=50%2C50', 'https://hapi.mmcreation.com/hapidam/4dd71f70-d360-4125-b8ca-158c92e20304/Grenoble_chambre_classique5.jpg.jpg?size=lg']},
        {'name': 'Joy Villard de Lans', 'destination': 'Villard-de-Lans', 'type': 'hotel', 'price': 112, 'rating': 8.5, 'reviews': 128, 'distance': 34, 'ski_minutes': 6, 'amenities': ['parking', 'pet-friendly'], 'provider': 'booking', 'provider_url': 'https://www.booking.com/hotel/fr/roseraie.fr.html'},
        {'name': 'Grandes Rousses Hotel & Spa', 'destination': 'Alpe d’Huez', 'type': 'hotel', 'price': 189, 'rating': 8.7, 'reviews': 509, 'distance': 65, 'ski_minutes': 3, 'amenities': ['parking'], 'provider': 'booking', 'provider_url': 'https://www.booking.com/hotel/fr/grandes-rousses.fr.html', 'photos': ['https://www.hotelgrandesrousses.com/_novaimg/galleria/1534878.jpg', 'https://media.grenoble-tourisme.com/photos/structure_33495/40506006.jpg']},
        {'name': 'Hotel Le Beau Site', 'destination': 'Saint-Pierre-de-Chartreuse', 'type': 'hotel', 'price': 107, 'rating': 8.8, 'reviews': 250, 'distance': 32, 'ski_minutes': 5, 'amenities': ['parking'], 'provider': 'booking', 'provider_url': 'https://www.booking.com/hotel/fr/le-beau-site-st-pierre-de-chartreuse.fr.html'},
    ]
    cached_places = AccommodationPlace.objects.all()
    if destination:
        cached_places = cached_places.filter(Q(city__icontains=destination) | Q(name__icontains=destination) | Q(address__icontains=destination))
    cached_catalog = [{
        'name': place.name, 'destination': place.city or 'Isère', 'type': place.accommodation_type,
        'price': None, 'rating': None, 'reviews': None, 'distance': None, 'ski_minutes': None,
        'amenities': [], 'provider': 'osm', 'provider_url': place.website_url,
        'photos': place.image_urls,
    } for place in cached_places[:120]]
    accommodation_catalog = cached_catalog or fallback_catalog
    accommodation_catalog = list({item['name'].casefold(): item for item in accommodation_catalog}.values())
    destination_query = destination.lower()
    results = accommodation_catalog if cached_catalog else [item for item in accommodation_catalog if not destination_query or destination_query in item['destination'].lower() or item['destination'].lower() in destination_query]
    if lodging_type:
        results = [item for item in results if item['type'] == lodging_type]
    if max_price_value < 500:
        results = [item for item in results if item['price'] is None or item['price'] <= max_price_value]
    if amenities:
        results = [item for item in results if all(amenity in item['amenities'] for amenity in amenities)]
    if sort == 'price':
        results.sort(key=lambda item: item['price'] if item['price'] is not None else 999999)
    elif sort == 'rating':
        results.sort(key=lambda item: item['rating'] if item['rating'] is not None else -1, reverse=True)
    elif sort == 'distance':
        results.sort(key=lambda item: item['distance'] if item['distance'] is not None else 999999)
    from urllib.parse import urlencode, quote
    booking_params = {'ss': destination, 'group_adults': guests, 'no_rooms': rooms}
    if checkin:
        booking_params['checkin'] = checkin
    if checkout:
        booking_params['checkout'] = checkout
    if lodging_type:
        booking_params['nflt'] = f'type={lodging_type}'
    booking_url = 'https://www.booking.com/searchresults.html?' + urlencode(booking_params)
    airbnb_url = f"https://www.airbnb.com/s/{quote(destination)}/homes?{urlencode({'adults': guests, 'checkin': checkin, 'checkout': checkout})}"
    for item in results:
        item_destination = item['destination']
        item_booking_params = dict(booking_params, ss=f"{item['name']}, {item_destination}")
        item['booking_url'] = 'https://www.booking.com/searchresults.html?' + urlencode(item_booking_params)
        item['airbnb_url'] = f"https://www.airbnb.com/s/{quote(item_destination)}/homes?{urlencode({'adults': guests, 'checkin': checkin, 'checkout': checkout})}"
        item['detail_url'] = item['booking_url']
    page_obj = Paginator(results, 12).get_page(request.GET.get('page'))
    query_without_page = request.GET.copy()
    query_without_page.pop('page', None)
    return render(request, 'accommodations.html', {
        'destination': destination, 'checkin': checkin_display, 'checkout': checkout_display,
        'guests': guests, 'rooms': rooms, 'lodging_type': lodging_type,
        'amenities': amenities, 'booking_url': booking_url, 'airbnb_url': airbnb_url,
        'results': page_obj.object_list, 'result_count': page_obj.paginator.count,
        'page_obj': page_obj, 'query_without_page': query_without_page.urlencode(),
        'max_price': max_price_value, 'sort': sort,
    })


def ski_stories(request):
    now = timezone.now()
    active_stories = (
        SkiStory.objects
        .filter(expires_at__gt=now)
        .select_related('user', 'ski_station', 'user__profile')
        .prefetch_related('comments__user')
        .annotate(
            like_count=Count('likes', distinct=True),
            comment_count=Count('comments', distinct=True),
        )
        .order_by('-created_at')
    )
    current_lang = (translation.get_language() or 'fr')[:2]
    news_items = list(
        SkiNewsItem.objects.select_related('ski_station')
        .filter(category='ski')
        .filter(Q(language=current_lang) | Q(language='fr'))
        .order_by('-is_highlighted', '-published_at')[:12]
    )
    highlighted_news = [item for item in news_items if item.is_highlighted][:4]
    for news in news_items:
        news.safe_link = _safe_news_link(news)
    for news in highlighted_news:
        news.safe_link = _safe_news_link(news)

    paginator = Paginator(active_stories, 24)
    stories_page_obj = paginator.get_page(1)
    liked_story_ids = set()
    if request.user.is_authenticated:
        visible_story_ids = [story.id for story in stories_page_obj.object_list]
        if visible_story_ids:
            liked_story_ids = set(
                SkiStoryLike.objects.filter(user=request.user, story_id__in=visible_story_ids).values_list('story_id', flat=True)
            )

    if request.method == 'POST':
        if not request.user.is_authenticated:
            return redirect('login')

        _ensure_ski_profile_picture(request.user)
        caption = request.POST.get('caption', '').strip()
        station_post = request.POST.get('ski_station', '').strip() or None
        image_file = request.FILES.get('image_file')

        station_obj = None
        if station_post and station_post.isdigit():
            station_obj = SkiStation.objects.filter(id=int(station_post)).first()

        image_bytes = None

        if not image_file:
            image_bytes = _build_ski_story_placeholder(caption=caption, station_name=getattr(station_obj, 'name', ''))
            messages.info(request, 'Aucune photo fournie: image ski par defaut generee.')
        elif not (getattr(image_file, 'content_type', '') or '').lower().startswith('image/'):
            messages.error(request, 'Le fichier doit etre une image.')
        elif getattr(image_file, 'size', 0) > 5 * 1024 * 1024:
            messages.error(request, 'Image trop volumineuse (max 5 Mo).')
        else:
            image_bytes = image_file.read()

        if image_bytes:
            SkiStory.objects.create(
                user=request.user,
                ski_station=station_obj,
                caption=caption[:180],
                image=image_bytes,
                expires_at=now + timedelta(hours=24),
            )
            messages.success(request, 'Story publiee pour 24h.')
            return redirect('ski_stories')

    return render(
        request,
        'ski_stories.html',
        {
            'stories': stories_page_obj.object_list,
            'stories_has_next': stories_page_obj.has_next(),
            'stories_next_page': stories_page_obj.next_page_number() if stories_page_obj.has_next() else None,
            'liked_story_ids': liked_story_ids,
            'stations': SkiStation.objects.order_by('name'),
            'news_items': news_items,
            'highlighted_news': highlighted_news,
        },
    )


def _story_user_label(user_obj):
    first = (user_obj.first_name or '').strip()
    last = (user_obj.last_name or '').strip()
    if first or last:
        return f"{first} {last}".strip()
    return user_obj.username


def _serialize_story_for_web(story, request_user=None):
    profile_picture = getattr(getattr(story.user, 'profile', None), 'profile_picture', None)
    image_base64 = base64.b64encode(story.image).decode('utf-8') if story.image else ''
    avatar_base64 = base64.b64encode(profile_picture).decode('utf-8') if profile_picture else ''

    comments = []
    recent_comments = story.comments.select_related('user').order_by('-created_at')[:3]
    for row in recent_comments:
        comments.append(
            {
                'user_label': _story_user_label(row.user),
                'body': row.body,
                'created_at': timezone.localtime(row.created_at).strftime('%d/%m %H:%M'),
            }
        )

    is_friend = False
    is_liked = False
    if request_user and request_user.is_authenticated and request_user.id != story.user_id:
        is_friend = UserFriend.objects.filter(user=request_user, friend_id=story.user_id).exists()
    if request_user and request_user.is_authenticated:
        is_liked = SkiStoryLike.objects.filter(user=request_user, story_id=story.id).exists()

    return {
        'id': story.id,
        'user_id': story.user_id,
        'user_label': _story_user_label(story.user),
        'username': story.user.username,
        'profile_url': reverse('user_public_profile', args=[story.user_id]),
        'image_base64': image_base64,
        'avatar_base64': avatar_base64,
        'created_at': timezone.localtime(story.created_at).strftime('%d/%m %H:%M'),
        'station_name': story.ski_station.name if story.ski_station else '',
        'caption': story.caption or '',
        'like_count': int(getattr(story, 'like_count', 0) or 0),
        'comment_count': int(getattr(story, 'comment_count', 0) or 0),
        'liked_by_me': is_liked,
        'recent_comments': comments,
        'is_mine': bool(request_user and request_user.is_authenticated and request_user.id == story.user_id),
        'is_friend': is_friend,
    }


@require_GET
def ski_stories_feed(request):
    now = timezone.now()
    page_raw = (request.GET.get('page') or '1').strip()
    page_number = int(page_raw) if page_raw.isdigit() and int(page_raw) > 0 else 1

    queryset = (
        SkiStory.objects
        .filter(expires_at__gt=now)
        .select_related('user', 'ski_station', 'user__profile')
        .prefetch_related('comments__user')
        .annotate(
            like_count=Count('likes', distinct=True),
            comment_count=Count('comments', distinct=True),
        )
        .order_by('-created_at')
    )

    paginator = Paginator(queryset, 24)
    page_obj = paginator.get_page(page_number)
    payload = [_serialize_story_for_web(story, request_user=request.user) for story in page_obj.object_list]

    return JsonResponse(
        {
            'results': payload,
            'has_next': page_obj.has_next(),
            'next_page': page_obj.next_page_number() if page_obj.has_next() else None,
        }
    )


@login_required
def story_add_comment(request, story_id):
    if request.method != 'POST':
        messages.error(request, 'Methode non autorisee.')
        return redirect('ski_stories')

    story = get_object_or_404(SkiStory, id=story_id, expires_at__gt=timezone.now())
    body = (request.POST.get('body') or '').strip()
    if not body:
        messages.error(request, 'Commentaire vide.')
        return redirect('ski_stories')

    SkiStoryComment.objects.create(story=story, user=request.user, body=body[:300])
    messages.success(request, 'Commentaire ajoute.')
    return redirect('ski_stories')


@login_required
def story_toggle_like(request, story_id):
    if request.method != 'POST':
        return JsonResponse({'ok': False, 'error': 'method_not_allowed'}, status=405)

    story = get_object_or_404(SkiStory, id=story_id, expires_at__gt=timezone.now())
    existing = SkiStoryLike.objects.filter(story=story, user=request.user)
    if existing.exists():
        existing.delete()
        liked = False
    else:
        SkiStoryLike.objects.create(story=story, user=request.user)
        liked = True

    like_count = SkiStoryLike.objects.filter(story=story).count()
    return JsonResponse({'ok': True, 'liked': liked, 'like_count': like_count})


def _ensure_bidirectional_friendship(user_a, user_b):
    UserFriend.objects.get_or_create(user=user_a, friend=user_b)
    UserFriend.objects.get_or_create(user=user_b, friend=user_a)


def _friendship_state(current_user, target_user):
    state = {
        'is_friend': False,
        'incoming_pending': False,
        'outgoing_pending': False,
    }
    if not current_user or not current_user.is_authenticated or current_user.id == target_user.id:
        return state

    state['is_friend'] = UserFriend.objects.filter(user=current_user, friend=target_user).exists()
    if state['is_friend']:
        return state

    state['incoming_pending'] = FriendInvitation.objects.filter(
        from_user=target_user,
        to_user=current_user,
        status=FriendInvitation.STATUS_PENDING,
    ).exists()
    state['outgoing_pending'] = FriendInvitation.objects.filter(
        from_user=current_user,
        to_user=target_user,
        status=FriendInvitation.STATUS_PENDING,
    ).exists()
    return state


def _send_or_accept_friend_invitation(current_user, target_user):
    if UserFriend.objects.filter(user=current_user, friend=target_user).exists():
        return 'already_friends'

    incoming = FriendInvitation.objects.filter(
        from_user=target_user,
        to_user=current_user,
        status=FriendInvitation.STATUS_PENDING,
    ).first()
    if incoming:
        incoming.status = FriendInvitation.STATUS_ACCEPTED
        incoming.responded_at = timezone.now()
        incoming.save(update_fields=['status', 'responded_at', 'updated_at'])
        _ensure_bidirectional_friendship(current_user, target_user)
        return 'accepted'

    outgoing = FriendInvitation.objects.filter(from_user=current_user, to_user=target_user).order_by('-created_at').first()
    if outgoing and outgoing.status == FriendInvitation.STATUS_PENDING:
        return 'pending'

    if outgoing and outgoing.status in [FriendInvitation.STATUS_DECLINED, FriendInvitation.STATUS_CANCELLED]:
        outgoing.status = FriendInvitation.STATUS_PENDING
        outgoing.responded_at = None
        outgoing.save(update_fields=['status', 'responded_at', 'updated_at'])
    else:
        FriendInvitation.objects.create(from_user=current_user, to_user=target_user, status=FriendInvitation.STATUS_PENDING)

    return 'sent'


@login_required
def story_add_friend(request, user_id):
    if request.method != 'POST':
        messages.error(request, 'Methode non autorisee.')
        return redirect('ski_stories')

    friend = User.objects.filter(id=user_id).exclude(id=request.user.id).first()
    if not friend:
        messages.error(request, 'Utilisateur invalide.')
        return redirect('ski_stories')

    status_value = _send_or_accept_friend_invitation(request.user, friend)
    if status_value == 'accepted':
        messages.success(request, 'Invitation acceptee. Vous etes maintenant amis.')
    elif status_value == 'sent':
        messages.success(request, 'Invitation envoyee.')
    elif status_value == 'pending':
        messages.info(request, 'Invitation deja en attente.')
    else:
        messages.info(request, 'Vous etes deja amis.')
    return redirect('ski_stories')


@login_required
def story_remove_friend(request, user_id):
    if request.method != 'POST':
        messages.error(request, 'Methode non autorisee.')
        return redirect('ski_stories')

    friend = User.objects.filter(id=user_id).exclude(id=request.user.id).first()
    if not friend:
        messages.error(request, 'Utilisateur invalide.')
        return redirect('ski_stories')

    UserFriend.objects.filter(user=request.user, friend=friend).delete()
    UserFriend.objects.filter(user=friend, friend=request.user).delete()
    messages.success(request, 'Ami retire.')
    return redirect('user_public_profile', user_id=user_id)


@login_required
def story_decline_friend_invitation(request, user_id):
    if request.method != 'POST':
        messages.error(request, 'Methode non autorisee.')
        return redirect('user_public_profile', user_id=user_id)

    friend = User.objects.filter(id=user_id).exclude(id=request.user.id).first()
    if not friend:
        messages.error(request, 'Utilisateur invalide.')
        return redirect('ski_stories')

    invitation = FriendInvitation.objects.filter(
        from_user=friend,
        to_user=request.user,
        status=FriendInvitation.STATUS_PENDING,
    ).first()
    if invitation:
        invitation.status = FriendInvitation.STATUS_DECLINED
        invitation.responded_at = timezone.now()
        invitation.save(update_fields=['status', 'responded_at', 'updated_at'])
        messages.success(request, 'Invitation refusee.')
    else:
        messages.info(request, 'Aucune invitation en attente.')
    return redirect('user_public_profile', user_id=user_id)


@login_required
def story_cancel_friend_invitation(request, user_id):
    if request.method != 'POST':
        messages.error(request, 'Methode non autorisee.')
        return redirect('user_public_profile', user_id=user_id)

    friend = User.objects.filter(id=user_id).exclude(id=request.user.id).first()
    if not friend:
        messages.error(request, 'Utilisateur invalide.')
        return redirect('ski_stories')

    invitation = FriendInvitation.objects.filter(
        from_user=request.user,
        to_user=friend,
        status=FriendInvitation.STATUS_PENDING,
    ).first()
    if invitation:
        invitation.status = FriendInvitation.STATUS_CANCELLED
        invitation.responded_at = timezone.now()
        invitation.save(update_fields=['status', 'responded_at', 'updated_at'])
        messages.success(request, 'Invitation annulee.')
    else:
        messages.info(request, 'Aucune invitation en attente.')
    return redirect('user_public_profile', user_id=user_id)


def user_public_profile(request, user_id):
    target_user = get_object_or_404(User, id=user_id)
    profile = UserProfile.objects.filter(user=target_user).first()

    recent_stories = list(
        SkiStory.objects.filter(user=target_user, expires_at__gt=timezone.now())
        .select_related('ski_station')
        .annotate(like_count=Count('likes'), comments_count=Count('comments'))
        .order_by('-created_at')[:20]
    )
    recent_comments = list(
        SkiStoryComment.objects.filter(user=target_user)
        .select_related('story', 'story__ski_station')
        .order_by('-created_at')[:20]
    )

    story_count = SkiStory.objects.filter(user=target_user, expires_at__gt=timezone.now()).count()
    comment_count = SkiStoryComment.objects.filter(user=target_user).count()
    friend_count = UserFriend.objects.filter(user=target_user).count()
    public_messages_count = Message.objects.filter(sender=target_user, is_private=False).count()
    is_authenticated = bool(request.user and request.user.is_authenticated)
    relation_state = _friendship_state(request.user, target_user)

    avatar_base64 = base64.b64encode(profile.profile_picture).decode('utf-8') if profile and profile.profile_picture else None
    display_name = _story_user_label(target_user)

    total_likes_received = (
        SkiStoryLike.objects.filter(story__user=target_user)
        .exclude(user=target_user)
        .count()
    )

    has_recent_activity = bool(recent_stories or recent_comments)

    return render(
        request,
        'user_public_profile.html',
        {
            'target_user': target_user,
            'display_name': display_name,
            'avatar_base64': avatar_base64,
            'organization_name': (profile.organization_name if profile else '') or '',
            'story_count': story_count,
            'comment_count': comment_count,
            'friend_count': friend_count,
            'public_messages_count': public_messages_count,
            'total_likes_received': total_likes_received,
            'recent_stories': recent_stories,
            'recent_comments': recent_comments,
            'has_recent_activity': has_recent_activity,
            'is_friend': relation_state['is_friend'],
            'incoming_pending': relation_state['incoming_pending'],
            'outgoing_pending': relation_state['outgoing_pending'],
            'is_authenticated': is_authenticated,
        },
    )


@login_required
def delete_story(request, story_id):
    if request.method != 'POST':
        messages.error(request, 'Methode non autorisee pour la suppression.')
        return redirect('ski_stories')

    story = get_object_or_404(SkiStory, id=story_id, user=request.user)
    story.delete()
    messages.success(request, 'Story supprimee.')
    return redirect('ski_stories')


@login_required
def ajouter_materiel(request):
    if request.method == 'POST':
        form = SkiMaterialListingForm(request.POST, request.FILES)
        if form.is_valid():
            listing = form.save(commit=False)
            listing.user = request.user  # Set the current user as the listing creator
            listing.save()

            uploaded_images = request.FILES.getlist('images')
            if not listing.image and uploaded_images:
                first_image = uploaded_images[0].read()
                if first_image:
                    listing.image = first_image
                    listing.save(update_fields=['image'])
                uploaded_images[0].seek(0)
            form.save_extra_images(listing, uploaded_images)

            return redirect('ski_material_listings')
    else:
        form = SkiMaterialListingForm()
    return render(request, 'ajouter_materiel.html', {'form': form})


@login_required
def messages_view(request):
    def _display_name(user_obj):
        first = (user_obj.first_name or '').strip()
        last = (user_obj.last_name or '').strip()
        if first or last:
            return f"{first} {last}".strip()
        return user_obj.username

    def _avatar_payload(user_obj):
        avatar_base64 = None
        avatar_url = None

        profile = getattr(user_obj, 'profile', None)
        if profile and getattr(profile, 'profile_picture', None):
            avatar_base64 = base64.b64encode(profile.profile_picture).decode('utf-8')

        social = SocialAccount.objects.filter(user=user_obj, provider='google').first()
        if social:
            avatar_url = (social.extra_data or {}).get('picture')

        return {
            'display_name': _display_name(user_obj),
            'avatar_base64': avatar_base64,
            'avatar_url': avatar_url,
        }

    selected_user_id = request.GET.get('user', '').strip()
    listing_id = request.GET.get('listing', '').strip()
    prefill_subject = request.GET.get('subject', '').strip()
    prefill_body = request.GET.get('body', '').strip()

    selected_recipient = None
    if selected_user_id:
        selected_recipient = User.objects.filter(id=selected_user_id).exclude(id=request.user.id).first()

    listing = None
    if listing_id:
        listing = SkiMaterialListing.objects.filter(id=listing_id).select_related('user').first()

    if request.method == 'POST':
        recipient_id = request.POST.get('recipient_id', '').strip()
        subject = request.POST.get('subject', '').strip()
        body = request.POST.get('body', '').strip()

        recipient = User.objects.filter(id=recipient_id).exclude(id=request.user.id).first()
        if not recipient:
            messages.error(request, 'Destinataire invalide.')
        elif not body:
            messages.error(request, 'Veuillez saisir un message.')
        else:
            effective_subject = subject or prefill_subject or 'Message chat'
            Message.objects.create(
                sender=request.user,
                recipient=recipient,
                subject=effective_subject[:255],
                body=body,
            )
            messages.success(request, 'Message envoye.')
            return redirect(f"{reverse('messages')}?user={recipient.id}")

        selected_recipient = recipient or selected_recipient
        prefill_subject = subject or prefill_subject
        prefill_body = body

    if listing and not prefill_subject:
        prefill_subject = f"Question annonce: {listing.title}"
    if listing and not prefill_body:
        prefill_body = 'Bonjour, votre article est-il toujours disponible ?'

    message_pairs = (
        Message.objects.filter(Q(sender=request.user) | Q(recipient=request.user))
        .select_related('sender', 'recipient')
        .order_by('created_at')
    )

    flattened_ids = set()
    for row in message_pairs:
        if row.sender_id != request.user.id:
            flattened_ids.add(row.sender_id)
        if row.recipient_id != request.user.id:
            flattened_ids.add(row.recipient_id)

    friend_ids = set(UserFriend.objects.filter(user=request.user).values_list('friend_id', flat=True))
    outgoing_invite_ids = set(
        FriendInvitation.objects.filter(
            from_user=request.user,
            status=FriendInvitation.STATUS_PENDING,
        ).values_list('to_user_id', flat=True)
    )
    incoming_invite_ids = set(
        FriendInvitation.objects.filter(
            to_user=request.user,
            status=FriendInvitation.STATUS_PENDING,
        ).values_list('from_user_id', flat=True)
    )
    flattened_ids |= friend_ids

    if selected_recipient:
        flattened_ids.add(selected_recipient.id)

    contacts_qs = User.objects.filter(id__in=flattened_ids)
    contacts_map = {user.id: user for user in contacts_qs}
    contacts = []

    for user_id, contact in contacts_map.items():
        last_message = Message.objects.filter(
            (Q(sender=request.user, recipient_id=user_id) | Q(sender_id=user_id, recipient=request.user))
        ).order_by('-created_at').first()

        unread_for_contact = Message.objects.filter(
            sender_id=user_id,
            recipient=request.user,
            is_read=False,
        ).count()

        contacts.append({
            'user': contact,
            'last_message': last_message,
            'unread_count': unread_for_contact,
            'is_friend': user_id in friend_ids,
            'incoming_pending': user_id in incoming_invite_ids,
            'outgoing_pending': user_id in outgoing_invite_ids,
            **_avatar_payload(contact),
        })

    contacts.sort(
        key=lambda row: row['last_message'].created_at if row['last_message'] else timezone.make_aware(timezone.datetime.min),
        reverse=True,
    )

    if not selected_recipient and contacts:
        selected_recipient = contacts[0]['user']

    selected_is_friend = bool(selected_recipient and selected_recipient.id in friend_ids)
    selected_incoming_pending = bool(selected_recipient and selected_recipient.id in incoming_invite_ids)
    selected_outgoing_pending = bool(selected_recipient and selected_recipient.id in outgoing_invite_ids)

    conversation_messages = []
    if selected_recipient:
        conversation_qs = Message.objects.filter(
            Q(sender=request.user, recipient=selected_recipient)
            | Q(sender=selected_recipient, recipient=request.user)
        ).order_by('created_at')
        conversation_messages = list(conversation_qs)
        Message.objects.filter(sender=selected_recipient, recipient=request.user, is_read=False).update(is_read=True)

    unread_count = Message.objects.filter(recipient=request.user, is_read=False).count()

    contact_user_ids = {item['user'].id for item in contacts}
    suggestion_ids = []

    instructor_ids = list(
        InstructorProfile.objects.filter(is_active=True)
        .exclude(user=request.user)
        .values_list('user_id', flat=True)[:30]
    )
    seller_ids = list(
        SkiMaterialListing.objects.exclude(user=request.user)
        .order_by('-posted_at')
        .values_list('user_id', flat=True)[:40]
    )
    partner_ids = list(
        SkiPartnerPost.objects.filter(is_active=True)
        .exclude(user=request.user)
        .order_by('-created_at')
        .values_list('user_id', flat=True)[:40]
    )

    for user_id in instructor_ids + seller_ids + partner_ids:
        if user_id in contact_user_ids:
            continue
        if user_id in suggestion_ids:
            continue
        suggestion_ids.append(user_id)
        if len(suggestion_ids) >= 8:
            break

    suggestions_map = {
        user.id: user
        for user in User.objects.filter(id__in=suggestion_ids)
    }
    suggestions = []
    for user_id in suggestion_ids:
        user = suggestions_map.get(user_id)
        if user:
            suggestions.append({
                'user': user,
                'is_friend': user_id in friend_ids,
                'incoming_pending': user_id in incoming_invite_ids,
                'outgoing_pending': user_id in outgoing_invite_ids,
                **_avatar_payload(user),
            })

    selected_recipient_context = _avatar_payload(selected_recipient) if selected_recipient else None

    return render(request, 'messages/messages.html', {
        'unread_count': unread_count,
        'contacts': contacts,
        'selected_recipient': selected_recipient,
        'selected_recipient_context': selected_recipient_context,
        'prefill_subject': prefill_subject,
        'prefill_body': prefill_body,
        'context_listing': listing,
        'conversation_messages': conversation_messages,
        'selected_is_friend': selected_is_friend,
        'selected_incoming_pending': selected_incoming_pending,
        'selected_outgoing_pending': selected_outgoing_pending,
        'suggestions': suggestions,
    })


@login_required
def messages_user_search(request):
    query = request.GET.get('q', '').strip()
    if len(query) < 2:
        return JsonResponse({'results': []})

    friend_ids = set(UserFriend.objects.filter(user=request.user).values_list('friend_id', flat=True))
    outgoing_invite_ids = set(
        FriendInvitation.objects.filter(
            from_user=request.user,
            status=FriendInvitation.STATUS_PENDING,
        ).values_list('to_user_id', flat=True)
    )
    incoming_invite_ids = set(
        FriendInvitation.objects.filter(
            to_user=request.user,
            status=FriendInvitation.STATUS_PENDING,
        ).values_list('from_user_id', flat=True)
    )
    users = (
        User.objects.exclude(id=request.user.id)
        .filter(
            Q(username__icontains=query)
            | Q(first_name__icontains=query)
            | Q(last_name__icontains=query)
        )
        .order_by('username')[:12]
    )

    results = []
    for user in users:
        display_name = f"{(user.first_name or '').strip()} {(user.last_name or '').strip()}".strip() or user.username
        avatar_base64 = None
        avatar_url = None

        profile = getattr(user, 'profile', None)
        if profile and getattr(profile, 'profile_picture', None):
            avatar_base64 = base64.b64encode(profile.profile_picture).decode('utf-8')

        social = SocialAccount.objects.filter(user=user, provider='google').first()
        if social:
            avatar_url = (social.extra_data or {}).get('picture')

        results.append(
            {
                'id': user.id,
                'username': user.username,
                'display_name': display_name,
                'is_friend': user.id in friend_ids,
                'incoming_pending': user.id in incoming_invite_ids,
                'outgoing_pending': user.id in outgoing_invite_ids,
                'avatar_base64': avatar_base64,
                'avatar_url': avatar_url,
            }
        )
    return JsonResponse({'results': results})


@login_required
def messages_add_friend(request):
    if request.method != 'POST':
        return JsonResponse({'ok': False, 'error': 'method_not_allowed'}, status=405)

    friend_id = (request.POST.get('friend_id') or '').strip()
    friend = User.objects.filter(id=friend_id).exclude(id=request.user.id).first()
    if not friend:
        return JsonResponse({'ok': False, 'error': 'invalid_friend'}, status=400)

    status_value = _send_or_accept_friend_invitation(request.user, friend)
    return JsonResponse({'ok': True, 'status': status_value})


@login_required
def messages_remove_friend(request):
    if request.method != 'POST':
        return JsonResponse({'ok': False, 'error': 'method_not_allowed'}, status=405)

    friend_id = (request.POST.get('friend_id') or '').strip()
    friend = User.objects.filter(id=friend_id).exclude(id=request.user.id).first()
    if not friend:
        return JsonResponse({'ok': False, 'error': 'invalid_friend'}, status=400)

    UserFriend.objects.filter(user=request.user, friend=friend).delete()
    UserFriend.objects.filter(user=friend, friend=request.user).delete()
    return JsonResponse({'ok': True})


@login_required
def messages_decline_friend(request):
    if request.method != 'POST':
        return JsonResponse({'ok': False, 'error': 'method_not_allowed'}, status=405)

    friend_id = (request.POST.get('friend_id') or '').strip()
    friend = User.objects.filter(id=friend_id).exclude(id=request.user.id).first()
    if not friend:
        return JsonResponse({'ok': False, 'error': 'invalid_friend'}, status=400)

    invitation = FriendInvitation.objects.filter(
        from_user=friend,
        to_user=request.user,
        status=FriendInvitation.STATUS_PENDING,
    ).first()
    if not invitation:
        return JsonResponse({'ok': False, 'error': 'no_pending_invitation'}, status=400)

    invitation.status = FriendInvitation.STATUS_DECLINED
    invitation.responded_at = timezone.now()
    invitation.save(update_fields=['status', 'responded_at', 'updated_at'])
    return JsonResponse({'ok': True})


@login_required
def messages_cancel_friend_invitation(request):
    if request.method != 'POST':
        return JsonResponse({'ok': False, 'error': 'method_not_allowed'}, status=405)

    friend_id = (request.POST.get('friend_id') or '').strip()
    friend = User.objects.filter(id=friend_id).exclude(id=request.user.id).first()
    if not friend:
        return JsonResponse({'ok': False, 'error': 'invalid_friend'}, status=400)

    invitation = FriendInvitation.objects.filter(
        from_user=request.user,
        to_user=friend,
        status=FriendInvitation.STATUS_PENDING,
    ).first()
    if not invitation:
        return JsonResponse({'ok': False, 'error': 'no_pending_invitation'}, status=400)

    invitation.status = FriendInvitation.STATUS_CANCELLED
    invitation.responded_at = timezone.now()
    invitation.save(update_fields=['status', 'responded_at', 'updated_at'])
    return JsonResponse({'ok': True})

def getMessagesAndCount(request):
    inbox_messages = Message.objects.filter(recipient=request.user).order_by('-created_at')

    unread_count = inbox_messages.filter(is_read=False).count()
    inbox_messages.filter(is_read=False).update(is_read=True)
    return inbox_messages, unread_count

@login_required
def profile_view(request):
    user = request.user  # Get the current user

    profile_picture_data = None
    google_profile_picture_url = None
    google_full_name = None
    try:
        user_profile = UserProfile.objects.get(user=user)  # Get the user profile
        if user_profile.profile_picture:
            # Convert binary data to base64 string for rendering in the template
            profile_picture_data = base64.b64encode(user_profile.profile_picture).decode('utf-8')
    except UserProfile.DoesNotExist:
        pass  # Handle case where UserProfile does not exist for the user

    # If the user signed in with Google, expose Google profile info as fallback.
    social = SocialAccount.objects.filter(user=user, provider='google').first()
    if social:
        extra = social.extra_data or {}
        google_profile_picture_url = extra.get('picture')
        given_name = (extra.get('given_name') or '').strip()
        family_name = (extra.get('family_name') or '').strip()
        full_name = (extra.get('name') or '').strip()
        google_full_name = full_name or f"{given_name} {family_name}".strip() or None

    if request.method == 'POST':
        form = ProfileForm(request.POST, request.FILES, instance=user)  # Add request.FILES
        if form.is_valid():
            form.save()  # Save the form data and profile picture
            return redirect('profile')  # Redirect to the profile page after saving
    else:
        form = ProfileForm(instance=user)  # Pass the instance here as well

    return render(request, 'profile.html', {
        'form': form,
        'profile_picture': profile_picture_data,  # Pass local profile picture in base64
        'google_profile_picture_url': google_profile_picture_url,
        'google_full_name': google_full_name,
        'google_connected': social is not None,
    })

@login_required
@require_POST
def delete_account(request):
    user = request.user
    user.delete()
    messages.success(request, 'Your account has been deleted successfully.')
    return redirect('my_template_view')  # Redirect to home or another page


@login_required
def edit_listing(request, id):
    listing = get_object_or_404(SkiMaterialListing, id=id, user=request.user)
    if request.method == 'POST':
        form = SkiMaterialListingForm(request.POST, request.FILES, instance=listing)
        if form.is_valid():
            listing = form.save()
            uploaded_images = request.FILES.getlist('images')
            form.save_extra_images(listing, uploaded_images)
            messages.success(request, 'Annonce mise a jour.')
            return redirect('listing_detail', id=listing.id)
    else:
        form = SkiMaterialListingForm(instance=listing)
    return render(request, 'ajouter_materiel.html', {'form': form})


@login_required
def delete_listing(request, id):
    if request.method != 'POST':
        messages.error(request, 'Methode non autorisee pour la suppression.')
        return redirect('listing_detail', id=id)

    listing = get_object_or_404(SkiMaterialListing, id=id, user=request.user)
    listing.delete()
    messages.success(request, 'Annonce supprimee.')
    return redirect('ski_material_listings')


@login_required
def delete_snow_update(request, station_id, update_id):
    update = get_object_or_404(
        SnowConditionUpdate,
        id=update_id,
        ski_station_id=station_id,
        user=request.user,
    )
    update.delete()
    messages.success(request, _('Publication supprimee.'))
    return redirect('ski_station_detail', station_id=station_id)


def service_detail(request, service_id):
    service = get_object_or_404(ServiceStore, id=service_id)
    return render(request, 'service_detail.html', {'service': service})


def instructors_list(request):
    if request.method == 'POST' and request.user.is_authenticated:
        form_type = request.POST.get('form_type', '').strip()
        if form_type == 'instructor_review':
            instructor_id = request.POST.get('instructor_id', '').strip()
            try:
                rating = int(request.POST.get('rating', '').strip())
            except (TypeError, ValueError):
                rating = 0
            comment = request.POST.get('comment', '').strip()

            instructor = InstructorProfile.objects.filter(id=instructor_id, is_active=True).first()
            if not instructor:
                messages.error(request, 'Moniteur introuvable.')
                return redirect('instructors')

            if instructor.user_id == request.user.id:
                messages.error(request, 'Vous ne pouvez pas evaluer votre propre profil.')
                return redirect('instructors')

            if rating < 1 or rating > 5:
                messages.error(request, 'Veuillez choisir une note entre 1 et 5.')
                return redirect('instructors')

            from api.models import InstructorReview

            InstructorReview.objects.update_or_create(
                instructor=instructor,
                user=request.user,
                defaults={'rating': rating, 'comment': comment},
            )
            messages.success(request, 'Votre avis a ete enregistre.')
            return redirect('instructors')

    search_query = request.GET.get('q', '').strip()
    selected_station = request.GET.get('station', '').strip()
    price_min = request.GET.get('price_min', '').strip()
    price_max = request.GET.get('price_max', '').strip()
    sort_by = request.GET.get('sort', 'relevance').strip() or 'relevance'
    my_offers = request.GET.get('my_offers', '0') == '1'

    instructors_qs = (
        InstructorProfile.objects.select_related('user')
        .filter(is_active=True)
        .annotate(
            active_services_count=Count('services', filter=Q(services__is_active=True), distinct=True),
            min_amount=Min('services__amount', filter=Q(services__is_active=True)),
            avg_rating=Avg('reviews__rating'),
            review_count=Count('reviews', distinct=True),
        )
    )

    if search_query:
        instructors_qs = instructors_qs.filter(
            Q(user__username__icontains=search_query)
            | Q(user__first_name__icontains=search_query)
            | Q(user__last_name__icontains=search_query)
            | Q(bio__icontains=search_query)
            | Q(certifications__icontains=search_query)
            | Q(services__title__icontains=search_query)
            | Q(services__description__icontains=search_query)
            | Q(services__ski_station__name__icontains=search_query)
        )

    if selected_station:
        instructors_qs = instructors_qs.filter(services__ski_station_id=selected_station, services__is_active=True)

    if price_min:
        try:
            instructors_qs = instructors_qs.filter(min_amount__gte=float(price_min))
        except ValueError:
            price_min = ''

    if price_max:
        try:
            instructors_qs = instructors_qs.filter(min_amount__lte=float(price_max))
        except ValueError:
            price_max = ''

    if my_offers:
        if request.user.is_authenticated:
            instructors_qs = instructors_qs.filter(user=request.user)
        else:
            instructors_qs = instructors_qs.none()

    sort_map = {
        'relevance': ['-active_services_count', '-review_count', '-years_experience', '-created_at'],
        'price_asc': ['min_amount', '-review_count', '-created_at'],
        'price_desc': ['-min_amount', '-review_count', '-created_at'],
        'experience_desc': ['-years_experience', '-review_count', '-created_at'],
        'newest': ['-created_at'],
    }
    if sort_by not in sort_map:
        sort_by = 'relevance'

    instructors_qs = instructors_qs.distinct().order_by(*sort_map[sort_by])

    current_reviews = {}
    if request.user.is_authenticated and instructors_qs:
        from api.models import InstructorReview

        current_reviews = {
            row.instructor_id: row
            for row in InstructorReview.objects.filter(
                user=request.user,
                instructor_id__in=[item.id for item in instructors_qs],
            )
        }

    instructors = list(instructors_qs)
    for instructor in instructors:
        avg_val = instructor.avg_rating or 0
        instructor.avg_rating_rounded = int(round(avg_val)) if avg_val else 0
        instructor.current_user_review = current_reviews.get(instructor.id)

    stations = SkiStation.objects.order_by('name')

    # Statistiques top stations par nombre de moniteurs/services
    top_stations_instructors = (
        SkiStation.objects.annotate(count=Count('instructor_services__instructor', distinct=True))
        .filter(count__gt=0)
        .order_by('-count', 'name')[:5]
        .values('name', 'count')
    )
    total_instructors = InstructorProfile.objects.filter(is_active=True).count()

    return render(
        request,
        'instructors.html',
        {
            'instructors': instructors,
            'stations': stations,
            'search_query': search_query,
            'selected_station': selected_station,
            'price_min': price_min,
            'price_max': price_max,
            'sort_by': sort_by,
            'my_offers': my_offers,
            'top_stations_instructors': top_stations_instructors,
            'total_instructors': total_instructors,
        },
    )


@login_required
def become_instructor(request):
    profile, _ = InstructorProfile.objects.get_or_create(user=request.user)

    if request.method == 'POST':
        form = InstructorProfileForm(request.POST, request.FILES, instance=profile)
        if form.is_valid():
            form.save()
            messages.success(request, 'Profil moniteur enregistre.')
            return redirect('instructors')
        messages.error(request, 'Veuillez verifier les champs du formulaire.')
    else:
        form = InstructorProfileForm(instance=profile)

    return render(request, 'instructor_register.html', {'form': form, 'profile': profile})


@login_required
def instructor_services_view(request):
    profile, _ = InstructorProfile.objects.get_or_create(user=request.user)

    if request.method == 'POST':
        form = InstructorServiceForm(request.POST)
        if form.is_valid():
            service = form.save(commit=False)
            service.instructor = profile
            service.save()
            messages.success(request, 'Offre moniteur publiee.')
            return redirect('instructor_services')
        messages.error(request, 'Veuillez corriger le formulaire avant de publier.')
    else:
        form = InstructorServiceForm(initial={'currency': 'EUR', 'duration_minutes': 60, 'max_group_size': 1, 'is_active': True})

    query_text = request.GET.get('q', '').strip()
    filter_station = request.GET.get('station', '').strip()
    filter_status = request.GET.get('status', '').strip()
    filter_min_amount = request.GET.get('min_amount', '').strip()
    filter_max_amount = request.GET.get('max_amount', '').strip()
    sort_by = request.GET.get('sort', 'newest').strip() or 'newest'

    services = InstructorService.objects.filter(instructor=profile).select_related('ski_station')

    if query_text:
        services = services.filter(
            Q(title__icontains=query_text)
            | Q(description__icontains=query_text)
            | Q(ski_station__name__icontains=query_text)
        )

    if filter_station:
        services = services.filter(ski_station_id=filter_station)

    if filter_status == 'active':
        services = services.filter(is_active=True)
    elif filter_status == 'inactive':
        services = services.filter(is_active=False)

    if filter_min_amount:
        try:
            services = services.filter(amount__gte=float(filter_min_amount))
        except ValueError:
            filter_min_amount = ''

    if filter_max_amount:
        try:
            services = services.filter(amount__lte=float(filter_max_amount))
        except ValueError:
            filter_max_amount = ''

    sort_map = {
        'newest': ['-created_at'],
        'oldest': ['created_at'],
        'price_asc': ['amount', '-created_at'],
        'price_desc': ['-amount', '-created_at'],
        'duration_asc': ['duration_minutes', '-created_at'],
    }
    if sort_by not in sort_map:
        sort_by = 'newest'
    services = services.order_by(*sort_map[sort_by])

    stations = SkiStation.objects.order_by('name')
    base_services_qs = InstructorService.objects.filter(instructor=profile)
    stats = {
        'total': base_services_qs.count(),
        'active': base_services_qs.filter(is_active=True).count(),
        'inactive': base_services_qs.filter(is_active=False).count(),
    }

    return render(
        request,
        'instructor_services.html',
        {
            'form': form,
            'services': services,
            'profile': profile,
            'stations': stations,
            'query_text': query_text,
            'filter_station': filter_station,
            'filter_status': filter_status,
            'filter_min_amount': filter_min_amount,
            'filter_max_amount': filter_max_amount,
            'sort_by': sort_by,
            'stats': stats,
        },
    )


@login_required
def cancel_instructor_profile(request):
    if request.method != 'POST':
        return redirect('instructor_services')

    profile = InstructorProfile.objects.filter(user=request.user).first()
    if not profile:
        messages.info(request, 'Aucun profil moniteur actif trouve.')
        return redirect('instructors')

    profile.is_active = False
    profile.save(update_fields=['is_active'])
    InstructorService.objects.filter(instructor=profile).update(is_active=False)
    messages.success(request, 'Votre profil moniteur a ete desactive.')
    return redirect('instructors')


@login_required
def edit_instructor_service(request, service_id):
    service = get_object_or_404(InstructorService, id=service_id, instructor__user=request.user)

    if request.method == 'POST':
        form = InstructorServiceForm(request.POST, instance=service)
        if form.is_valid():
            form.save()
            messages.success(request, 'Offre moniteur mise a jour.')
            return redirect('instructor_services')
        messages.error(request, 'Veuillez corriger les champs en erreur.')
    else:
        form = InstructorServiceForm(instance=service)

    return render(request, 'edit_instructor_service.html', {'form': form, 'service': service})


@login_required
def delete_instructor_service(request, service_id):
    service = get_object_or_404(InstructorService, id=service_id, instructor__user=request.user)
    service.delete()
    messages.success(request, 'Offre moniteur supprimee.')
    return redirect('instructor_services')


@require_http_methods(['GET', 'POST'])
def compare_stations(request):
    from api.models import StationAlert

    profile = None
    if request.user.is_authenticated:
        profile, _ = UserProfile.objects.get_or_create(user=request.user)
    if request.method == 'POST':
        if profile is None:
            return redirect('account_login')
        if request.POST.get('read_alerts') == '1':
            StationAlert.objects.filter(user=request.user, read_at__isnull=True).update(read_at=timezone.now())
            return redirect('compare_stations')
        station = get_object_or_404(SkiStation, pk=request.POST.get('station_id'))
        if request.POST.get('favorite') == '1':
            profile.favorite_stations.add(station)
        else:
            profile.favorite_stations.remove(station)
        return redirect('compare_stations')
    stations = list(SkiStation.objects.select_related('live_status').defer('image').prefetch_related('bus_lines', 'skicircuit_set').order_by('distanceFromGrenoble', 'name')[:50])
    readings = station_snow_depths(stations)
    favorites = set(profile.favorite_stations.values_list('pk', flat=True)) if profile else set()
    for station in stations:
        station.snow_depth_reading = readings[station.pk]
        live = getattr(station, 'live_status', None)
        station.recent_bulletin = live if live and ski_assessment(live) != 'stale' else None
        station.is_favorite = station.pk in favorites
        station.crowd = estimate_ski_crowd(live, now=timezone.now())
        station.has_bus = bool(station.bus_lines.all())
    return render(request, 'compare_stations.html', {
        'stations': stations,
        'alerts': StationAlert.objects.filter(user=request.user, station_id__in=favorites, read_at__isnull=True, created_at__gte=timezone.now() - timedelta(days=7)).select_related('station')[:20] if profile else [],
        'route_base': 'partials/route_embedded_base.html' if request.GET.get('embedded') == '1' else 'base.html',
    })


@require_GET
def route_offline_worker(request):
    script = """
const CACHE = 'grenobleski-offline-v1';
self.addEventListener('install', event => {
    event.waitUntil(caches.open(CACHE).then(cache => cache.addAll([
        '/offline/', '/static/js/route-offline.js',
        '/static/css/mountain.css', '/static/vendor/bootstrap/css/bootstrap.min.css'
    ])));
    self.skipWaiting();
});
self.addEventListener('activate', event => event.waitUntil(self.clients.claim()));
self.addEventListener('fetch', event => {
    const url = new URL(event.request.url);
    if (url.origin !== self.location.origin || event.request.method !== 'GET') return;
    if (url.pathname === '/offline/' || url.pathname.startsWith('/static/')) {
        event.respondWith(fetch(event.request).then(response => {
            if (response.ok) {
                const copy = response.clone();
                caches.open(CACHE).then(cache => cache.put(event.request, copy));
            }
            return response;
        }).catch(() => caches.match(event.request)));
    } else if (event.request.mode === 'navigate') {
        event.respondWith(fetch(event.request).catch(() => caches.match('/offline/')));
    }
});
"""
    return HttpResponse(script, content_type='application/javascript', headers={'Cache-Control': 'no-cache'})


@require_GET
def offline_routes(request):
    return render(request, 'offline.html')


@xframe_options_sameorigin
@require_GET
def assistant_page(request):
    return render(request, 'assistant.html', {
        'assistant_embedded': request.GET.get('embedded') == '1',
        'assistant_app': request.GET.get('app') == '1',
        'assistant_base': 'partials/route_embedded_base.html' if request.GET.get('embedded') == '1' else 'base.html',
    })
