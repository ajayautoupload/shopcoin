from django.core.management.base import BaseCommand, CommandError

from core.runtime_health import check_runtime_services


class Command(BaseCommand):
    help = 'Check database and Redis readiness without displaying connection details.'

    def handle(self, *args, **options):
        results = check_runtime_services()
        self.stdout.write(f"database_ready={str(results['database']).lower()}")
        self.stdout.write(f"redis_ready={str(results['redis']).lower()}")
        if not all(results.values()):
            raise CommandError('One or more required runtime services are unavailable.')
        self.stdout.write(self.style.SUCCESS('Runtime services are ready.'))
