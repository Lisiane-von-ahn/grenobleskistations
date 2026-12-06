from django.core.management.base import BaseCommand
from django.utils import timezone

from api.models import SkiStation
from api.operator_bulletins import current_bulletin, refresh_bulletin
from api.station_access import STATION_ACCESS


# Public reproductions of operator readings from DigiSnow and ANMSM.
DATED_BULLETINS = {
    'Chamrousse': 'https://www.skipass.com/neige/chamrousse.html',
    'Les 2 Alpes': 'https://www.skipass.com/neige/les-deux-alpes.html',
    "Alpe d'Huez": 'https://www.skipass.com/neige/l-alpe-d-huez.html',
    'Villard-de-Lans / Corrençon': 'https://www.skipass.com/neige/villard-de-lans.html',
    'Autrans-Méaudre en Vercors': 'https://www.skipass.com/neige/autrans.html',
    'La Grave - La Meije': 'https://www.skipass.com/neige/la-grave.html',
    "Le Collet d'Allevard": 'https://www.skipass.com/neige/le-collet-d-allevard.html',
    'Les 7 Laux': 'https://www.skipass.com/neige/les-sept-laux.html',
}


class Command(BaseCommand):
    help = 'Cache verified opening and snow information from official ski bulletins.'

    def handle(self, *args, **options):
        names = SkiStation.objects.filter(name__in=STATION_ACCESS).values_list('name', flat=True)
        for name in names:
            access = STATION_ACCESS[name]
            official = access.get('opening_url') or access.get('purchase_url') or access.get('prices_url')
            urls = dict.fromkeys(filter(None, (DATED_BULLETINS.get(name), official)))
            now = timezone.now()
            for url in urls:
                try:
                    refresh_bulletin(name, url, now)
                except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError) as error:
                    self.stderr.write(f'{name}: bulletin unavailable ({type(error).__name__})')
                result = current_bulletin(name, now)
                if 'status' in result and 'snow_cm' in result:
                    break
