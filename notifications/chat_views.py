import json

from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Count, F, OuterRef, Q, Subquery
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from accounts.decorators import customer_required, shopkeeper_required
from accounts.models import CustomerProfile, UserProfile
from shops.access import get_current_shopkeeper_shop
from transactions.models import Bill
from .chat_services import connected_customers, conversation_for, send_bill_message, send_broadcast, send_message
from .models import ChatBroadcast, ChatConversation, ChatMessage, InAppNotification


def _shopkeeper_conversation(request, customer_id):
    shop = get_current_shopkeeper_shop(request.user)
    if not shop:
        raise Http404
    customer = get_object_or_404(connected_customers(shop), pk=customer_id)
    return shop, conversation_for(shop, customer)


def _customer_conversation(request):
    customer = request.user.customer_profile
    shop = customer.connected_shop
    if not shop or customer.is_deleted:
        return customer, None, None
    return customer, shop, conversation_for(shop, customer)


def _customer_conversation_by_id(request, conversation_id):
    customer = request.user.customer_profile
    if customer.is_deleted:
        raise Http404
    conversation = get_object_or_404(
        ChatConversation.objects.select_related('shop', 'customer__user'),
        pk=conversation_id, customer=customer,
    )
    return customer, conversation.shop, conversation


def _contact_rows(customers, shop, user):
    rows = []
    latest = ChatMessage.objects.filter(conversation_id=OuterRef('pk')).order_by('-created_at', '-pk')
    conversations = ChatConversation.objects.filter(shop=shop, customer__in=customers).select_related('customer__user').annotate(
        unread_count=Count('messages', filter=Q(messages__recipient=user, messages__read_at__isnull=True), distinct=True),
        last_message_id=Subquery(latest.values('pk')[:1]),
        last_message_body=Subquery(latest.values('body')[:1]),
        last_message_type=Subquery(latest.values('message_type')[:1]),
        last_message_bill_number=Subquery(latest.values('bill__bill_number')[:1]),
        last_message_created_at=Subquery(latest.values('created_at')[:1]),
    )
    by_customer = {item.customer_id: item for item in conversations}
    for customer in customers:
        conversation = by_customer.get(customer.pk)
        last_message = None
        if conversation and conversation.last_message_id:
            last_message = {
                'body': conversation.last_message_body, 'message_type': conversation.last_message_type,
                'bill': {'bill_number': conversation.last_message_bill_number},
                'created_at': conversation.last_message_created_at,
            }
        full_name = customer.user.get_full_name().strip()
        rows.append({
            'customer': customer, 'conversation': conversation, 'last_message': last_message,
            'unread_count': conversation.unread_count if conversation else 0,
            'display_name': full_name if customer.privacy_show_name and full_name else 'Customer',
        })
    return rows


def _annotate_customer_conversations(queryset, user):
    latest = ChatMessage.objects.filter(conversation_id=OuterRef('pk')).order_by('-created_at', '-pk')
    return queryset.annotate(
        unread_count=Count('messages', filter=Q(messages__recipient=user, messages__read_at__isnull=True), distinct=True),
        last_message_id=Subquery(latest.values('pk')[:1]),
        last_message_body=Subquery(latest.values('body')[:1]),
        last_message_type=Subquery(latest.values('message_type')[:1]),
    )


def _outstanding_customer_ids(shop):
    if not shop:
        return set()
    from transactions.models import Credit
    return set(Credit.objects.filter(
        shop=shop, status__in=(Credit.Status.UNPAID, Credit.Status.PARTIAL),
        original_amount__gt=F('paid_amount'), customer__connected_shop=shop,
        customer__is_deleted=False,
    ).values_list('customer_id', flat=True).distinct())


