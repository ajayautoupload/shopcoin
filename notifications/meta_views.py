"""Shopkeeper-only Meta account connection endpoints."""

import hmac
import json
import secrets
import time

from django.contrib import messages
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_POST

from accounts.decorators import shopkeeper_required
from shops.access import shop_is_owned_by
from shops.models import Shop

from .meta_integrations import (
    MetaIntegrationError,
    check_instagram_health,
    check_whatsapp_health,
    complete_instagram_oauth,
    encrypt_access_token,
    exchange_whatsapp_signup_code,
    get_or_create_integration,
    instagram_authorize_url,
    is_instagram_configured,
    is_whatsapp_signup_configured,
)
from .models import MetaBusinessIntegration

STATE_LIFETIME_SECONDS = 600
STATE_SESSION_PREFIX = 'meta_connect_state:'


def _owned_shop(request, shop_id):
    shop = get_object_or_404(Shop, pk=shop_id)
    if not shop_is_owned_by(request.user, shop):
        from django.http import Http404
        raise Http404
    return shop


def _new_state(request, *, platform, shop):
    state = secrets.token_urlsafe(32)
    request.session[f'{STATE_SESSION_PREFIX}{platform}'] = {
        'state': state,
        'shop_id': shop.pk,
        'user_id': request.user.pk,
        'issued_at': int(time.time()),
    }
    request.session.modified = True
    return state


def _consume_state(request, *, platform, state):
    session_key = f'{STATE_SESSION_PREFIX}{platform}'
    expected = request.session.pop(session_key, None)
    request.session.modified = True
    if not isinstance(expected, dict) or not isinstance(state, str):
        return None
    try:
        age = int(time.time()) - int(expected.get('issued_at', 0))
    except (TypeError, ValueError, OverflowError):
        return None
    if (
        age < 0 or age > STATE_LIFETIME_SECONDS
        or expected.get('user_id') != request.user.pk
        or not hmac.compare_digest(expected.get('state', ''), state)
    ):
        return None
    return expected.get('shop_id')


@shopkeeper_required
@require_GET
def meta_integrations(request, shop_id):
    shop = _owned_shop(request, shop_id)
    integration = MetaBusinessIntegration.objects.filter(shop=shop).first()
    return render(request, 'shopkeeper/meta_integrations.html', {
        'shop': shop,
        'integration': integration,
        'instagram_configured': is_instagram_configured(),
        'whatsapp_configured': is_whatsapp_signup_configured(),
        'whatsapp_start_url': reverse('shops:whatsapp_signup_start', kwargs={'shop_id': shop.pk}),
        'whatsapp_complete_url': reverse('shops:whatsapp_signup_complete'),
    })


@shopkeeper_required
@require_POST
def instagram_connect_start(request, shop_id):
    shop = _owned_shop(request, shop_id)
    try:
        state = _new_state(request, platform='instagram', shop=shop)
        url = instagram_authorize_url(state)
    except MetaIntegrationError as error:
        messages.error(request, str(error))
        return redirect('shops:meta_integrations', shop_id=shop.pk)
    return redirect(url)


@shopkeeper_required
@require_GET
def instagram_callback(request):
    state_shop_id = _consume_state(request, platform='instagram', state=request.GET.get('state', ''))
    if state_shop_id is None:
        messages.error(request, 'Instagram connection was rejected because its security state was invalid or expired. Start again from your shop settings.')
        return redirect('shops:dashboard')
    shop = _owned_shop(request, state_shop_id)
    if request.GET.get('error') or not request.GET.get('code'):
        messages.error(request, 'Instagram authorization was not completed. Your existing connection was not changed.')
        return redirect('shops:meta_integrations', shop_id=shop.pk)
    if len(request.GET['code']) > 4096:
        messages.error(request, 'Instagram returned an invalid authorization response. Your existing connection was not changed.')
        return redirect('shops:meta_integrations', shop_id=shop.pk)
    try:
        connected = complete_instagram_oauth(request.GET['code'])
        integration = get_or_create_integration(shop)
        integration.instagram_token_ciphertext = encrypt_access_token(connected['token'])
        integration.instagram_account_id = connected['account_id']
        integration.instagram_username = connected['username']
        integration.instagram_token_expires_at = connected['expires_at']
        integration.instagram_status = MetaBusinessIntegration.ConnectionStatus.CONNECTED
        integration.instagram_health_checked_at = None
        integration.instagram_health_message = 'Connected; health check not yet run.'
        integration.save(update_fields=(
            'instagram_token_ciphertext', 'instagram_account_id', 'instagram_username',
            'instagram_token_expires_at', 'instagram_status', 'instagram_health_checked_at',
            'instagram_health_message', 'updated_at',
        ))
    except MetaIntegrationError as error:
        messages.error(request, f'Instagram could not be connected ({error.code}). Your previous connection, if any, was kept.')
        return redirect('shops:meta_integrations', shop_id=shop.pk)
    messages.success(request, f'Instagram account @{integration.instagram_username} connected.')
    return redirect('shops:meta_integrations', shop_id=shop.pk)


@shopkeeper_required
@require_POST
def whatsapp_signup_start(request, shop_id):
    shop = _owned_shop(request, shop_id)
    if not is_whatsapp_signup_configured():
        return JsonResponse({'error': 'WhatsApp Embedded Signup is not configured in this deployment.'}, status=503)
    state = _new_state(request, platform='whatsapp', shop=shop)
    from django.conf import settings
    return JsonResponse({
        'state': state,
        'app_id': settings.META_APP_ID,
        'config_id': settings.WHATSAPP_EMBEDDED_SIGNUP_CONFIG_ID,
        'graph_api_version': settings.META_GRAPH_API_VERSION,
        'complete_url': reverse('shops:whatsapp_signup_complete'),
    })


