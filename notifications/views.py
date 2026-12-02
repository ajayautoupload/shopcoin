
import hashlib
import hmac
import json

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.db import IntegrityError, transaction
from django.http import HttpResponse, HttpResponseBadRequest, JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods, require_POST

from .models import PushSubscription, WhatsAppWebhookEvent
from .whatsapp_webhooks import persist_webhook_payload


@login_required
@require_POST
def push_subscribe(request):
    if not settings.WEBPUSH_ENABLED:
        return JsonResponse({'error': 'Web Push is not configured.'}, status=503)
    try:
        payload = json.loads(request.body or '{}')
        endpoint = str(payload['endpoint']).strip()
        keys = payload['keys']
        p256dh, auth = str(keys['p256dh']).strip(), str(keys['auth']).strip()
        sound_enabled = payload.get('sound_enabled', True)
    except (json.JSONDecodeError, KeyError, TypeError, AttributeError):
        return JsonResponse({'error': 'Invalid push subscription.'}, status=400)
    if not endpoint.startswith('https://') or len(endpoint) > 2048 or not p256dh or not auth or len(p256dh) > 256 or len(auth) > 128:
        return JsonResponse({'error': 'Invalid push subscription.'}, status=400)
    with transaction.atomic():
        subscription = PushSubscription.objects.select_for_update().filter(endpoint=endpoint).first()
        if subscription and subscription.user_id != request.user.pk:
            return JsonResponse({'error': 'This push endpoint belongs to another account.'}, status=409)
        if subscription:
            subscription.p256dh, subscription.auth = p256dh, auth
            if isinstance(sound_enabled, bool):
                subscription.sound_enabled = sound_enabled
            subscription.save(update_fields=('p256dh', 'auth', 'sound_enabled', 'updated_at'))
        else:
            try:
                with transaction.atomic():
                    subscription = PushSubscription.objects.create(
                        user=request.user, endpoint=endpoint, p256dh=p256dh, auth=auth,
                        sound_enabled=sound_enabled if isinstance(sound_enabled, bool) else True,
                    )
            except IntegrityError:
                subscription = PushSubscription.objects.filter(endpoint=endpoint, user=request.user).first()
                if not subscription:
                    return JsonResponse({'error': 'Could not save this push subscription.'}, status=409)
                subscription.p256dh, subscription.auth = p256dh, auth
                if isinstance(sound_enabled, bool):
                    subscription.sound_enabled = sound_enabled
                subscription.save(update_fields=('p256dh', 'auth', 'sound_enabled', 'updated_at'))
    return JsonResponse({'ok': True})


@login_required
@require_POST
def push_unsubscribe(request):
    try:
        endpoint = json.loads(request.body or '{}').get('endpoint', '')
    except (json.JSONDecodeError, AttributeError):
        return JsonResponse({'error': 'Invalid push endpoint.'}, status=400)
    PushSubscription.objects.filter(user=request.user, endpoint=endpoint).delete()
    return JsonResponse({'ok': True})


@login_required
@require_POST
def push_preferences(request):
    try:
        sound_enabled = json.loads(request.body or '{}').get('sound_enabled')
    except (json.JSONDecodeError, AttributeError):
        return JsonResponse({'error': 'Invalid notification preference.'}, status=400)
    if not isinstance(sound_enabled, bool):
        return JsonResponse({'error': 'Invalid notification preference.'}, status=400)
    PushSubscription.objects.filter(user=request.user).update(sound_enabled=sound_enabled)
    return JsonResponse({'ok': True})


@require_http_methods(["GET", "POST"])
@csrf_exempt
def whatsapp_webhook(request):
    # Meta webhook URL verification
    if request.method == "GET":
        mode = request.GET.get("hub.mode")
        token = request.GET.get("hub.verify_token")
        challenge = request.GET.get("hub.challenge")

        if (
            mode == "subscribe"
            and token
            and settings.WHATSAPP_VERIFY_TOKEN
            and hmac.compare_digest(token, settings.WHATSAPP_VERIFY_TOKEN)
        ):
            return HttpResponse(challenge or "", content_type="text/plain")

        return HttpResponse("Verification failed", status=403)

    # Verify Meta's POST request signature
    app_secret = settings.META_APP_SECRET
    if not app_secret:
        return HttpResponse("Webhook secret not configured", status=500)

    content_length = request.META.get('CONTENT_LENGTH')
    if content_length and content_length.isdigit() and int(content_length) > 1_000_000:
        return HttpResponse("Payload too large", status=413)

    signature = request.headers.get("X-Hub-Signature-256", "")
    if not signature.startswith("sha256="):
        return HttpResponse("Missing signature", status=403)

    expected_signature = "sha256=" + hmac.new(
        app_secret.encode("utf-8"),
        request.body,
        hashlib.sha256,
    ).hexdigest()

    if not hmac.compare_digest(signature, expected_signature):
        return HttpResponse("Invalid signature", status=403)

    try:
        payload = json.loads(request.body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return HttpResponseBadRequest("Invalid JSON")

    # Validly signed but unknown payload shapes are recorded for safe inspection;
    # the receiver still acknowledges them so Meta does not retry forever.
    try:
        persist_webhook_payload(payload)
    except (TypeError, ValueError):
        # A malformed/unsupported nested event must not turn the webhook into a
        # 500 response. Persist a compact opaque record for later diagnostics.
        fallback = {'payload_type': type(payload).__name__}
        event_key = hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode('utf-8')).hexdigest()
        WhatsAppWebhookEvent.objects.get_or_create(
            event_key=event_key,
            defaults={'event_type': 'unknown:malformed', 'payload': fallback, 'processed': True},
        )
    return HttpResponse("EVENT_RECEIVED", status=200)