def _serialize_messages(queryset, user):
    result = []
    try:
        language = user.profile.preferred_language
    except (AttributeError, UserProfile.DoesNotExist):
        language = 'en'
    if hasattr(queryset, 'select_related'):
        queryset = queryset.select_related('sender').order_by('created_at', 'pk')
    for message in queryset:
        item = {
            'id': message.pk, 'body': message.body, 'mine': message.sender_id == user.pk,
            'type': message.message_type, 'read': bool(message.read_at),
            'sender': message.sender.get_full_name() or message.sender.username,
            'created_at': timezone.localtime(message.created_at).strftime('%d %b %Y, %H:%M'),
        }
        if message.bill_id:
            bill = message.bill
            is_customer = hasattr(user, 'customer_profile')
            item['bill'] = {
                'number': bill.bill_number, 'shop': bill.shop.name,
                'date': timezone.localtime(bill.issued_at).strftime('%d %b %Y, %H:%M'),
                'total': str(bill.total_amount), 'paid': str(bill.paid_amount),
                'remaining': str(bill.remaining_amount), 'status': _bill_status(bill, language),
                'url': reverse('customers:bill_detail' if is_customer else 'shops:bill_detail', args=(bill.pk,)),
            }
        result.append(item)
    return result


def _bill_status(bill, language):
    if language != 'hi':
        return bill.get_status_display()
    return {
        'COMPLETED': 'पूरा हुआ', 'PENDING_REDEMPTION': 'कॉइन प्रक्रिया लंबित',
        'CANCELLED': 'रद्द', 'REFUNDED': 'रिफंड किया गया',
    }.get(bill.status, bill.get_status_display())


def _validation_error(request, error):
    message = '; '.join(error.messages)
    if getattr(request, 'LANGUAGE_CODE', 'en') != 'hi':
        return message
    translations = {
        'Message cannot be empty.': 'संदेश खाली नहीं हो सकता।',
        'Message must be 2,000 characters or fewer.': 'संदेश 2,000 अक्षरों से अधिक नहीं हो सकता।',
        'Message must contain 1 to 2,000 characters.': 'संदेश 1 से 2,000 अक्षरों का होना चाहिए।',
        'Invalid message reference.': 'संदेश संदर्भ मान्य नहीं है।',
        'Invalid broadcast reference.': 'ब्रॉडकास्ट संदर्भ मान्य नहीं है।',
        'This message reference was already used.': 'यह संदेश संदर्भ पहले इस्तेमाल हो चुका है।',
        'This broadcast reference was already used.': 'यह ब्रॉडकास्ट संदर्भ पहले इस्तेमाल हो चुका है।',
        'This customer is not connected to this shop.': 'यह ग्राहक इस दुकान से जुड़ा नहीं है।',
        'This bill does not belong to this conversation.': 'यह बिल इस बातचीत का हिस्सा नहीं है।',
    }
    return translations.get(message, 'अनुरोध पूरा नहीं हो सका। कृपया विवरण जाँचें और फिर प्रयास करें।')


@customer_required
def customer_messages(request):
    customer, shop, conversation = _customer_conversation(request)
    conversations = list(_annotate_customer_conversations(
        ChatConversation.objects.filter(customer=customer).select_related('shop'), request.user,
    ))
    requested = request.GET.get('conversation')
    if requested:
        try:
            customer, shop, conversation = _customer_conversation_by_id(request, int(requested))
        except (ValueError, Http404):
            conversation, shop = None, None
    messages = _serialize_messages(conversation.messages.select_related('bill__shop'), request.user) if conversation else []
    return render(request, 'messaging/chat.html', {
        'audience': 'customer', 'customer_profile': customer, 'shop': shop,
        'conversation': conversation, 'conversations': conversations, 'initial_messages': messages,
        'poll_url': reverse('messaging:customer_conversation_poll', args=(conversation.pk,)) if conversation else '',
        'send_url': reverse('messaging:customer_conversation_send', args=(conversation.pk,)) if conversation else '',
        'read_url': reverse('messaging:customer_conversation_read', args=(conversation.pk,)) if conversation else '',
        'ws_conversation_id': conversation.pk if conversation else '',
    })


@shopkeeper_required
def shopkeeper_messages(request):
    shop = get_current_shopkeeper_shop(request.user)
    customers = connected_customers(shop) if shop else CustomerProfile.objects.none()
    outstanding_customer_ids = _outstanding_customer_ids(shop)
    query = request.GET.get('q', '').strip()[:80]
    if query:
        customers = customers.filter(Q(user__first_name__icontains=query) | Q(user__last_name__icontains=query) | Q(phone__icontains=query))
    return render(request, 'messaging/chat.html', {
        'audience': 'shopkeeper', 'shop': shop, 'customers': customers,
        'contacts': _contact_rows(customers, shop, request.user) if shop else [],
        'conversation': None, 'initial_messages': [],
        'broadcasts': ChatBroadcast.objects.filter(shop=shop)[:20] if shop else [],
        'outstanding_customer_ids': outstanding_customer_ids,
    })


