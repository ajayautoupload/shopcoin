"""WhatsApp template sender, database outbox, and bill notification helpers."""

import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone as datetime_timezone
from decimal import Decimal
from email.utils import parsedate_to_datetime

import requests
from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Max
from django.utils import timezone

from .models import WhatsAppMessage, WhatsAppMessageAttempt


logger = logging.getLogger(__name__)
GRAPH_API_VERSION = getattr(settings, 'META_GRAPH_API_VERSION', 'v27.0')
REQUEST_TIMEOUT = (3.05, 20)
PHONE_PATTERN = re.compile(r'^\+?[1-9][0-9]{7,14}$')
TEMPLATE_NAME_PATTERN = re.compile(r'^[a-z0-9_]{1,255}$')
LANGUAGE_PATTERN = re.compile(r'^[a-z]{2,3}(?:_[A-Z]{2})?$')
IDEMPOTENCY_PATTERN = re.compile(r'^[A-Za-z0-9._:-]{1,128}$')
SENSITIVE_KEYS = ('access_token', 'token', 'secret', 'authorization', 'password', 'credential')


class WhatsAppSendError(Exception):
    """A safe, user-displayable failure; the associated attempt is persisted."""

    def __init__(self, code, message, record):
        super().__init__(message)
        self.code = code
        self.record = record


class WhatsAppIdempotencyConflict(ValueError):
    pass


@dataclass(frozen=True)
class WhatsAppSendResult:
    message: WhatsAppMessage
    duplicate: bool = False


def _safe_response(value, secrets):
    if isinstance(value, dict):
        safe = {}
        for key, item in value.items():
            if any(term in str(key).lower() for term in SENSITIVE_KEYS):
                safe[str(key)] = '[REDACTED]'
            else:
                safe[str(key)] = _safe_response(item, secrets)
        return safe
    if isinstance(value, list):
        return [_safe_response(item, secrets) for item in value]
    if isinstance(value, str):
        for secret in secrets:
            if secret:
                value = value.replace(secret, '[REDACTED]')
        return value[:4000]
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return str(value)[:4000]


def _safe_meta_log_value(value, *, secrets=(), recipient_phone=None, parameters=(), redact_message=False):
    if value is None:
        return None
    text = str(value)
    sensitive_values = [*secrets, recipient_phone]
    if recipient_phone:
        sensitive_values.append(f'+{recipient_phone.lstrip("+")}')
    if redact_message:
        sensitive_values.extend(parameters)
        # Meta diagnostics can echo a recipient number even when it is not an
        # exact string match (for example, with formatting or a country code).
        text = re.sub(r'(?<![A-Za-z0-9])\+?\d[\d\s().-]{6,}\d(?![A-Za-z0-9])', '[REDACTED_PHONE]', text)
    for sensitive in sensitive_values:
        if sensitive is not None and str(sensitive):
            text = text.replace(str(sensitive), '[REDACTED]')
    return text[:1000]


def _normalize_phone(phone):
    value = str(phone or '').strip()
    if not PHONE_PATTERN.fullmatch(value):
        raise ValueError('Recipient phone number must be in international E.164 format.')
    return value.lstrip('+')


def is_valid_whatsapp_phone(phone):
    """Return whether a saved phone number can be used by the WhatsApp sender."""
    try:
        _normalize_phone(phone)
    except ValueError:
        return False
    return True


def _normalize_parameters(parameters):
    if parameters is None:
        return []
    if not isinstance(parameters, (list, tuple)):
        raise ValueError('Template parameters must be a list of positional body values.')
    normalized = []
    for value in parameters:
        if value is None or isinstance(value, bool) or not isinstance(value, (str, int, float, Decimal)):
            raise ValueError('Template body parameters must be text or numeric values.')
        text_value = str(value)
        if len(text_value) > 1024:
            raise ValueError('Template parameters cannot exceed 1024 characters.')
        normalized.append(text_value)
    return normalized


