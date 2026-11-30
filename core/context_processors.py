from django.conf import settings


def web_push_config(request):
    """Expose only the public VAPID key to templates."""
    return {'WEBPUSH_VAPID_PUBLIC_KEY': settings.WEBPUSH_VAPID_PUBLIC_KEY if settings.WEBPUSH_ENABLED else ''}
