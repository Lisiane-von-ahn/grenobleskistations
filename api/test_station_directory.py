import io
import zipfile
from datetime import date

from django.test import TestCase

from .models import ServiceStore, SkiStation
from .station_directory import reconcile_services
from .station_transit import _fields, parse_feed


class StationDirectoryTests(TestCase):
    def setUp(self):
        self.station = SkiStation.objects.create(name='Chamrousse', latitude=45.107944, longitude=5.879200)

    def test_missing_services_are_preserved_and_explicitly_disused_entries_removed(self):
        element = {'type': 'node', 'id': 42, 'lat': 45.11, 'lon': 5.88,
                   'tags': {'name': 'Café Test', 'amenity': 'cafe', 'opening_hours': 'Mo-Su 09:00-17:00'}}
        self.assertEqual(reconcile_services([self.station], [element]), (1, 0))
        element['tags']['opening_hours'] = 'Sa-Su 10:00-17:00'
        reconcile_services([self.station], [element])
        self.assertEqual(ServiceStore.objects.get().opening_hours, 'Sa-Su 10:00-17:00')
        reconcile_services([self.station], [])
        self.assertEqual(ServiceStore.objects.count(), 1)
        element['tags'] = {'name': 'Café Test', 'disused:amenity': 'cafe'}
        self.assertEqual(reconcile_services([self.station], [element]), (0, 1))
        self.assertFalse(ServiceStore.objects.exists())

    def test_gtfs_uses_calendar_exceptions_and_direct_stop_order(self):
        today = date(2026, 12, 13)
        zip_bytes = io.BytesIO()
        with zipfile.ZipFile(zip_bytes, 'w') as archive:
            archive.writestr('routes.txt', 'route_id,route_short_name,route_type\nr,N93,3\n')
            archive.writestr('trips.txt', 'route_id,service_id,trip_id\nr,s,t\n')
            archive.writestr('stops.txt', 'stop_id,stop_name,stop_lat,stop_lon\na,Grenoble gare,45.191,5.714\nb,Roche Béranger,45.11,5.88\n')
            archive.writestr('calendar.txt', 'service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,start_date,end_date\ns,0,0,0,0,0,0,1,20261213,20261227\n')
            archive.writestr('calendar_dates.txt', 'service_id,date,exception_type\ns,20261213,2\ns,20261214,1\n')
            archive.writestr('stop_times.txt', 'trip_id,stop_id,stop_sequence,arrival_time,departure_time\nt,b,2,09:15:00,09:15:00\nt,a,1,08:00:00,08:00:00\n')
        with zipfile.ZipFile(zip_bytes) as archive:
            parsed = parse_feed(archive, [self.station], today, {})
        fields = _fields('tougo', parsed[self.station.pk, 'N93'], today)
        self.assertEqual(fields['travel_time'], '75 min')
        self.assertIn('14/12/2026 : 08:00', fields['notes'])
        self.assertNotIn('13/12/2026', fields['notes'])
        self.assertEqual([stop['name'] for stop in fields['detailed_route']], ['Grenoble gare', 'Roche Béranger'])
