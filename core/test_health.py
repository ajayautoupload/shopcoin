from unittest.mock import patch

from django.test import SimpleTestCase, override_settings
from django.urls import reverse
from django.core.management import call_command
from django.core.management.base import CommandError
from io import StringIO


class RuntimeHealthTests(SimpleTestCase):
    def test_liveness_has_no_service_details(self):
        response = self.client.get(reverse('health_live'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {'status': 'ok'})

    @patch('core.health.check_runtime_services', return_value={'database': True, 'redis': True})
    def test_ready_when_database_and_redis_are_healthy(self, _probe):
        response = self.client.get(reverse('health_ready'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {'status': 'ready'})

    @patch('core.health.check_runtime_services', return_value={'database': True, 'redis': False})
    def test_unready_response_does_not_disclose_service_details(self, _probe):
        response = self.client.get(reverse('health_ready'))
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json(), {'status': 'unavailable'})

    @override_settings(REDIS_URL='')
    @patch('core.runtime_health.check_database', return_value=True)
    def test_development_without_redis_reports_only_database(self, _database):
        from core.runtime_health import check_runtime_services

        result = check_runtime_services()
        self.assertEqual(result, {'database': True, 'redis': True})

    @patch('core.management.commands.check_runtime_services.check_runtime_services', return_value={'database': True, 'redis': False})
    def test_service_check_reports_boolean_status_without_details(self, _probe):
        output = StringIO()
        with self.assertRaises(CommandError):
            call_command('check_runtime_services', stdout=output)
        self.assertIn('database_ready=true', output.getvalue())
        self.assertIn('redis_ready=false', output.getvalue())
        self.assertNotIn('://', output.getvalue())

    @override_settings(REDIS_URL='rediss://health-check.invalid/0')
    @patch('redis.Redis.from_url')
    def test_redis_health_probe_uses_bounded_secret_safe_ping(self, from_url):
        from_url.return_value.ping.return_value = True
        from core.runtime_health import check_redis

        self.assertTrue(check_redis())
        from_url.assert_called_once_with(
            'rediss://health-check.invalid/0', socket_connect_timeout=3, socket_timeout=3
        )
        from_url.return_value.ping.assert_called_once_with()