@shopkeeper_required
def shopkeeper_chat(request, customer_id):
    shop, conversation = _shopkeeper_conversation(request, customer_id)
    customers = connected_customers(shop)
    query = request.GET.get('q', '').strip()[:80]
    if query:
        customers = customers.filter(Q(user__first_name__icontains=query) | Q(user__last_name__icontains=query) | Q(phone__icontains=query))
    share_bill = None
    if request.GET.get('share_bill'):
        try:
            share_bill = Bill.objects.get(pk=int(request.GET['share_bill']), shop=shop, customer=conversation.customer)
        except (ValueError, Bill.DoesNotExist):
            raise Http404
    messages = _serialize_messages(conversation.messages.select_related('bill__shop'), request.user)
    return render(request, 'messaging/chat.html', {
        'audience': 'shopkeeper', 'shop': shop, 'customers': customers,
        'contacts': _contact_rows(customers, shop, request.user),
        'selected_customer': conversation.customer, 'conversation': conversation,
        'selected_customer_display_name': (
            conversation.customer.user.get_full_name().strip()
            if conversation.customer.privacy_show_name and conversation.customer.user.get_full_name().strip()
            else 'Customer'
        ),
        'initial_messages': messages,
        'poll_url': reverse('messaging:shopkeeper_poll', args=(customer_id,)),
        'send_url': reverse('messaging:shopkeeper_send', args=(customer_id,)),
        'read_url': reverse('messaging:shopkeeper_read', args=(customer_id,)),
        'bill_send_url': reverse('messaging:shopkeeper_bill_send', args=(customer_id,)),
        'share_bill': share_bill, 'ws_conversation_id': conversation.pk,
        'broadcasts': ChatBroadcast.objects.filter(shop=shop)[:20],
        'outstanding_customer_ids': _outstanding_customer_ids(shop),
    })


def _json_body(request):
    try:
        return json.loads(request.body or '{}')
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None


@login_required
@require_GET
def chat_unread(request):
    return JsonResponse({'unread': ChatMessage.objects.filter(recipient=request.user, read_at__isnull=True).count()})


def _messages_since(conversation, request):
    try:
        after = max(0, int(request.GET.get('after', 0)))
    except (ValueError, TypeError):
        return JsonResponse({'error': 'Invalid message cursor.'}, status=400)
    new_messages = conversation.messages.filter(pk__gt=after)
    payload = _serialize_messages(new_messages, request.user)
    incoming = conversation.messages.filter(recipient=request.user, read_at__isnull=True)
    _mark_messages_and_notifications_read(incoming, request.user)
    return JsonResponse({'messages': payload, 'unread': ChatMessage.objects.filter(recipient=request.user, read_at__isnull=True).count()})


@customer_required
@require_GET
def customer_poll(request):
    _, _, conversation = _customer_conversation(request)
    if not conversation:
        return JsonResponse({'messages': [], 'unread': 0})
    return _messages_since(conversation, request)


@customer_required
@require_GET
def customer_conversation_poll(request, conversation_id):
    _, _, conversation = _customer_conversation_by_id(request, conversation_id)
    return _messages_since(conversation, request)


@shopkeeper_required
@require_GET
def shopkeeper_poll(request, customer_id):
    _, conversation = _shopkeeper_conversation(request, customer_id)
    return _messages_since(conversation, request)


def _mark_read(conversation, request):
    incoming = conversation.messages.filter(recipient=request.user, read_at__isnull=True)
    _mark_messages_and_notifications_read(incoming, request.user)
    return JsonResponse({'ok': True, 'unread': ChatMessage.objects.filter(recipient=request.user, read_at__isnull=True).count()})


