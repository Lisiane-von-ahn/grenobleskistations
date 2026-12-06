from datetime import datetime, timedelta, timezone
from io import BytesIO
from hashlib import sha256
from types import SimpleNamespace
from unittest.mock import patch

from django.core.cache import caches
from django.test import SimpleTestCase, override_settings

from .operator_bulletins import current_bulletin, refresh_bulletin, validate
from .snow_depth import observed_snow_depth
from .station_access import station_access


@override_settings(CACHES={
    'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache'},
    'operator_bulletins': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache', 'LOCATION': 'bulletin-test'},
})
class OperatorBulletinTests(SimpleTestCase):
    def test_dated_bulletin_shared_by_access_and_snow_and_reused(self):
        cache = caches['operator_bulletins']
        cache.clear()
        now = datetime(2026, 12, 6, 12, tzinfo=timezone.utc)
        quote = 'Bulletin du 6 décembre 2026. On mesure 0 cm en bas des pistes. Le domaine skiable est ouvert.'
        result = {'status': 'open', 'snow_cm': 0, 'status_quote': quote, 'snow_quote': quote}
        station = SimpleNamespace(name='Chamrousse')
        with patch('api.operator_bulletins.urlopen', side_effect=lambda *a, **k: BytesIO(quote.encode())), \
                patch('api.operator_bulletins._extract', return_value=result) as gemini:
            refresh_bulletin(station.name, 'https://example.com/bulletin', now)
            cache.delete(f'operator-poll:{sha256(station.name.encode()).hexdigest()}')
            refresh_bulletin(station.name, 'https://example.com/bulletin', now + timedelta(hours=1))
        gemini.assert_called_once()
        self.assertEqual(station_access(station, now=now)['status'], 'open')
        self.assertEqual(observed_snow_depth(station, now)['cm'], 0)
        self.assertEqual(current_bulletin(station.name, now + timedelta(days=1)), {})

    def test_missing_evidence_and_snowfall_are_rejected(self):
        now = datetime(2026, 12, 6).date()
        quote = 'Bulletin du 6 décembre 2026. Chutes de neige : +10 cm en bas des pistes.'
        result = {'status': 'open', 'snow_cm': 10, 'status_quote': quote, 'snow_quote': quote}
        self.assertEqual(validate(result, quote, now), {})
