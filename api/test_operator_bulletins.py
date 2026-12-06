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
    @override_settings(GEMINI_API_KEY='test')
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
            identity = f'{station.name}:https://example.com/bulletin'.encode()
            cache.delete(f'operator-poll:{sha256(identity).hexdigest()}')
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


    @override_settings(GEMINI_API_KEY='')
    def test_syndicated_summary_publishes_operating_status_without_gemini(self):
        caches['operator_bulletins'].clear()
        now = datetime(2026, 12, 6, 12, tzinfo=timezone.utc)
        summary = ('Bulletin du 6 décembre 2026 La hauteur de neige en haut est de 45 cm, '
                   'alors qu’on mesure 15 cm en bas des pistes. 40% à 50% du domaine skiable est ouvert.')
        with patch('api.operator_bulletins.urlopen', return_value=BytesIO(summary.encode())), \
                patch('api.operator_bulletins._extract') as gemini:
            refresh_bulletin('Chamrousse', 'https://example.com/bulletin', now)
        gemini.assert_not_called()
        result = current_bulletin('Chamrousse', now)
        self.assertEqual((result['status'], result['snow_cm']), ('open', 15))


    @override_settings(GEMINI_API_KEY='test')
    def test_missing_fields_prompt_gemini_but_undated_answers_stay_unknown(self):
        caches['operator_bulletins'].clear()
        now = datetime(2026, 12, 6, 12, tzinfo=timezone.utc)
        quote = 'Le domaine skiable est ouvert. On mesure 20 cm en bas des pistes.'
        with patch('api.operator_bulletins.urlopen', side_effect=lambda *a, **k: BytesIO(quote.encode())), \
                patch('api.operator_bulletins._extract', return_value={
                    'status': 'open', 'snow_cm': 20, 'status_quote': quote, 'snow_quote': quote,
                }) as gemini:
            refresh_bulletin('Chamrousse', 'https://example.com/bulletin', now)
        gemini.assert_called_once()
        self.assertEqual(current_bulletin('Chamrousse', now), {})
