"""Idempotent persistence and delivery-status handling for Meta webhooks."""

import hashlib
import json
import logging
from datetime import datetime, timezone as datetime_timezone

from django.db import transaction
from django.utils import timezone

from .models import WhatsAppMessage, WhatsAppWebhookEvent


logger = logging.getLogger(__name__)


SUPPORTED_STATUSES = {
    'sent': WhatsAppMessage.Status.SENT,
    'delivered': WhatsAppMessage.Status.DELIVERED,
    'read': WhatsAppMessage.Status.READ,
    'failed': WhatsAppMessage.Status.FAILED,
}
STATUS_ORDER = {
    WhatsAppMessage.Status.PENDING: 0,
    WhatsAppMessage.Status.SENDING: 0,
    WhatsAppMessage.Status.SENT: 1,
    WhatsAppMessage.Status.FAILED: 2,
    WhatsAppMessage.Status.DELIVERED: 3,
    WhatsAppMessage.Status.READ: 4,
}


def _event_key(event_type, provider_message_id, event_payload):
    canonical = json.dumps(event_payload, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
    material = f'{event_type}\0{provider_message_id}\0{canonical}'.encode('utf-8')
    return hashlib.sha256(material).hexdigest()


def _event_parts(payload):
    """Yield individual changes/messages/statuses so batched callbacks dedupe per event."""
    if not isinstance(payload, dict) or not isinstance(payload.get('entry'), list):
        yield 'unknown:payload', '', {'payload': payload}
        return

    yielded = False
    for entry in payload['entry']:
        if not isinstance(entry, dict):
            yield 'unknown:entry', '', {'entry': entry}
            yielded = True
            continue
        for change in entry.get('changes', []) if isinstance(entry.get('changes', []), list) else []:
            if not isinstance(change, dict):
                yield 'unknown:change', '', {'entry_id': entry.get('id'), 'change': change}
                yielded = True
                continue
            field = str(change.get('field') or 'unknown')[:40]
            value = change.get('value') if isinstance(change.get('value'), dict) else {}
            context = {'object': payload.get('object'), 'entry_id': entry.get('id'), 'field': field}
            items = []
            if field == 'messages':
                items.extend(('message', item) for item in value.get('messages', []) if isinstance(item, dict))
                items.extend(('status', item) for item in value.get('statuses', []) if isinstance(item, dict))
            if items:
                for kind, item in items:
                    event_payload = {**context, 'value': {'metadata': value.get('metadata')}, kind: item}
                    provider_id = str(item.get('id') or '') if kind == 'message' else str(item.get('id') or '')
                    event_type = f'{kind}:{str(item.get("status") or item.get("type") or "unknown")[:40]}'
                    yield event_type, provider_id, event_payload
                    yielded = True
            else:
                event_name = value.get('event') or field
                yield f'change:{str(event_name)[:60]}', '', {**context, 'value': value}
                yielded = True
    if not yielded:
        yield 'unknown:empty', '', {'payload': payload}


def _status_time(status_payload):
    try:
        raw_timestamp = status_payload.get('timestamp')
        if not isinstance(raw_timestamp, (str, int)) or not str(raw_timestamp).isdigit():
            return timezone.now()
        return datetime.fromtimestamp(int(raw_timestamp), tz=datetime_timezone.utc)
    except (OverflowError, OSError, ValueError):
        return timezone.now()


def _persist_status(provider_message_id, recipient_phone, status_payload):
    status = SUPPORTED_STATUSES.get(str(status_payload.get('status', '')).lower())
    if not provider_message_id or not status:
        return

    existing = WhatsAppMessage.objects.filter(provider_message_id=provider_message_id).first()
    if existing is None:
        # Do not emit provider IDs or recipient numbers: these can be sensitive
        # identifiers, and an early status webhook is a supported race.
        logger.info('WhatsApp status received before matching send metadata; preserving provider status.')
    message, _ = WhatsAppMessage.objects.select_for_update().get_or_create(
        provider_message_id=provider_message_id,
        defaults={
            'direction': WhatsAppMessage.Direction.OUTBOUND,
            'recipient_phone': recipient_phone[:32],
            'message_type': 'UNKNOWN',
            'status': status,
        },
    )
    event_time = _status_time(status_payload)
    if message.status_updated_at and event_time < message.status_updated_at:
        return
    # Read is terminal. Timestamp and ordering checks prevent old events from
    # moving a message backwards while allowing a later final delivery event.
    if message.status == WhatsAppMessage.Status.READ and status != WhatsAppMessage.Status.READ:
        return
    if STATUS_ORDER[status] < STATUS_ORDER[message.status]:
        return

    message.status = status
    message.status_updated_at = event_time
    if recipient_phone:
        message.recipient_phone = recipient_phone[:32]
    timestamp_field = {
        WhatsAppMessage.Status.SENT: 'sent_at',
        WhatsAppMessage.Status.DELIVERED: 'delivered_at',
        WhatsAppMessage.Status.READ: 'read_at',
        WhatsAppMessage.Status.FAILED: 'failed_at',
    }[status]
    setattr(message, timestamp_field, event_time)
    message.next_retry_at = None
    update_fields = {'status', 'status_updated_at', 'next_retry_at', 'updated_at', timestamp_field}
    errors = status_payload.get('errors')
    if status == WhatsAppMessage.Status.FAILED and isinstance(errors, list) and errors:
        error = errors[0] if isinstance(errors[0], dict) else {}
        message.error_code = str(error.get('code') or '')[:64]
        message.error_details = str(error.get('title') or error.get('message') or '')[:4000]
        update_fields.update(('error_code', 'error_details'))
    message.save(update_fields=update_fields)


@transaction.atomic
def persist_webhook_payload(payload):
    """Persist and apply all events in one signed webhook payload atomically."""
    now = timezone.now()
    created_count = 0
    for event_type, provider_id, event_payload in _event_parts(payload):
        key = _event_key(event_type, provider_id, event_payload)
        value = event_payload.get('value')
        metadata = value.get('metadata') if isinstance(value, dict) else None
        if not isinstance(metadata, dict):
            metadata = {}
        event, created = WhatsAppWebhookEvent.objects.get_or_create(
            event_key=key,
            defaults={
                'event_type': event_type,
                'provider_message_id': provider_id[:255],
                'phone_number_id': str(metadata.get('phone_number_id') or '')[:64],
                'payload': event_payload,
            },
        )
        if not created:
            continue
        created_count += 1
        if event_type.startswith('status:'):
            status_payload = event_payload.get('status') or {}
            metadata = event_payload.get('value', {}).get('metadata') or {}
            _persist_status(
                provider_id,
                str(status_payload.get('recipient_id') or '') or str(metadata.get('display_phone_number') or ''),
                status_payload,
            )
        event.processed = True
        event.processed_at = now
        event.save(update_fields=('processed', 'processed_at'))
    return created_count