def _validate_template(template_name, language):
    if not isinstance(template_name, str) or not TEMPLATE_NAME_PATTERN.fullmatch(template_name):
        raise ValueError('Template name must use lowercase letters, numbers, and underscores.')
    if not isinstance(language, str) or not LANGUAGE_PATTERN.fullmatch(language):
        raise ValueError('Template language must be a valid language code such as en_US or hi.')


def _same_request(record, *, phone, template_name, language, parameters, customer, shop):
    return (
        record.recipient_phone == phone
        and record.template_name == template_name
        and record.template_language == language
        and record.template_parameters == parameters
        and record.customer_id == getattr(customer, 'pk', None)
        and record.shop_id == getattr(shop, 'pk', None)
    )


def _reserve_message(*, key, phone, template_name, language, parameters, customer, shop, bill=None, notification_type=''):
    defaults = {
        'recipient_phone': phone,
        'message_type': 'TEMPLATE',
        'template_name': template_name,
        'template_language': language,
        'template_parameters': parameters,
        'customer': customer,
        'shop': shop,
        'bill': bill,
        'notification_type': notification_type,
        'direction': WhatsAppMessage.Direction.OUTBOUND,
        'status': WhatsAppMessage.Status.PENDING,
    }
    with transaction.atomic():
        try:
            # A savepoint lets a concurrent unique-key collision be recovered
            # without aborting the surrounding transaction.
            with transaction.atomic():
                message = WhatsAppMessage.objects.create(idempotency_key=key, **defaults)
            return message, False
        except IntegrityError:
            message = WhatsAppMessage.objects.select_for_update().filter(idempotency_key=key).first()
            if message is None:
                raise
            if not _same_request(
                message, phone=phone, template_name=template_name, language=language,
                parameters=parameters, customer=customer, shop=shop,
            ):
                raise WhatsAppIdempotencyConflict('This idempotency key was already used for a different WhatsApp message.')
            return message, True


def _retry_after_seconds(value):
    if not value:
        return None
    try:
        return max(0, int(float(value)))
    except (TypeError, ValueError):
        try:
            when = parsedate_to_datetime(str(value))
            if when.tzinfo is None:
                when = when.replace(tzinfo=datetime_timezone.utc)
            return max(0, int((when - datetime.now(datetime_timezone.utc)).total_seconds()))
        except (TypeError, ValueError, OverflowError):
            return None


def _mark_failed(
    message, *, code, detail, provider_response=None, http_status=None,
    meta_code=None, retry_after=None, meta_message=None, meta_type=None,
    meta_error_subcode=None, meta_fbtrace_id=None, configuration_diagnostics=None,
):
    now = timezone.now()
    # A webhook may have delivered/read the message while the API response was
    # in flight. Never overwrite that more authoritative terminal state.
    message.refresh_from_db()
    if message.status in (
        WhatsAppMessage.Status.SENT,
        WhatsAppMessage.Status.DELIVERED,
        WhatsAppMessage.Status.READ,
    ):
        return message
    message.status = WhatsAppMessage.Status.FAILED
    message.failed_at = now
    message.status_updated_at = now
    message.error_code = str(code)[:64]
    message.error_details = str(detail)[:4000]
    retryable = _is_retryable_failure(code=code, http_status=http_status, meta_code=meta_code)
    max_retries = max(0, int(getattr(settings, 'WHATSAPP_MAX_RETRIES', 5)))
    if retryable and message.retry_count < max_retries:
        retry_number = message.retry_count
        base = max(1, int(getattr(settings, 'WHATSAPP_RETRY_BASE_SECONDS', 30)))
        cap = max(1, int(getattr(settings, 'WHATSAPP_RETRY_MAX_SECONDS', 3600)))
        delay = min(base * (2 ** min(retry_number, 30)), cap)
        provider_delay = _retry_after_seconds(retry_after)
        if provider_delay is not None:
            # A provider-supplied Retry-After is authoritative even when it is
            # longer than our normal exponential-backoff cap.
            delay = max(delay, provider_delay)
        message.retry_count += 1
        message.next_retry_at = now + timedelta(seconds=delay)
    else:
        message.next_retry_at = None
    if provider_response is not None:
        message.provider_response = provider_response
    message.save(update_fields=(
        'status', 'failed_at', 'status_updated_at', 'error_code', 'error_details',
        'provider_response', 'retry_count', 'next_retry_at', 'updated_at',
    ))
    if configuration_diagnostics is not None:
        logger.warning(
            'WhatsApp template send failed (kind=%s, http_status=%s, meta_message=%s, '
            'meta_type=%s, meta_code=%s, meta_error_subcode=%s, meta_fbtrace_id=%s, '
            'token_present=%s, phone_id_present=%s, phone_id_numeric=%s)',
            code, http_status, meta_message, meta_type, meta_code,
            meta_error_subcode, meta_fbtrace_id, *configuration_diagnostics,
        )
    else:
        logger.warning(
            'WhatsApp template send failed (kind=%s, http_status=%s, meta_message=%s, '
            'meta_type=%s, meta_code=%s, meta_error_subcode=%s, meta_fbtrace_id=%s)',
            code, http_status, meta_message, meta_type, meta_code,
            meta_error_subcode, meta_fbtrace_id,
        )
    return message


