from django.conf import settings
from django.core.management.base import BaseCommand
from django.utils import timezone

from api.models import SkiStation
from api.operator_bulletins import refresh_bulletin
from api.station_access import STATION_ACCESS


# Public reproductions of operator readings from DigiSnow and ANMSM.
DATED_BULLETINS = {
    'Chamrousse': 'https://www.skipass.com/neige/chamrousse.html',
    'Les 2 Alpes': 'https://www.skipass.com/neige/les-deux-alpes.html',
    "Alpe d'Huez": 'https://www.skipass.com/neige/l-alpe-d-huez.html',
    'Les 7 Laux': 'https://www.skipass.com/neige/les-sept-laux.html',
}


class Command(BaseCommand):
    help = 'Cache verified opening and snow information from official ski bulletins.'

    def handle(self, *args, **options):
        if not settings.GEMINI_API_KEY:
            return
        names = SkiStation.objects.filter(name__in=STATION_ACCESS).values_list('name', flat=True)
        for name in names:
            url = DATED_BULLETINS.get(name) or STATION_ACCESS[name].get('opening_url')
            if url:
                try:
                    refresh_bulletin(name, url, timezone.now())
                except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError) as error:
                    self.stderr.write(f'{name}: bulletin unavailable ({type(error).__name__})')
