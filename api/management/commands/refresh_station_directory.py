from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError

from api.models import CultureFeedSource, SkiStation
from api.station_directory import refresh_services
from api.station_transit import refresh_transit


class Command(BaseCommand):
    help = 'Refresh named resort services, scheduled bus routes and cultural feeds.'

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true', help='Inspect OSM and GTFS without writing to the database.')

    def handle(self, *args, **options):
        stations = list(SkiStation.objects.only('name', 'latitude', 'longitude'))
        dry_run = options['dry_run']
        failures = []
        try:
            updated, removed = refresh_services(stations, dry_run=dry_run)
            self.stdout.write(f'Services OSM: {updated} matched, {removed} explicitly disused')
        except (OSError, ValueError) as error:
            self.stderr.write(f'Services OSM retained: {error}')
            failures.append('OSM services')

        if refresh_transit(stations, dry_run=dry_run, report=self.stdout.write):
            failures.append('one or more GTFS feeds')

        if not dry_run:
            call_command('fetch_culture_rss', stdout=self.stdout, stderr=self.stderr)
            if CultureFeedSource.objects.filter(is_active=True).exclude(last_error='').exists():
                failures.append('one or more culture feeds')
        if failures:
            raise CommandError('Partial refresh; failed sources retained: ' + ', '.join(failures))
