from django.test import SimpleTestCase

from config.production import validate_production_environment


class ProductionEnvironmentValidationTests(SimpleTestCase):
    def valid_environment(self):
        return {
            'DJANGO_DEBUG': 'false',
            'DJANGO_SECRET_KEY': '0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ!@#$%^&*()-_=+',
            'DATABASE_URL': 'postgresql://shopcoin:masked@db.example.test:5432/shopcoin?sslmode=require',
            'REDIS_URL': 'rediss://default:masked@redis.example.test:6380/0',
            'DJANGO_ALLOWED_HOSTS': 'shopcoin.in,www.shopcoin.in',
            'DJANGO_CSRF_TRUSTED_ORIGINS': 'https://shopcoin.in,https://www.shopcoin.in',
        }

    def test_valid_production_environment_is_accepted(self):
        validate_production_environment(self.valid_environment(), debug=False, production_marker=True)

    def test_requires_explicit_debug_false_for_deployment_marker(self):
        environment = self.valid_environment()
        environment.pop('DJANGO_DEBUG')
        with self.assertRaisesMessage(RuntimeError, 'DJANGO_DEBUG must be explicitly set'):
            validate_production_environment(environment, debug=False, production_marker=True)

    def test_rejects_weak_secret_without_exposing_it(self):
        environment = self.valid_environment()
        environment['DJANGO_SECRET_KEY'] = 'A' * 64
        with self.assertRaisesMessage(RuntimeError, 'SECRET_KEY') as caught:
            validate_production_environment(environment, debug=False, production_marker=True)
        self.assertNotIn('A' * 64, str(caught.exception))

    def test_rejects_sqlite_in_production(self):
        environment = self.valid_environment()
        environment['DATABASE_URL'] = 'sqlite:///db.sqlite3'
        with self.assertRaisesMessage(RuntimeError, 'PostgreSQL URL'):
            validate_production_environment(environment, debug=False, production_marker=True)

    def test_requires_tls_redis_in_production(self):
        environment = self.valid_environment()
        environment['REDIS_URL'] = 'redis://redis.example.test:6379/0'
        with self.assertRaisesMessage(RuntimeError, 'TLS rediss://'):
            validate_production_environment(environment, debug=False, production_marker=True)

    def test_rejects_wildcard_hosts_and_non_https_csrf_origins(self):
        environment = self.valid_environment()
        environment['DJANGO_ALLOWED_HOSTS'] = '*'
        with self.assertRaisesMessage(RuntimeError, 'valid hostnames'):
            validate_production_environment(environment, debug=False, production_marker=True)

        environment = self.valid_environment()
        environment['DJANGO_CSRF_TRUSTED_ORIGINS'] = 'http://shopcoin.in'
        with self.assertRaisesMessage(RuntimeError, 'HTTPS origins'):
            validate_production_environment(environment, debug=False, production_marker=True)

    def test_csrf_origin_must_match_an_allowed_host(self):
        environment = self.valid_environment()
        environment['DJANGO_CSRF_TRUSTED_ORIGINS'] = 'https://unlisted.example.test'
        with self.assertRaisesMessage(RuntimeError, 'also appear in DJANGO_ALLOWED_HOSTS'):
            validate_production_environment(environment, debug=False, production_marker=True)