def _is_retryable_failure(*, code, http_status=None, meta_code=None):
    """Retry only explicit transient rejections or a pre-connect timeout."""
    if code == 'CONNECT_TIMEOUT':
        return True
    if http_status == 429 or (http_status is not None and 500 <= http_status <= 599):
        return True
    try:
        return int(meta_code) in {2, 4, 80007, 130429, 131000, 131016, 131056, 131057, 133004}
    except (TypeError, ValueError):
        return False


def _persist_success(message, provider_id, safe_response):
    now = timezone.now()
    try:
        with transaction.atomic():
            message = WhatsAppMessage.objects.select_for_update().get(pk=message.pk)
            message.provider_message_id = provider_id
            message.provider_response = safe_response
            message.error_code = ''
            message.error_details = ''
            message.failed_at = None
            message.next_retry_at = None
            if message.status in (WhatsAppMessage.Status.PENDING, WhatsAppMessage.Status.SENDING):
                message.status = WhatsAppMessage.Status.SENT
                message.sent_at = now
                message.status_updated_at = now
            message.save(update_fields=(
                'provider_message_id', 'provider_response', 'status', 'sent_at',
                'status_updated_at', 'error_code', 'error_details', 'failed_at',
                'next_retry_at', 'updated_at',
            ))
            return message
    except IntegrityError:
        # A status webhook can arrive before this HTTP response is persisted and
        # create a provider-ID placeholder. Merge our send metadata into that
        # canonical row instead of losing the successful send to a unique clash.
        if not WhatsAppMessage.objects.filter(provider_message_id=provider_id).exists():
            raise
        with transaction.atomic():
            message = WhatsAppMessage.objects.select_for_update().get(pk=message.pk)
            canonical = WhatsAppMessage.objects.select_for_update().get(provider_message_id=provider_id)
            if canonical.idempotency_key and canonical.idempotency_key != message.idempotency_key:
                raise WhatsAppIdempotencyConflict('Meta returned a message ID already linked to another send attempt.')
            canonical.idempotency_key = message.idempotency_key
            canonical.direction = message.direction
            canonical.recipient_phone = message.recipient_phone
            canonical.message_type = message.message_type
            canonical.template_name = message.template_name
            canonical.template_language = message.template_language
            canonical.template_parameters = message.template_parameters
            canonical.shop = message.shop
            canonical.customer = message.customer
            canonical.bill = message.bill
            canonical.provider_response = safe_response
            canonical.error_code = ''
            canonical.error_details = ''
            canonical.failed_at = None
            canonical.next_retry_at = None
            # Release the unique idempotency key before assigning it to the
            # canonical webhook placeholder.
            message.attempts.update(message=canonical)
            message.delete()
            if canonical.status == WhatsAppMessage.Status.PENDING:
                canonical.status = WhatsAppMessage.Status.SENT
                canonical.sent_at = now
                canonical.status_updated_at = now
            canonical.save(update_fields=(
                'idempotency_key', 'direction', 'recipient_phone', 'message_type',
                'template_name', 'template_language', 'template_parameters', 'shop',
                'customer', 'bill', 'provider_response', 'status', 'sent_at',
                'status_updated_at', 'error_code', 'error_details', 'failed_at',
                'next_retry_at', 'updated_at',
            ))
            return canonical


