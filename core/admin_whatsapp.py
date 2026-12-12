"""Superuser-only WhatsApp outbox monitoring and retry actions."""

from datetime import timedelta

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Count, Q
from django.http import HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.views.decorators.http import require_POST

from notifications.models import WhatsAppMessage, WhatsAppMessageAttempt, WhatsAppWebhookEvent, WhatsAppWorkerHeartbeat


SAFE_RETRY_CODES = {'CONNECT_TIMEOUT', 'RATE_LIMITED', 'HTTP_429'}


def _require_admin(request):
    if not request.user.is_superuser:
        raise PermissionDenied


def _manual_review_filter():
    return Q(status=WhatsAppMessage.Status.FAILED, next_retry_at__isnull=True)


def _summary(now=None):
    now = now or timezone.now()
    outbound = WhatsAppMessage.objects.filter(direction=WhatsAppMessage.Direction.OUTBOUND)
    rows = outbound.aggregate(
        total=Count('pk'),
        pending=Count('pk', filter=Q(status=WhatsAppMessage.Status.PENDING)),
        sending=Count('pk', filter=Q(status=WhatsAppMessage.Status.SENDING)),
        sent=Count('pk', filter=Q(status=WhatsAppMessage.Status.SENT)),
        delivered=Count('pk', filter=Q(status=WhatsAppMessage.Status.DELIVERED)),
        read=Count('pk', filter=Q(status=WhatsAppMessage.Status.READ)),
        failed=Count('pk', filter=Q(status=WhatsAppMessage.Status.FAILED)),
        manual_review=Count('pk', filter=_manual_review_filter()),
        today=Count('pk', filter=Q(created_at__date=timezone.localdate(now))),
    )
    heartbeats = WhatsAppWorkerHeartbeat.objects.order_by('-heartbeat_at')
    freshness_seconds = max(60, int(getattr(settings, 'WHATSAPP_WORKER_POLL_SECONDS', 5)) * 3 + 30)
    cutoff = now - timedelta(seconds=freshness_seconds)
    active_heartbeat = heartbeats.filter(stopped_at__isnull=True, heartbeat_at__gte=cutoff).first()
    worker_active = active_heartbeat is not None
    heartbeat = active_heartbeat or heartbeats.first()
    oldest = outbound.filter(status=WhatsAppMessage.Status.PENDING).order_by('created_at').values_list('created_at', flat=True).first()
    stuck_cutoff = now - timedelta(seconds=max(30, int(getattr(settings, 'WHATSAPP_STALE_SENDING_SECONDS', 300))))
    stuck_sending = outbound.filter(status=WhatsAppMessage.Status.SENDING).filter(
        Q(last_attempt_at__lt=stuck_cutoff) | Q(last_attempt_at__isnull=True, status_updated_at__lt=stuck_cutoff)
    ).count()
    return {
        **rows,
        'pending_queue': rows['pending'],
        'oldest_pending_at': oldest,
        'oldest_pending_age_seconds': max(0, int((now - oldest).total_seconds())) if oldest else None,
        'stuck_sending': stuck_sending,
        'worker_heartbeat': heartbeat,
        'worker_active': worker_active,
        'worker_freshness_seconds': freshness_seconds,
    }


@login_required(login_url='/admin/login/')
def whatsapp_message_list(request):
    _require_admin(request)
    queryset = WhatsAppMessage.objects.filter(direction=WhatsAppMessage.Direction.OUTBOUND).select_related(
        'customer__user', 'shop', 'bill',
    )
    valid_statuses = {value for value, _ in WhatsAppMessage.Status.choices}
    status = request.GET.get('status', '').upper().strip()
    if status and status not in valid_statuses:
        return HttpResponseBadRequest('Invalid status filter.')
    if status:
        queryset = queryset.filter(status=status)
    shop_id = request.GET.get('shop', '').strip()
    if shop_id:
        if not shop_id.isdecimal():
            return HttpResponseBadRequest('Invalid shop filter.')
        queryset = queryset.filter(shop_id=int(shop_id))
    start_raw, end_raw = request.GET.get('start', '').strip(), request.GET.get('end', '').strip()
    start, end = (parse_date(start_raw) if start_raw else None), (parse_date(end_raw) if end_raw else None)
    if (start_raw and not start) or (end_raw and not end) or (start and end and start > end):
        return HttpResponseBadRequest('Invalid date range.')
    if start:
        queryset = queryset.filter(created_at__date__gte=start)
    if end:
        queryset = queryset.filter(created_at__date__lte=end)
    message_type = request.GET.get('type', '').strip().upper()
    valid_types = set(WhatsAppMessage.objects.filter(
        direction=WhatsAppMessage.Direction.OUTBOUND,
    ).values_list('message_type', flat=True).distinct())
    if message_type and (len(message_type) > 32 or message_type not in valid_types):
        return HttpResponseBadRequest('Invalid message type filter.')
    if message_type:
        queryset = queryset.filter(message_type=message_type)
    for flag in ('failed', 'manual_review'):
        if request.GET.get(flag, '') not in ('', '0', '1'):
            return HttpResponseBadRequest(f'Invalid {flag} filter.')
    if request.GET.get('failed') == '1':
        queryset = queryset.filter(status=WhatsAppMessage.Status.FAILED)
    if request.GET.get('manual_review') == '1':
        queryset = queryset.filter(_manual_review_filter())
    search = request.GET.get('q', '').strip()[:100]
    if search:
        queryset = queryset.filter(
            Q(customer__user__first_name__icontains=search)
            | Q(customer__user__last_name__icontains=search)
            | Q(recipient_phone__icontains=search)
            | Q(shop__name__icontains=search)
            | Q(bill__bill_number__icontains=search)
            | Q(template_name__icontains=search)
        )
    from django.core.paginator import Paginator
    paginator = Paginator(queryset.order_by('-created_at', '-pk'), 25)
    page = paginator.get_page(request.GET.get('page'))
    from shops.models import Shop
    context = {
        'summary': _summary(), 'page_obj': page, 'shops': Shop.objects.order_by('name'),
        'filters': request.GET, 'search': search,
        'statuses': WhatsAppMessage.Status.choices,
        'message_types': sorted((value, value.replace('_', ' ').title()) for value in valid_types),
        'message_rows': [(message, _mask_phone(message.recipient_phone), _sanitized(message.error_details)) for message in page.object_list],
    }
    return render(request, 'admin/whatsapp_messages.html', context)


