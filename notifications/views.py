
import hashlib
import hmac
import json

from django.conf import settings
from django.http import HttpResponse, HttpResponseBadRequest
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods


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

    # Webhook event received. Event processing will be added separately.
    return HttpResponse("EVENT_RECEIVED", status=200)