def _begin_send_attempt(message):
    with transaction.atomic():
        locked = WhatsAppMessage.objects.select_for_update().get(pk=message.pk)
        queued = locked.attempts.select_for_update().filter(
            outcome=WhatsAppMessageAttempt.Outcome.QUEUED,
            trigger=WhatsAppMessageAttempt.Trigger.ADMIN_RETRY,
        ).order_by('-started_at').first()
        if queued:
            queued.outcome = WhatsAppMessageAttempt.Outcome.SENDING
            queued.save(update_fields=('outcome',))
            return queued
        attempt_number = (locked.attempts.aggregate(value=Max('attempt_number'))['value'] or 0) + 1
        return WhatsAppMessageAttempt.objects.create(
            message=locked, attempt_number=attempt_number,
            trigger=WhatsAppMessageAttempt.Trigger.WORKER,
            outcome=WhatsAppMessageAttempt.Outcome.SENDING,
            started_at=timezone.now(),
        )


def _finish_send_attempt(attempt, *, message, failed=False):
    if attempt is None:
        return
    attempt.outcome = WhatsAppMessageAttempt.Outcome.FAILED if failed else WhatsAppMessageAttempt.Outcome.SENT
    attempt.provider_message_id = message.provider_message_id or ''
    attempt.error_code = message.error_code or ''
    attempt.error_details = message.error_details or ''
    attempt.completed_at = timezone.now()
    attempt.save(update_fields=('outcome', 'provider_message_id', 'error_code', 'error_details', 'completed_at'))


