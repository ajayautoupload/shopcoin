"""Database-backed WhatsApp outbox claiming and processing."""

import logging
import os
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.db.models.functions import Coalesce
from django.utils import timezone

from .models import WhatsAppMessage, WhatsAppMessageAttempt, WhatsAppWorkerHeartbeat
from .whatsapp import WhatsAppSendError, dispatch_queued_template_message


logger = logging.getLogger(__name__)


def record_worker_heartbeat(*, now=None, start=False):
    """Persist liveness only when called by an actually running worker."""
    now = now or timezone.now()
    worker_id = f'whatsapp-outbox-{os.getpid()}'
    defaults = {'process_id': os.getpid(), 'heartbeat_at': now}
    if start:
        defaults.update(started_at=now, stopped_at=None)
    WhatsAppWorkerHeartbeat.objects.update_or_create(worker_id=worker_id, defaults=defaults)
    return now


def mark_worker_stopped(*, now=None):
    now = now or timezone.now()
    WhatsAppWorkerHeartbeat.objects.filter(worker_id=f'whatsapp-outbox-{os.getpid()}').update(
        heartbeat_at=now, stopped_at=now,
    )
    return now


def recover_stale_sending(*, now=None):
    """Recover unstarted leases; quarantine attempts with ambiguous outcomes."""
    now = now or timezone.now()
    stale_seconds = max(30, int(getattr(settings, 'WHATSAPP_STALE_SENDING_SECONDS', 300)))
    cutoff = now - timedelta(seconds=stale_seconds)
    stale = WhatsAppMessage.objects.filter(status=WhatsAppMessage.Status.SENDING).filter(
        Q(last_attempt_at__lt=cutoff) | Q(last_attempt_at__isnull=True, status_updated_at__lt=cutoff)
    )
    detail = (
        'The worker stopped during a send attempt. Meta may have accepted the message; '
        'automatic retry was suppressed to avoid duplicate delivery.'
    )
    with transaction.atomic():
        stale_ids = list(stale.values_list('pk', flat=True))
        if not stale_ids:
            return 0
        sending_attempt_ids = set(WhatsAppMessageAttempt.objects.filter(
            message_id__in=stale_ids,
            outcome=WhatsAppMessageAttempt.Outcome.SENDING,
        ).values_list('message_id', flat=True))
        unstarted_ids = set(stale_ids) - sending_attempt_ids
        recovered = 0
        if unstarted_ids:
            recovered += stale.filter(pk__in=unstarted_ids).update(
                status=WhatsAppMessage.Status.PENDING,
                status_updated_at=now,
                last_attempt_at=None,
                next_retry_at=None,
            )
        ambiguous_ids = stale_ids if not unstarted_ids else sending_attempt_ids
        updated = 0
        if ambiguous_ids:
            updated = stale.filter(pk__in=ambiguous_ids).update(
                status=WhatsAppMessage.Status.FAILED,
                failed_at=now,
                status_updated_at=now,
                next_retry_at=None,
                error_code='WORKER_INTERRUPTED_AMBIGUOUS',
                error_details=detail,
            )
            WhatsAppMessageAttempt.objects.filter(
                message_id__in=ambiguous_ids, outcome=WhatsAppMessageAttempt.Outcome.SENDING,
            ).update(
                outcome=WhatsAppMessageAttempt.Outcome.FAILED,
                error_code='WORKER_INTERRUPTED_AMBIGUOUS',
                error_details=detail, completed_at=now,
            )
        return recovered + updated


def claim_outbox_batch(*, batch_size=None, now=None):
    """Atomically claim a bounded batch, safe across independent worker processes."""
    now = now or timezone.now()
    batch_size = max(1, int(batch_size or getattr(settings, 'WHATSAPP_WORKER_BATCH_SIZE', 25)))
    ready = (
        Q(status=WhatsAppMessage.Status.PENDING)
        | Q(status=WhatsAppMessage.Status.FAILED, next_retry_at__lte=now)
    )
    with transaction.atomic():
        rows = list(
            WhatsAppMessage.objects.filter(
                ready,
                direction=WhatsAppMessage.Direction.OUTBOUND,
                message_type='TEMPLATE',
                template_name__gt='',
            ).order_by(Coalesce('next_retry_at', 'created_at'), 'created_at', 'pk').select_for_update(skip_locked=True)[:batch_size]
        )
        claimed_ids = []
        for message in rows:
            updated = WhatsAppMessage.objects.filter(
                pk=message.pk, status=message.status,
            ).update(
                status=WhatsAppMessage.Status.SENDING,
                status_updated_at=now,
                last_attempt_at=now,
                next_retry_at=None,
            )
            if updated:
                claimed_ids.append(message.pk)
    return claimed_ids


def release_unstarted_claims(message_ids):
    """Return messages not started during graceful shutdown to the ready queue."""
    if not message_ids:
        return 0
    now = timezone.now()
    return WhatsAppMessage.objects.filter(
        pk__in=message_ids, status=WhatsAppMessage.Status.SENDING,
    ).update(
        status=WhatsAppMessage.Status.PENDING,
        status_updated_at=now,
        last_attempt_at=None,
    )


def process_claimed_message(message_id):
    """Perform one claimed send; failures are persisted by the sender."""
    try:
        return dispatch_queued_template_message(message_id, already_claimed=True)
    except WhatsAppSendError as error:
        logger.warning('WhatsApp outbox attempt failed (message_id=%s, kind=%s)', message_id, error.code)
        return error.record
    except Exception:
        # Leave an unexpected interrupted attempt leased; stale recovery will
        # quarantine it as ambiguous rather than automatically risk a duplicate.
        logger.error('Unexpected WhatsApp worker error (message_id=%s); stale recovery will quarantine the attempt.', message_id)
        return None