def _sanitized(value):
    """Remove credentials and unnecessary phone fields recursively."""
    sensitive = ('token', 'secret', 'authorization', 'password', 'credential', 'phone', 'recipient_id')
    if isinstance(value, dict):
        return {
            str(key): ('[redacted]' if any(term in str(key).lower() for term in sensitive) else _sanitized(item))
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_sanitized(item) for item in value]
    if isinstance(value, str):
        for secret in (getattr(settings, 'WHATSAPP_ACCESS_TOKEN', ''), getattr(settings, 'META_APP_SECRET', ''), getattr(settings, 'WHATSAPP_VERIFY_TOKEN', '')):
            if secret:
                value = value.replace(secret, '[redacted]')
    return value


@login_required(login_url='/admin/login/')
def whatsapp_message_detail(request, message_id):
    _require_admin(request)
    message = get_object_or_404(
        WhatsAppMessage.objects.select_related('customer__user', 'shop', 'bill'),
        pk=message_id, direction=WhatsAppMessage.Direction.OUTBOUND,
    )
    webhook_events = WhatsAppWebhookEvent.objects.filter(provider_message_id=message.provider_message_id).order_by('-received_at') if message.provider_message_id else WhatsAppWebhookEvent.objects.none()
    attempts = message.attempts.select_related('initiated_by').all()
    return render(request, 'admin/whatsapp_message_detail.html', {
        'message': message, 'masked_phone': _mask_phone(message.recipient_phone),
        'parameters': _sanitized(message.template_parameters),
        'provider_response': _sanitized(message.provider_response),
        'error_details': _sanitized(message.error_details),
        'webhook_events': [
            {'event': event, 'payload': _sanitized(event.payload)} for event in webhook_events
        ],
        'attempts': attempts,
        'can_retry': _can_retry(message),
        'max_retries': max(0, int(getattr(settings, 'WHATSAPP_MAX_RETRIES', 5))),
    })


def _mask_phone(phone):
    digits = ''.join(character for character in phone if character.isdigit())
    if len(digits) <= 4:
        return '••••' if digits else '—'
    return f'{digits[:2]}••••{digits[-2:]}'


def _can_retry(message):
    max_retries = max(0, int(getattr(settings, 'WHATSAPP_MAX_RETRIES', 5)))
    code = (message.error_code or '').upper()
    retryable = code in SAFE_RETRY_CODES or code.startswith('HTTP_5') or code in {
        # Code 10 (Paid Message Account access) is permanent for automatic
        # retries, but an administrator may queue one manual retry after the
        # Meta asset permissions have been corrected.
        'META_10',
        'META_2', 'META_4', 'META_80007', 'META_130429', 'META_131000',
        'META_131016', 'META_131056', 'META_131057', 'META_133004',
    }
    already_queued = message.attempts.filter(
        trigger=WhatsAppMessageAttempt.Trigger.ADMIN_RETRY,
        outcome=WhatsAppMessageAttempt.Outcome.QUEUED,
    ).exists()
    retry_time = timezone.now()
    return (
        message.status == WhatsAppMessage.Status.FAILED
        and message.retry_count < max_retries
        and message.provider_message_id in ('', None)
        and retryable
        and not already_queued
        and not (message.next_retry_at and message.next_retry_at <= retry_time)
    )


@login_required(login_url='/admin/login/')
@require_POST
def whatsapp_manual_retry(request, message_id):
    _require_admin(request)
    if request.POST.get('confirm_retry') != 'yes':
        return HttpResponseBadRequest('Confirm the retry request first.')
    with transaction.atomic():
        message = get_object_or_404(WhatsAppMessage.objects.select_for_update(), pk=message_id, direction=WhatsAppMessage.Direction.OUTBOUND)
        if not _can_retry(message):
            return HttpResponseBadRequest('This message is not eligible for a manual retry.')
        from django.db.models import Max
        next_number = (message.attempts.aggregate(value=Max('attempt_number'))['value'] or 0) + 1
        now = timezone.now()
        WhatsAppMessageAttempt.objects.create(
            message=message, attempt_number=next_number,
            trigger=WhatsAppMessageAttempt.Trigger.ADMIN_RETRY,
            outcome=WhatsAppMessageAttempt.Outcome.QUEUED,
            initiated_by=request.user, started_at=now,
        )
        message.next_retry_at = now
        message.save(update_fields=('next_retry_at', 'updated_at'))
    return redirect('admin_whatsapp_detail', message_id=message_id)