def send_template_message(
    *, recipient, template_name, language, parameters=None, idempotency_key,
    customer=None, shop=None, bill=None, notification_type='', _queued_message_id=None,
    _already_claimed=False,
):
    """Send an approved positional-body template and persist the attempt/result.

    `parameters` is a sequence of text/numeric values mapped, in order, to the
    template's BODY placeholders. Caller is responsible for selecting a Meta-
    approved template; Meta remains the final authority and rejected templates
    are persisted as failed attempts.
    """
    phone = _normalize_phone(recipient)
    _validate_template(template_name, language)
    body_parameters = _normalize_parameters(parameters)
    if not isinstance(idempotency_key, str) or not IDEMPOTENCY_PATTERN.fullmatch(idempotency_key):
        raise ValueError('A valid idempotency key is required for every WhatsApp send.')

    if _queued_message_id is not None:
        message = WhatsAppMessage.objects.get(pk=_queued_message_id)
        if not _same_request(
            message, phone=phone, template_name=template_name, language=language,
            parameters=body_parameters, customer=customer, shop=shop,
        ) or message.bill_id != getattr(bill, 'pk', None) or message.idempotency_key != idempotency_key:
            raise WhatsAppIdempotencyConflict('The queued WhatsApp message does not match this send request.')
        duplicate = False
    else:
        message, duplicate = _reserve_message(
            key=idempotency_key, phone=phone, template_name=template_name,
            language=language, parameters=body_parameters, customer=customer, shop=shop,
            bill=bill, notification_type=notification_type,
        )
        if duplicate:
            return WhatsAppSendResult(message=message, duplicate=True)

    # Claim a pending outbox row exactly once before making the external call.
    # This also prevents duplicate on_commit callbacks from issuing two sends.
    if _already_claimed:
        if message.status != WhatsAppMessage.Status.SENDING:
            return WhatsAppSendResult(message=message, duplicate=True)
    else:
        with transaction.atomic():
            claimed = WhatsAppMessage.objects.filter(
                pk=message.pk, status=WhatsAppMessage.Status.PENDING,
            ).update(
                status=WhatsAppMessage.Status.SENDING,
                status_updated_at=timezone.now(), last_attempt_at=timezone.now(),
            )
            if not claimed:
                message.refresh_from_db()
                return WhatsAppSendResult(message=message, duplicate=True)
            message.refresh_from_db()

    attempt = _begin_send_attempt(message)

    # A shop-linked message must use that shop's explicitly connected Meta
    # account. It must never fall back to another shop's/global business asset.
    from .meta_integrations import get_whatsapp_credentials, mark_whatsapp_reauth_required
    access_token, phone_number_id = get_whatsapp_credentials(shop)
    access_token = (access_token or '').strip()
    phone_number_id = (phone_number_id or '').strip()
    phone_id_numeric = bool(re.fullmatch(r'[0-9]{1,64}', phone_number_id))
    if not access_token or not phone_id_numeric:
        error_code = 'SHOP_WHATSAPP_NOT_CONNECTED' if shop else 'CONFIGURATION_MISSING'
        message = _mark_failed(
            message, code=error_code,
            detail='This shop has no active WhatsApp Business connection.' if shop else 'WhatsApp Cloud API credentials are not configured correctly.',
            configuration_diagnostics=(bool(access_token), bool(phone_number_id), phone_id_numeric) if not shop else None,
        )
        _finish_send_attempt(attempt, message=message, failed=True)
        raise WhatsAppSendError(error_code, message.error_details, message)

    template = {'name': template_name, 'language': {'code': language}}
    if body_parameters:
        template['components'] = [{
            'type': 'body',
            'parameters': [{'type': 'text', 'text': value} for value in body_parameters],
        }]
    payload = {
        'messaging_product': 'whatsapp',
        'recipient_type': 'individual',
        'to': phone,
        'type': 'template',
        'template': template,
    }
    url = f'https://graph.facebook.com/{GRAPH_API_VERSION}/{phone_number_id}/messages'
    try:
        response = requests.post(
            url,
            headers={'Authorization': f'Bearer {access_token}', 'Content-Type': 'application/json'},
            json=payload,
            timeout=REQUEST_TIMEOUT,
        )
    except requests.ConnectTimeout:
        message = _mark_failed(message, code='CONNECT_TIMEOUT', detail='Connection to WhatsApp API timed out before a response.')
        _finish_send_attempt(attempt, message=message, failed=True)
        raise WhatsAppSendError('CONNECT_TIMEOUT', message.error_details, message) from None
    except requests.Timeout:
        message = _mark_failed(
            message, code='AMBIGUOUS_TIMEOUT',
            detail='WhatsApp may have accepted this message; automatic retry was suppressed to avoid a duplicate.',
        )
        _finish_send_attempt(attempt, message=message, failed=True)
        raise WhatsAppSendError('AMBIGUOUS_TIMEOUT', message.error_details, message) from None
    except requests.RequestException:
        message = _mark_failed(
            message, code='AMBIGUOUS_NETWORK_ERROR',
            detail='The WhatsApp request outcome is unknown; automatic retry was suppressed to avoid a duplicate.',
        )
        _finish_send_attempt(attempt, message=message, failed=True)
        raise WhatsAppSendError('AMBIGUOUS_NETWORK_ERROR', message.error_details, message) from None

    try:
        response_data = response.json()
    except (ValueError, AttributeError):
        response_data = None
    app_secret = getattr(settings, 'META_APP_SECRET', '')
    safe_response = _safe_response(response_data, (access_token, app_secret))
    if response_data is None and response.status_code >= 400:
        # Some proxy/API failures return non-JSON bodies. Preserve a bounded,
        # redacted diagnostic instead of leaving provider_response at its
        # default empty object, which hides the response that caused the error.
        raw_body = getattr(response, 'text', '') or ''
        safe_response = {
            'raw_body': _safe_meta_log_value(
                raw_body, secrets=(access_token, app_secret),
                recipient_phone=phone, parameters=body_parameters,
                redact_message=True,
            )[:4000],
        }
    error = response_data.get('error') if isinstance(response_data, dict) else None
    if response.status_code >= 400 or error:
        if not isinstance(error, dict):
            error = {}
        meta_code = error.get('code')
        if shop and (str(meta_code) in {'10', '190'} or response.status_code in {401, 403}):
            mark_whatsapp_reauth_required(shop)
        log_secrets = (access_token, app_secret)
        meta_message = _safe_meta_log_value(
            error.get('message'), secrets=log_secrets, recipient_phone=phone,
            parameters=body_parameters, redact_message=True,
        )
        meta_type = _safe_meta_log_value(
            error.get('type'), secrets=log_secrets, recipient_phone=phone,
            parameters=body_parameters, redact_message=True,
        )
        meta_error_subcode = _safe_meta_log_value(
            error.get('error_subcode'), secrets=log_secrets, recipient_phone=phone,
            parameters=body_parameters, redact_message=True,
        )
        meta_fbtrace_id = _safe_meta_log_value(
            error.get('fbtrace_id'), secrets=log_secrets, recipient_phone=phone,
            parameters=body_parameters, redact_message=True,
        )
        code = 'RATE_LIMITED' if response.status_code == 429 else f'META_{meta_code}' if meta_code is not None else f'HTTP_{response.status_code}'
        detail = str(error.get('message') or 'Meta rejected the WhatsApp template request.')
        detail = _safe_response(detail, log_secrets)
        message = _mark_failed(
            message, code=code, detail=detail, provider_response=safe_response,
            http_status=response.status_code, meta_code=meta_code,
            retry_after=getattr(response, 'headers', {}).get('Retry-After'),
            meta_message=meta_message, meta_type=meta_type,
            meta_error_subcode=meta_error_subcode, meta_fbtrace_id=meta_fbtrace_id,
        )
        _finish_send_attempt(attempt, message=message, failed=True)
        raise WhatsAppSendError(code, detail, message)

    messages = response_data.get('messages') if isinstance(response_data, dict) else None
    provider_id = messages[0].get('id') if isinstance(messages, list) and messages and isinstance(messages[0], dict) else None
    if not isinstance(provider_id, str) or not provider_id or len(provider_id) > 255:
        message = _mark_failed(
            message, code='MALFORMED_RESPONSE',
            detail='Meta returned an invalid WhatsApp message response.', provider_response=safe_response,
            http_status=response.status_code,
        )
        _finish_send_attempt(attempt, message=message, failed=True)
        raise WhatsAppSendError('MALFORMED_RESPONSE', message.error_details, message)

    message = _persist_success(message, provider_id, safe_response)
    _finish_send_attempt(attempt, message=message)
    return WhatsAppSendResult(message=message, duplicate=False)


