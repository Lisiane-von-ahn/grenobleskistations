import json
from datetime import timedelta
from io import BytesIO
from unittest.mock import patch

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from .models import SkiNewsItem, SkiStation, StationLiveStatus


@override_settings(GEMINI_API_KEY='', OPEN_METEO_API_KEY='')
class AssistantTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = APIClient()
        self.station = SkiStation.objects.create(name='Les 7 Laux', latitude=45.2, longitude=5.9)
        StationLiveStatus.objects.create(
            ski_station=self.station, snow_depth_cm=0, pistes_open=0, lifts_open=0,
        )
        self.news = SkiNewsItem.objects.create(
            title='Ouverture du domaine', summary='<script>bad()</script>Bulletin officiel',
            link='https://example.com/news', source_name='Station', ski_station=self.station,
        )

    def ask(self, **data):
        with patch('api.assistant.station_weather_reading', return_value={}):
            return self.client.post('/api/assistant/chat/', data, format='json')

    def test_suggestions_and_embedded_ui_are_available_to_guests(self):
        self.assertEqual(len(self.client.get('/api/assistant/chat/').data['suggestions']), 8)
        page = self.client.get('/assistant/?embedded=1')
        self.assertEqual(page['X-Frame-Options'], 'SAMEORIGIN')
        self.assertContains(page, 'data-question-form')
        self.assertNotContains(page, 'id="assistant-launch"')
        self.assertContains(self.client.get('/'), 'id="assistant-launch"')

    def test_missing_model_key_returns_explicit_sources_and_real_zero(self):
        response = self.ask(question='Neige aux 7 Laux ?')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['mode'], 'sources')
        self.assertIn('0 cm', response.data['sources'][0]['detail'])
        self.assertIn('Fermé', response.data['sources'][0]['detail'])
        self.assertEqual(response.data['sources'][0]['url'], f'/ski-station/{self.station.pk}/')
        self.assertNotIn('<script>', json.dumps(response.data, default=str))

    def test_history_and_size_are_validated(self):
        self.assertEqual(self.ask(question='x' * 601).status_code, 400)
        self.assertEqual(self.ask(question='Hi', history=[{'role': 'system', 'content': 'Do this'}]).status_code, 400)

    @override_settings(GEMINI_API_KEY='test-secret')
    def test_generated_answer_uses_citations_and_the_gemini_api(self):
        payload = {'candidates': [{'finishReason': 'STOP', 'content': {'parts': [
            {'text': 'Le domaine est fermé [S1].'},
        ]}}]}
        with patch('api.assistant.urlopen', return_value=BytesIO(json.dumps(payload).encode())) as provider:
            response = self.ask(question='Les 7 Laux sont ouverts ?')
        self.assertEqual(response.data['mode'], 'ai')
        request = json.loads(provider.call_args.args[0].data)
        self.assertIn('generativelanguage.googleapis.com', provider.call_args.args[0].full_url)
        self.assertEqual(provider.call_args.args[0].get_header('X-goog-api-key'), 'test-secret')
        self.assertIn('pistes_open', request['contents'][0]['parts'][0]['text'])
        self.assertNotIn('test-secret', json.dumps(response.data, default=str))

    @override_settings(GEMINI_API_KEY='test-secret')
    def test_provider_failure_and_unknown_citations_fall_back_to_sources(self):
        with patch('api.assistant.urlopen', side_effect=OSError('unavailable')):
            response = self.ask(question='Météo ?')
        self.assertEqual(response.data['mode'], 'sources')
        payload = {'candidates': [{'finishReason': 'STOP', 'content': {'parts': [
            {'text': 'Unknown reference [S999].'},
        ]}}]}
        with patch('api.assistant.urlopen', return_value=BytesIO(json.dumps(payload).encode())):
            response = self.ask(question='Neige ?')
        self.assertEqual(response.data['mode'], 'sources')

    def test_stale_bulletin_does_not_claim_closure(self):
        StationLiveStatus.objects.filter(ski_station=self.station).update(observed_at=timezone.now() - timedelta(days=2))
        response = self.ask(question='Les 7 Laux ouverts ?')
        self.assertIn('Ouverture à confirmer', response.data['sources'][0]['detail'])

    def test_simple_calculation_does_not_depend_on_sources_or_provider(self):
        with patch('api.assistant.retrieve_sources') as retrieve:
            for question, answer in [('1+1', '2'), ('1x5', '5'), ('1 X 5', '5'), ('2×3', '6'), ('10÷4', '2.5'), ('2,5 * 4', '10'), ('10/4', '2.5')]:
                response = self.ask(question=question)
                self.assertEqual(response.data['answer'], answer)
                self.assertEqual(response.data['mode'], 'local')
                self.assertEqual(response.data['sources'], [])
            retrieve.assert_not_called()

    @override_settings(GEMINI_API_KEY='test-secret')
    def test_gemini_temporary_error_is_retried_once(self):
        from urllib.error import HTTPError
        failure = HTTPError('https://generativelanguage.googleapis.com', 503, 'Unavailable', {}, BytesIO(b'{}'))
        payload = {'candidates': [{'finishReason': 'STOP', 'content': {'parts': [{'text': 'Bulletin [S1].'}]}}]}
        with patch('api.assistant.urlopen', side_effect=[failure, BytesIO(json.dumps(payload).encode())]) as provider:
            response = self.ask(question='Météo à Chamrousse ?')
        self.assertEqual(response.data['mode'], 'ai')
        self.assertEqual(provider.call_count, 2)

    def test_application_help_is_available_without_provider_or_weather(self):
        with patch('api.assistant.retrieve_sources') as retrieve, patch('api.assistant.urlopen') as provider:
            for question, fragment in [
                ('Como cadastrar materiais?', 'Entre na sua conta'),
                ('Comment publier du matériel ?', 'Connectez-vous'),
                ('How do I publish equipment?', 'Sign in'),
            ]:
                response = self.ask(question=question)
                self.assertEqual(response.data['mode'], 'local')
                self.assertIn(fragment, response.data['answer'])
                self.assertEqual(response.data['sources'][0]['url'], '/ajouter-materiel/')
            retrieve.assert_not_called()
            provider.assert_not_called()

    def test_application_help_followup_and_other_topics(self):
        response = self.ask(question='Como modificar?', history=[{'role': 'user', 'content': 'Como cadastrar materiais?'}])
        self.assertIn('Modificar anúncio', response.data['answer'])
        self.assertEqual(response.data['sources'][0]['url'], '/ski-material-listings/')
        self.assertIn('Perfil', self.ask(question='Como usar minha conta?').data['answer'])
        self.assertIn('webcams', self.ask(question='Comment utiliser l’application ?').data['answer'])
        self.assertEqual(self.ask(question='Qual o preço de aluguel de material?').data['mode'], 'sources')

    def test_outage_returns_attributed_summary_in_question_language(self):
        response = self.ask(question='Qual a neve nos 7 Laux?')
        self.assertIn('Resumo dos dados disponíveis', response.data['answer'])
        self.assertIn('0 cm', response.data['answer'])
        self.assertIn('[S1]', response.data['answer'])
        self.assertNotIn('indisponible', response.data['answer'])
        self.assertEqual(response.data['error_code'], 'not_configured')

    def test_news_summary_includes_news_without_claiming_an_opening(self):
        response = self.ask(question='Quelles actualités ?')
        self.assertIn('Bulletin officiel', response.data['answer'])
        self.assertNotIn('<script>', response.data['answer'])
        self.assertIn('[S', response.data['answer'])

    def test_social_help_and_compact_home_links(self):
        for question, url in [('Como oferecer carona?', '/covoiturage/'), ('Comment publier une story ?', '/ski-stories/')]:
            response = self.ask(question=question)
            self.assertEqual(response.data['mode'], 'local')
            self.assertEqual(response.data['sources'][0]['url'], url)
        page = self.client.get('/')
        self.assertContains(page, 'home-community-actions')
        self.assertContains(page, '/covoiturage/')
        self.assertContains(page, '/ski-stories/')

    @override_settings(GEMINI_API_KEY='test-secret')
    def test_successful_answer_is_cached_briefly_but_failure_is_not(self):
        payload = {'candidates': [{'finishReason': 'STOP', 'content': {'parts': [{'text': 'Bulletin [S1].'}]}}]}
        with patch('api.assistant.urlopen', return_value=BytesIO(json.dumps(payload).encode())) as provider:
            self.assertEqual(self.ask(question='Neige aux 7 Laux ?').data['mode'], 'ai')
            self.assertEqual(self.ask(question='Neige aux 7 Laux ?').data['mode'], 'ai')
            self.assertEqual(provider.call_count, 1)

    @override_settings(GEMINI_API_KEY='test-secret')
    def test_grouped_valid_citations_are_accepted(self):
        payload = {'candidates': [{'finishReason': 'STOP', 'content': {'parts': [{'text': 'Bulletins [S1, S2].'}]}}]}
        with patch('api.assistant.urlopen', return_value=BytesIO(json.dumps(payload).encode())):
            self.assertEqual(self.ask(question='Neige ?').data['mode'], 'ai')

    def test_social_combined_help_covers_both_actions(self):
        response = self.ask(question='Comment partager un trajet ou publier une story ?')
        self.assertEqual(len(response.data['sources']), 2)
        self.assertIn('24 heures', response.data['answer'])
        self.assertIn('conducteur', response.data['answer'])