def _mark_messages_and_notifications_read(messages, user):
    rows = list(messages.values_list('pk', 'conversation_id', 'sender_id'))
    if not rows:
        return
    now = timezone.now()
    ids = [row[0] for row in rows]
    messages.update(read_at=now)
    event_keys = [f'chat-message:{message_id}' for message_id in ids]
    InAppNotification.objects.filter(user=user, event_key__in=event_keys, read_at__isnull=True).update(read_at=now)
    grouped = {}
    for _, conversation_id, sender_id in rows:
        grouped.setdefault(conversation_id, set()).add(sender_id)

    def publish_receipts():
        try:
            from asgiref.sync import async_to_sync
            from channels.layers import get_channel_layer
            layer = get_channel_layer()
            if layer:
                for conversation_id, sender_ids in grouped.items():
                    async_to_sync(layer.group_send)(
                        f'shopcoin_conversation_{conversation_id}',
                        {'type': 'chat.read', 'message_ids': ids, 'reader_id': user.pk, 'sender_ids': list(sender_ids)},
                    )
        except Exception:
            import logging
            logging.getLogger(__name__).exception('Unable to publish chat read receipt.')

    transaction.on_commit(publish_receipts)


@customer_required
@require_POST
def customer_read(request):
    _, _, conversation = _customer_conversation(request)
    if conversation:
        return _mark_read(conversation, request)
    return JsonResponse({'ok': True})


@customer_required
@require_POST
def customer_conversation_read(request, conversation_id):
    _, _, conversation = _customer_conversation_by_id(request, conversation_id)
    return _mark_read(conversation, request)


@shopkeeper_required
@require_POST
def shopkeeper_read(request, customer_id):
    _, conversation = _shopkeeper_conversation(request, customer_id)
    return _mark_read(conversation, request)


def _send(request, conversation):
    data = _json_body(request)
    if data is None:
        return JsonResponse({'error': 'Invalid request.'}, status=400)
    try:
        message, created = send_message(conversation, request.user, data.get('body'), data.get('client_message_id'))
    except ValidationError as error:
        return JsonResponse({'error': _validation_error(request, error)}, status=400)
    return JsonResponse({'message': _serialize_messages([message], request.user)[0], 'created': created}, status=201 if created else 200)


@customer_required
@require_POST
def customer_send(request):
    _, _, conversation = _customer_conversation(request)
    if not conversation:
        return JsonResponse({'error': 'Connect with a shop before sending a message.'}, status=400)
    return _send(request, conversation)


@customer_required
@require_POST
def customer_conversation_send(request, conversation_id):
    _, _, conversation = _customer_conversation_by_id(request, conversation_id)
    return _send(request, conversation)


@shopkeeper_required
@require_POST
def shopkeeper_send(request, customer_id):
    _, conversation = _shopkeeper_conversation(request, customer_id)
    return _send(request, conversation)


@shopkeeper_required
@require_POST
def shopkeeper_broadcast(request):
    data = _json_body(request)
    if data is None:
        return JsonResponse({'error': 'Invalid request.'}, status=400)
    shop = get_current_shopkeeper_shop(request.user)
    if not shop:
        return JsonResponse({'error': 'Create a shop before sending messages.'}, status=400)
    recipients = data.get('customer_ids')
    if recipients is not None and not isinstance(recipients, list):
        return JsonResponse({'error': 'Invalid customer selection.'}, status=400)
    try:
        broadcast, created = send_broadcast(
            shop, request.user, data.get('body'), data.get('client_message_id'), recipients,
            audience=data.get('audience', 'all'), message_mode=data.get('message_mode', 'custom'),
        )
    except ValidationError as error:
        return JsonResponse({'error': _validation_error(request, error)}, status=400)
    return JsonResponse({
        'broadcast_id': broadcast.pk, 'recipient_count': broadcast.recipient_count,
        'sent_count': broadcast.sent_count, 'failed_count': broadcast.failed_count,
        'created': created,
    }, status=201 if created else 200)


@shopkeeper_required
@require_POST
def shopkeeper_bill_send(request, customer_id):
    shop, conversation = _shopkeeper_conversation(request, customer_id)
    data = _json_body(request)
    if data is None:
        return JsonResponse({'error': 'Invalid request.'}, status=400)
    bill = get_object_or_404(Bill, pk=data.get('bill_id'), shop=shop, customer=conversation.customer)
    try:
        message, created = send_bill_message(
            conversation, request.user, bill, data.get('client_message_id'),
        )
    except ValidationError as error:
        return JsonResponse({'error': _validation_error(request, error)}, status=400)
    payload = _serialize_messages([message], request.user)[0]
    return JsonResponse({'message': payload, 'created': created}, status=201 if created else 200)