def queue_template_message(
    *, recipient, template_name, language, parameters=None, idempotency_key,
    customer=None, shop=None, bill=None, notification_type='',
):
    """Persist an outbound template without performing network I/O."""
    phone = _normalize_phone(recipient)
    _validate_template(template_name, language)
    body_parameters = _normalize_parameters(parameters)
    if not isinstance(idempotency_key, str) or not IDEMPOTENCY_PATTERN.fullmatch(idempotency_key):
        raise ValueError('A valid idempotency key is required for every WhatsApp send.')
    defaults = {
        'idempotency_key': idempotency_key,
        'shop': shop, 'customer': customer, 'bill': bill,
        'direction': WhatsAppMessage.Direction.OUTBOUND,
        'recipient_phone': phone,
        'message_type': 'TEMPLATE', 'notification_type': notification_type,
        'template_name': template_name, 'template_language': language,
        'template_parameters': body_parameters, 'status': WhatsAppMessage.Status.PENDING,
    }
    try:
        with transaction.atomic():
            with transaction.atomic():
                return WhatsAppMessage.objects.create(**defaults), True
    except IntegrityError:
        message = WhatsAppMessage.objects.filter(
            idempotency_key=idempotency_key,
        ).first()
        if message is None and bill is not None:
            message = WhatsAppMessage.objects.filter(
                bill=bill, notification_type=notification_type,
            ).first()
        if message is None:
            raise
        if not _same_request(
            message, phone=phone, template_name=template_name, language=language,
            parameters=body_parameters, customer=customer, shop=shop,
        ) or message.bill_id != getattr(bill, 'pk', None):
            raise WhatsAppIdempotencyConflict('This bill notification was already queued with different details.')
        return message, False


