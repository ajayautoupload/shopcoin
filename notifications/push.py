import json
import logging

from django.conf import settings

from .models import PushSubscription

logger = logging.getLogger(__name__)


def send_web_push(*, user_id, title, body, url, tag='shopcoin-message'):
    """Send best-effort Web Push; durable in-app chat is unaffected by push failures."""
    if not settings.WEBPUSH_ENABLED:
        return 0
    try:
        from pywebpush import WebPushException, webpush
    except ImportError:
        logger.warning('pywebpush is not installed; skipping background push delivery.')
        return 0
    sent = 0
    subscriptions = PushSubscription.objects.filter(user_id=user_id)
    for subscription in subscriptions.iterator():
        try:
            payload = json.dumps({
                'title': title, 'body': body[:240], 'url': url, 'tag': tag,
                'silent': not subscription.sound_enabled,
            })
            webpush(
                subscription_info={
                    'endpoint': subscription.endpoint,
                    'keys': {'p256dh': subscription.p256dh, 'auth': subscription.auth},
                },
                data=payload,
                vapid_private_key=settings.WEBPUSH_VAPID_PRIVATE_KEY,
                vapid_claims={'sub': settings.WEBPUSH_VAPID_SUBJECT},
                timeout=5,
            )
            sent += 1
        except WebPushException as exc:
            status_code = getattr(getattr(exc, 'response', None), 'status_code', None)
            if status_code in (404, 410):
                subscription.delete()
            else:
                logger.warning('Web Push delivery failed for subscription %s (HTTP %s).', subscription.pk, status_code)
        except Exception:
            logger.exception('Unexpected Web Push delivery failure for subscription %s.', subscription.pk)
    return sent
