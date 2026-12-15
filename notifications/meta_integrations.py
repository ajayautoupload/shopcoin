"""Meta account configuration, token encryption, and safe API helpers."""

import base64
import hashlib
from datetime import timedelta

import requests
from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings
from django.utils import timezone

from .models import MetaBusinessIntegration

REQUEST_TIMEOUT = (3.05, 15)
INSTAGRAM_SCOPES = ('instagram_business_basic',)


class MetaIntegrationError(Exception):
    """A safe integration error; never includes a token or raw provider body."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = str(code)[:64]


class TokenDecryptionError(MetaIntegrationError):
    pass


def graph_api_version():
    value = str(getattr(settings, 'META_GRAPH_API_VERSION', 'v27.0')).strip()
    if not value.startswith('v') or not value[1:].replace('.', '').isdigit():
        raise MetaIntegrationError('META_VERSION_INVALID', 'Meta Graph API version is not configured correctly.')
    return value


def instagram_configuration():
    return {
        'app_id': str(getattr(settings, 'META_APP_ID', '')).strip(),
        'app_secret': str(getattr(settings, 'META_APP_SECRET', '')).strip(),
        'redirect_uri': str(getattr(settings, 'INSTAGRAM_REDIRECT_URI', '')).strip(),
    }


def whatsapp_configuration():
    return {
        'app_id': str(getattr(settings, 'META_APP_ID', '')).strip(),
        'app_secret': str(getattr(settings, 'META_APP_SECRET', '')).strip(),
        'config_id': str(getattr(settings, 'WHATSAPP_EMBEDDED_SIGNUP_CONFIG_ID', '')).strip(),
    }


def is_instagram_configured():
    config = instagram_configuration()
    return bool(config['app_id'] and config['app_secret'] and config['redirect_uri'])


def is_whatsapp_signup_configured():
    config = whatsapp_configuration()
    return bool(config['app_id'] and config['app_secret'] and config['config_id'])


def _fernet():
    secret = str(getattr(settings, 'SECRET_KEY', '')).encode('utf-8')
    if len(secret) < 32:
        raise MetaIntegrationError('TOKEN_ENCRYPTION_UNAVAILABLE', 'Secure token storage is not configured.')
    key_material = hashlib.sha256(b'shopcoin-meta-token-encryption-v1:' + secret).digest()
    return Fernet(base64.urlsafe_b64encode(key_material))


def encrypt_access_token(token):
    if not isinstance(token, str) or not token.strip():
        raise MetaIntegrationError('TOKEN_EMPTY', 'Meta did not return an access token.')
    return _fernet().encrypt(token.encode('utf-8')).decode('ascii')


def decrypt_access_token(ciphertext):
    if not ciphertext:
        raise TokenDecryptionError('TOKEN_MISSING', 'No connected Meta access token is stored.')
    try:
        return _fernet().decrypt(ciphertext.encode('ascii')).decode('utf-8')
    except (InvalidToken, UnicodeError, ValueError):
        raise TokenDecryptionError('TOKEN_DECRYPT_FAILED', 'The stored Meta token cannot be decrypted; reconnect the account.') from None


def get_or_create_integration(shop):
    integration, _ = MetaBusinessIntegration.objects.get_or_create(shop=shop)
    return integration


def _provider_error(response):
    try:
        payload = response.json()
    except (ValueError, AttributeError):
        payload = {}
    error = payload.get('error', {}) if isinstance(payload, dict) else {}
    code = error.get('code') if isinstance(error, dict) else None
    safe_code = f'META_{code}' if isinstance(code, (str, int)) else f'HTTP_{response.status_code}'
    return MetaIntegrationError(safe_code, f'Meta rejected the account request (HTTP {response.status_code}, code {safe_code}).')


def _request_json(method, url, *, params=None, data=None):
    try:
        response = requests.request(method, url, params=params, data=data, timeout=REQUEST_TIMEOUT)
    except requests.RequestException:
        raise MetaIntegrationError('META_NETWORK_ERROR', 'Could not reach Meta. You can retry the connection.') from None
    try:
        payload = response.json()
    except (ValueError, AttributeError):
        payload = None
    if response.status_code >= 400 or not isinstance(payload, dict):
        raise _provider_error(response)
    if isinstance(payload.get('error'), dict):
        raise _provider_error(response)
    return payload


def instagram_authorize_url(state):
    config = instagram_configuration()
    if not is_instagram_configured():
        raise MetaIntegrationError('INSTAGRAM_NOT_CONFIGURED', 'Instagram connection is unavailable until Meta App ID, App Secret, and redirect URI are configured.')
    from urllib.parse import urlencode
    params = {
        'client_id': config['app_id'],
        'redirect_uri': config['redirect_uri'],
        'response_type': 'code',
        'scope': ','.join(INSTAGRAM_SCOPES),
        'state': state,
        'enable_fb_login': '0',
        'force_authentication': '1',
    }
    return 'https://www.instagram.com/oauth/authorize/?' + urlencode(params)


def complete_instagram_oauth(code):
    config = instagram_configuration()
    if not is_instagram_configured():
        raise MetaIntegrationError('INSTAGRAM_NOT_CONFIGURED', 'Instagram connection is not configured.')
    short_token = _request_json(
        'POST', 'https://api.instagram.com/oauth/access_token',
        data={
            'client_id': config['app_id'],
            'client_secret': config['app_secret'],
            'grant_type': 'authorization_code',
            'redirect_uri': config['redirect_uri'],
            'code': code,
        },
    )
    token = short_token.get('access_token')
    if not token:
        raise MetaIntegrationError('INSTAGRAM_TOKEN_MISSING', 'Meta did not return an Instagram access token.')
    long_token = _request_json(
        'GET', 'https://graph.instagram.com/access_token',
        params={
            'grant_type': 'ig_exchange_token',
            'client_secret': config['app_secret'],
            'access_token': token,
        },
    )
    token = long_token.get('access_token')
    if not token:
        raise MetaIntegrationError('INSTAGRAM_TOKEN_MISSING', 'Meta did not return a long-lived Instagram token.')
    me = _request_json(
        'GET', 'https://graph.instagram.com/me',
        params={'fields': 'user_id,username', 'access_token': token},
    )
    account_id = str(me.get('user_id') or me.get('id') or '').strip()
    username = str(me.get('username') or '').strip()[:120]
    if not account_id or not username:
        raise MetaIntegrationError('INSTAGRAM_PROFILE_INVALID', 'Meta did not return a usable Instagram business profile.')
    expires_in = long_token.get('expires_in')
    try:
        expires_at = timezone.now() + timedelta(seconds=max(0, int(expires_in))) if expires_in is not None else None
    except (ValueError, TypeError, OverflowError):
        expires_at = None
    return {'token': token, 'account_id': account_id[:64], 'username': username, 'expires_at': expires_at}


def exchange_whatsapp_signup_code(code, phone_number_id, business_account_id):
    config = whatsapp_configuration()
    if not is_whatsapp_signup_configured():
        raise MetaIntegrationError('WHATSAPP_NOT_CONFIGURED', 'WhatsApp Embedded Signup is unavailable until Meta App ID, App Secret, and configuration ID are set.')
    version = graph_api_version()
    token_payload = _request_json(
        'GET', f'https://graph.facebook.com/{version}/oauth/access_token',
        params={'client_id': config['app_id'], 'client_secret': config['app_secret'], 'code': code},
    )
    token = token_payload.get('access_token')
    if not token:
        raise MetaIntegrationError('WHATSAPP_TOKEN_MISSING', 'Meta did not return a WhatsApp access token.')
    phone_payload = _request_json(
        'GET', f'https://graph.facebook.com/{version}/{phone_number_id}',
        params={
            'fields': 'id,display_phone_number,verified_name,whatsapp_business_account',
            'access_token': token,
        },
    )
    linked_account = phone_payload.get('whatsapp_business_account') or {}
    returned_business_id = str(linked_account.get('id') or '').strip() if isinstance(linked_account, dict) else ''
    returned_phone_id = str(phone_payload.get('id') or '').strip()
    if returned_phone_id != phone_number_id or returned_business_id != business_account_id:
        raise MetaIntegrationError('WHATSAPP_ASSET_MISMATCH', 'Meta returned assets that do not match the selected WhatsApp account.')
    expires_in = token_payload.get('expires_in')
    try:
        expires_at = timezone.now() + timedelta(seconds=max(0, int(expires_in))) if expires_in is not None else None
    except (ValueError, TypeError, OverflowError):
        expires_at = None
    return {
        'token': token,
        'phone_number_id': returned_phone_id[:64],
        'business_account_id': returned_business_id[:64],
        'display_phone': str(phone_payload.get('display_phone_number') or '')[:32],
        'business_name': str(phone_payload.get('verified_name') or '')[:180],
        'expires_at': expires_at,
    }


def get_whatsapp_credentials(shop):
    """Return credentials only for this shop; never fall back across shops."""
    if shop is None:
        token = str(getattr(settings, 'WHATSAPP_ACCESS_TOKEN', '')).strip()
        phone_id = str(getattr(settings, 'WHATSAPP_PHONE_NUMBER_ID', '')).strip()
        return token, phone_id
    integration = MetaBusinessIntegration.objects.filter(shop=shop).first()
    if not integration or integration.whatsapp_status != MetaBusinessIntegration.ConnectionStatus.CONNECTED:
        return None, None
    if integration.whatsapp_token_expires_at and integration.whatsapp_token_expires_at <= timezone.now():
        MetaBusinessIntegration.objects.filter(pk=integration.pk).update(
            whatsapp_status=MetaBusinessIntegration.ConnectionStatus.REAUTH_REQUIRED,
            whatsapp_health_message='Token expired; reconnect required.', updated_at=timezone.now(),
        )
        return None, None
    try:
        token = decrypt_access_token(integration.whatsapp_token_ciphertext)
    except TokenDecryptionError:
        MetaBusinessIntegration.objects.filter(pk=integration.pk).update(
            whatsapp_status=MetaBusinessIntegration.ConnectionStatus.REAUTH_REQUIRED,
            whatsapp_health_message='Token storage needs repair; reconnect required.', updated_at=timezone.now(),
        )
        return None, None
    return token, integration.whatsapp_phone_number_id


def mark_whatsapp_reauth_required(shop, reason='Meta access was rejected; reconnect required.'):
    if shop is None:
        return
    MetaBusinessIntegration.objects.filter(shop=shop).update(
        whatsapp_status=MetaBusinessIntegration.ConnectionStatus.REAUTH_REQUIRED,
        whatsapp_health_message=reason[:120],
        whatsapp_health_checked_at=timezone.now(),
        updated_at=timezone.now(),
    )


def mark_instagram_reauth_required(integration, reason='Meta access was rejected; reconnect required.'):
    MetaBusinessIntegration.objects.filter(pk=integration.pk).update(
        instagram_status=MetaBusinessIntegration.ConnectionStatus.REAUTH_REQUIRED,
        instagram_health_message=reason[:120],
        instagram_health_checked_at=timezone.now(),
        updated_at=timezone.now(),
    )


def check_instagram_health(integration):
    if integration.instagram_status != MetaBusinessIntegration.ConnectionStatus.CONNECTED:
        return False, 'Not connected.'
    if integration.instagram_token_expires_at and integration.instagram_token_expires_at <= timezone.now():
        mark_instagram_reauth_required(integration, 'Token expired; reconnect required.')
        return False, 'Token expired; reconnect required.'
    try:
        token = decrypt_access_token(integration.instagram_token_ciphertext)
        _request_json(
            'GET', 'https://graph.instagram.com/me',
            params={'fields': 'user_id,username', 'access_token': token},
        )
    except MetaIntegrationError as error:
        mark_instagram_reauth_required(integration, 'Meta rejected access; reconnect required.')
        return False, error.code
    MetaBusinessIntegration.objects.filter(pk=integration.pk).update(
        instagram_health_checked_at=timezone.now(), instagram_health_message='Connected and reachable.',
    )
    return True, 'Connected and reachable.'


def check_whatsapp_health(integration):
    if integration.whatsapp_status != MetaBusinessIntegration.ConnectionStatus.CONNECTED:
        return False, 'Not connected.'
    if integration.whatsapp_token_expires_at and integration.whatsapp_token_expires_at <= timezone.now():
        mark_whatsapp_reauth_required(integration.shop, 'Token expired; reconnect required.')
        return False, 'Token expired; reconnect required.'
    try:
        token = decrypt_access_token(integration.whatsapp_token_ciphertext)
        version = graph_api_version()
        data = _request_json(
            'GET', f'https://graph.facebook.com/{version}/{integration.whatsapp_phone_number_id}',
            params={'fields': 'id,display_phone_number,verified_name', 'access_token': token},
        )
        if str(data.get('id') or '') != integration.whatsapp_phone_number_id:
            raise MetaIntegrationError('WHATSAPP_ASSET_MISMATCH', 'Meta returned a different phone number asset.')
    except MetaIntegrationError as error:
        mark_whatsapp_reauth_required(integration.shop, 'Meta rejected access; reconnect required.')
        return False, error.code
    MetaBusinessIntegration.objects.filter(pk=integration.pk).update(
        whatsapp_health_checked_at=timezone.now(), whatsapp_health_message='Connected and reachable.',
    )
    return True, 'Connected and reachable.'