def dispatch_queued_template_message(message_id, *, already_claimed=False):
    """Send a previously committed outbox row using the regular safe sender."""
    message = WhatsAppMessage.objects.get(pk=message_id)
    return send_template_message(
        recipient=message.recipient_phone,
        template_name=message.template_name,
        language=message.template_language,
        parameters=message.template_parameters,
        idempotency_key=message.idempotency_key,
        customer=message.customer,
        shop=message.shop,
        bill=message.bill,
        notification_type=message.notification_type,
        _queued_message_id=message.pk,
        _already_claimed=already_claimed,
    )


def _send_bill_notification_after_commit(message_id):
    """Send a reserved bill outbox record without making the bill fail."""
    try:
        dispatch_queued_template_message(message_id, already_claimed=True)
    except WhatsAppSendError as error:
        # The sender has already persisted the attempt and its retry/manual
        # review state. Keep provider details and credentials out of logs.
        logger.warning(
            'Direct WhatsApp bill notification failed (message_id=%s, kind=%s)',
            message_id, error.code,
        )
    except Exception as error:
        # The database commit has already happened; unexpected delivery errors
        # must not turn the successful bill response into a server error.
        logger.error(
            'Direct WhatsApp bill notification failed unexpectedly '
            '(message_id=%s, error_type=%s)',
            message_id, type(error).__name__,
        )


def queue_bill_whatsapp_notification(*, bill):
    """Persist and schedule the opted-in customer's bill template after commit."""
    customer = bill.customer
    if not customer.whatsapp_consent or not customer.phone:
        return None

    try:
        phone = _normalize_phone(customer.phone)
    except ValueError:
        logger.info('WhatsApp bill notification skipped (reason=invalid_phone, bill_id=%s)', bill.pk)
        return None

    profile = getattr(customer.user, 'profile', None)
    language = 'hi' if profile and profile.preferred_language == 'hi' else 'en_US'
    customer_name = customer.user.get_full_name().strip() or customer.user.get_username()
    parameters = [customer_name, bill.shop.name, bill.bill_number, f'{bill.total_amount:.2f}']
    template_name = (getattr(settings, 'WHATSAPP_BILL_TEMPLATE_NAME', '') or '').strip()
    idempotency_key = f'bill:{bill.pk}:BILL_CREATED'

    if not template_name:
        defaults = {
            'shop': bill.shop, 'customer': customer, 'bill': bill,
            'direction': WhatsAppMessage.Direction.OUTBOUND,
            'recipient_phone': phone, 'message_type': 'TEMPLATE',
            'notification_type': 'BILL_CREATED', 'template_language': language,
            'template_parameters': parameters, 'status': WhatsAppMessage.Status.FAILED,
            'error_code': 'TEMPLATE_NOT_CONFIGURED',
            'error_details': 'WhatsApp bill template is not configured; no message was sent.',
        }
        try:
            with transaction.atomic():
                with transaction.atomic():
                    message = WhatsAppMessage.objects.create(idempotency_key=idempotency_key, **defaults)
                    created = True
        except IntegrityError:
            message = WhatsAppMessage.objects.filter(
                bill=bill, notification_type='BILL_CREATED',
            ).first()
            created = False
        if created:
            logger.warning('WhatsApp bill notification not sent (reason=template_not_configured, bill_id=%s)', bill.pk)
        return message

    message, created = queue_template_message(
        recipient=phone, template_name=template_name, language=language,
        parameters=parameters, idempotency_key=idempotency_key,
        customer=customer, shop=bill.shop, bill=bill,
        notification_type='BILL_CREATED',
    )
    if message.status == WhatsAppMessage.Status.PENDING:
        now = timezone.now()
        # Reserve the row before the transaction commits. This prevents a
        # polling worker from winning the claim before the request callback.
        claimed = WhatsAppMessage.objects.filter(
            pk=message.pk, status=WhatsAppMessage.Status.PENDING,
        ).update(
            status=WhatsAppMessage.Status.SENDING,
            status_updated_at=now,
            last_attempt_at=now,
        )
        if claimed:
            transaction.on_commit(
                lambda message_id=message.pk: _send_bill_notification_after_commit(message_id)
            )
            message.status = WhatsAppMessage.Status.SENDING
    return message
