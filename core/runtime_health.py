"""Small, secret-safe readiness probes for the web and service monitor."""

from django.conf import settings
from django.db import DatabaseError, connection


def check_database():
    with connection.cursor() as cursor:
        cursor.execute('SELECT 1')
        return cursor.fetchone()[0] == 1


def check_redis():
    redis_url = getattr(settings, 'REDIS_URL', '').strip()
    if not redis_url:
        return not getattr(settings, 'IS_PRODUCTION', False)

    try:
        import redis
    except ImportError:
        return False

    try:
        client = redis.Redis.from_url(redis_url, socket_connect_timeout=3, socket_timeout=3)
        return bool(client.ping())
    except (redis.RedisError, OSError, TimeoutError):
        return False


def check_runtime_services():
    """Return booleans only; never return configuration or exception contents."""
    results = {'database': False, 'redis': False}
    try:
        results['database'] = check_database()
    except (DatabaseError, OSError, TimeoutError):
        results['database'] = False
    try:
        results['redis'] = check_redis()
    except (OSError, TimeoutError):
        results['redis'] = False
    return results