@shopkeeper_required
@require_POST
def whatsapp_signup_complete(request):
    if len(request.body or b'') > 16384:
        return JsonResponse({'error': 'Signup response is too large.'}, status=400)
    try:
        payload = json.loads(request.body or '{}')
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JsonResponse({'error': 'Invalid signup response.'}, status=400)
    if not isinstance(payload, dict):
        return JsonResponse({'error': 'Invalid signup response.'}, status=400)
    shop_id = _consume_state(request, platform='whatsapp', state=payload.get('state'))
    if shop_id is None:
        return JsonResponse({'error': 'Signup security state is invalid or expired. Start again.'}, status=400)
    shop = _owned_shop(request, shop_id)
    code = payload.get('code')
    phone_id = str(payload.get('phone_number_id') or '')
    business_id = str(payload.get('business_account_id') or '')
    if not isinstance(code, str) or not code or len(code) > 4096:
        return JsonResponse({'error': 'Meta did not return an authorization code.'}, status=400)
    if not phone_id.isdigit() or not business_id.isdigit() or len(phone_id) > 64 or len(business_id) > 64:
        return JsonResponse({'error': 'Meta did not return valid WhatsApp business assets.'}, status=400)
    try:
        connected = exchange_whatsapp_signup_code(code, phone_id, business_id)
        integration = get_or_create_integration(shop)
        integration.whatsapp_token_ciphertext = encrypt_access_token(connected['token'])
        integration.whatsapp_business_account_id = connected['business_account_id']
        integration.whatsapp_phone_number_id = connected['phone_number_id']
        integration.whatsapp_display_phone = connected['display_phone']
        integration.whatsapp_business_name = connected['business_name']
        integration.whatsapp_token_expires_at = connected['expires_at']
        integration.whatsapp_status = MetaBusinessIntegration.ConnectionStatus.CONNECTED
        integration.whatsapp_health_checked_at = None
        integration.whatsapp_health_message = 'Connected; health check not yet run.'
        integration.save(update_fields=(
            'whatsapp_token_ciphertext', 'whatsapp_business_account_id',
            'whatsapp_phone_number_id', 'whatsapp_display_phone', 'whatsapp_business_name',
            'whatsapp_token_expires_at', 'whatsapp_status', 'whatsapp_health_checked_at',
            'whatsapp_health_message', 'updated_at',
        ))
    except MetaIntegrationError as error:
        return JsonResponse({'error': f'WhatsApp could not be connected ({error.code}). Existing connection was kept.'}, status=400)
    return JsonResponse({'connected': True, 'account_name': integration.whatsapp_business_name, 'display_phone': integration.whatsapp_display_phone})


@shopkeeper_required
@require_POST
def meta_disconnect(request, shop_id, platform):
    shop = _owned_shop(request, shop_id)
    integration = MetaBusinessIntegration.objects.filter(shop=shop).first()
    if not integration:
        return redirect('shops:meta_integrations', shop_id=shop.pk)
    if platform == 'instagram':
        integration.instagram_status = MetaBusinessIntegration.ConnectionStatus.DISCONNECTED
        integration.instagram_account_id = ''
        integration.instagram_username = ''
        integration.instagram_token_ciphertext = ''
        integration.instagram_token_expires_at = None
        integration.instagram_health_checked_at = None
        integration.instagram_health_message = ''
        fields = ('instagram_status', 'instagram_account_id', 'instagram_username', 'instagram_token_ciphertext', 'instagram_token_expires_at', 'instagram_health_checked_at', 'instagram_health_message', 'updated_at')
    elif platform == 'whatsapp':
        integration.whatsapp_status = MetaBusinessIntegration.ConnectionStatus.DISCONNECTED
        integration.whatsapp_business_account_id = ''
        integration.whatsapp_phone_number_id = ''
        integration.whatsapp_display_phone = ''
        integration.whatsapp_business_name = ''
        integration.whatsapp_token_ciphertext = ''
        integration.whatsapp_token_expires_at = None
        integration.whatsapp_health_checked_at = None
        integration.whatsapp_health_message = ''
        fields = ('whatsapp_status', 'whatsapp_business_account_id', 'whatsapp_phone_number_id', 'whatsapp_display_phone', 'whatsapp_business_name', 'whatsapp_token_ciphertext', 'whatsapp_token_expires_at', 'whatsapp_health_checked_at', 'whatsapp_health_message', 'updated_at')
    else:
        return JsonResponse({'error': 'Unknown integration.'}, status=404)
    integration.save(update_fields=fields)
    messages.success(request, f'{platform.title()} has been disconnected.')
    return redirect('shops:meta_integrations', shop_id=shop.pk)


@shopkeeper_required
@require_POST
def meta_health_check(request, shop_id, platform):
    shop = _owned_shop(request, shop_id)
    integration = MetaBusinessIntegration.objects.filter(shop=shop).first()
    if not integration:
        messages.info(request, 'No Meta account is connected yet.')
        return redirect('shops:meta_integrations', shop_id=shop.pk)
    if platform == 'instagram':
        healthy, status = check_instagram_health(integration)
    elif platform == 'whatsapp':
        healthy, status = check_whatsapp_health(integration)
    else:
        return JsonResponse({'error': 'Unknown integration.'}, status=404)
    (messages.success if healthy else messages.warning)(request, f'{platform.title()} health: {status}')
    return redirect('shops:meta_integrations', shop_id=shop.pk)
