import logging

from django.http import JsonResponse
from django.views.decorators.http import require_GET

from .runtime_health import check_runtime_services


logger = logging.getLogger(__name__)


@require_GET
def live(request):
    """Process liveness only; suitable for a low-cost service supervisor probe."""
    return JsonResponse({'status': 'ok'})


@require_GET
def ready(request):
    """Check required data services without disclosing settings or errors."""
    results = check_runtime_services()
    if all(results.values()):
        return JsonResponse({'status': 'ready'})
    logger.warning(
        'Readiness probe failed (database_ready=%s, redis_ready=%s).',
        results['database'], results['redis'],
    )
    return JsonResponse({'status': 'unavailable'}, status=503)
