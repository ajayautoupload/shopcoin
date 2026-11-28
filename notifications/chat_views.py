import json
from datetime import timezone as dt_timezone

from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from accounts.decorators import customer_required, shopkeeper_required
from accounts.models import CustomerProfile
from shops.access import get_current_shopkeeper_shop
from .chat_services import connected_customers, conversation_for, send_message
from .models import ChatConversation, ChatMessage, InAppNotification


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


def _serialize_messages(queryset, user):
    result = []
    if hasattr(queryset, 'select_related'):
        queryset = queryset.select_related('sender').order_by('created_at', 'pk')
    for message in queryset:
        result.append({
            'id': message.pk, 'body': message.body, 'mine': message.sender_id == user.pk,
            'sender': message.sender.get_full_name() or message.sender.username,
            'created_at': timezone.localtime(message.created_at).strftime('%d %b %Y, %H:%M'),
        })
    return result


@customer_required
def customer_messages(request):
    customer, shop, conversation = _customer_conversation(request)
    messages = _serialize_messages(conversation.messages.all(), request.user) if conversation else []
    return render(request, 'messaging/chat.html', {
        'audience': 'customer', 'customer_profile': customer, 'shop': shop,
        'conversation': conversation, 'initial_messages': messages,
        'poll_url': '/customer/messages/poll/', 'send_url': '/customer/messages/send/',
        'read_url': '/customer/messages/read/',
    })


@shopkeeper_required
def shopkeeper_messages(request):
    shop = get_current_shopkeeper_shop(request.user)
    customers = connected_customers(shop) if shop else CustomerProfile.objects.none()
    selected = customers.first()
    if selected:
        return shopkeeper_chat(request, selected.pk)
    return render(request, 'messaging/chat.html', {'audience': 'shopkeeper', 'shop': shop, 'customers': customers, 'conversation': None, 'initial_messages': []})


@shopkeeper_required
def shopkeeper_chat(request, customer_id):
    shop, conversation = _shopkeeper_conversation(request, customer_id)
    customers = connected_customers(shop)
    messages = _serialize_messages(conversation.messages.all(), request.user)
    return render(request, 'messaging/chat.html', {
        'audience': 'shopkeeper', 'shop': shop, 'customers': customers,
        'selected_customer': conversation.customer, 'conversation': conversation,
        'initial_messages': messages,
        'poll_url': f'/shopkeeper/messages/poll/{customer_id}/',
        'send_url': f'/shopkeeper/messages/send/{customer_id}/',
        'read_url': f'/shopkeeper/messages/read/{customer_id}/',
    })


def _json_body(request):
    try:
        return json.loads(request.body or '{}')
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None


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
    ids = list(messages.values_list('pk', flat=True))
    if not ids:
        return
    now = timezone.now()
    messages.update(read_at=now)
    event_keys = [f'chat-message:{message_id}' for message_id in ids]
    InAppNotification.objects.filter(user=user, event_key__in=event_keys, read_at__isnull=True).update(read_at=now)


@customer_required
@require_POST
def customer_read(request):
    _, _, conversation = _customer_conversation(request)
    if conversation:
        return _mark_read(conversation, request)
    return JsonResponse({'ok': True})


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
        return JsonResponse({'error': '; '.join(error.messages)}, status=400)
    return JsonResponse({'message': _serialize_messages([message], request.user)[0], 'created': created}, status=201 if created else 200)


@customer_required
@require_POST
def customer_send(request):
    _, _, conversation = _customer_conversation(request)
    if not conversation:
        return JsonResponse({'error': 'Connect with a shop before sending a message.'}, status=400)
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
    customers = list(connected_customers(shop))
    if not customers:
        return JsonResponse({'error': 'There are no connected customers.'}, status=400)
    try:
        with transaction.atomic():
            ids = []
            for customer in customers:
                conversation = conversation_for(shop, customer)
                message, _ = send_message(conversation, request.user, data.get('body'), data.get('client_message_id'))
                ids.append(message.pk)
    except ValidationError as error:
        return JsonResponse({'error': '; '.join(error.messages)}, status=400)
    return JsonResponse({'sent_count': len(ids)}, status=201)
