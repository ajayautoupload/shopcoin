from decimal import Decimal
from concurrent.futures import ThreadPoolExecutor
from uuid import UUID, uuid4

from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.urls import reverse

from accounts.models import CustomerProfile
from .models import ChatBroadcast, ChatConversation, ChatMessage, InAppNotification

_PUSH_EXECUTOR = ThreadPoolExecutor(max_workers=4, thread_name_prefix='shopcoin-push')


def _deliver_web_push(**kwargs):
    from django.db import close_old_connections
    from .push import send_web_push
    close_old_connections()
    try:
        return send_web_push(**kwargs)
    finally:
        close_old_connections()


def conversation_for(shop, customer):
    if customer.connected_shop_id != shop.pk or customer.is_deleted:
        raise ValidationError('This customer is not connected to this shop.')
    conversation, _ = ChatConversation.objects.get_or_create(shop=shop, customer=customer)
    return conversation


@transaction.atomic
def send_message(conversation, sender, body, client_message_id):
    body = (body or '').strip()
    if not body:
        raise ValidationError('Message cannot be empty.')
    if len(body) > 2000:
        raise ValidationError('Message must be 2,000 characters or fewer.')
    customer_user_id = conversation.customer.user_id
    shopkeeper_user_id = conversation.shop.owner_id
    if sender.pk == customer_user_id:
        recipient_id = shopkeeper_user_id
    elif sender.pk == shopkeeper_user_id:
        recipient_id = customer_user_id
    else:
        raise ValidationError('You are not a participant in this conversation.')
    try:
        client_message_id = UUID(str(client_message_id))
    except (ValueError, TypeError, AttributeError):
        raise ValidationError('Invalid message reference.')
    message, created = ChatMessage.objects.get_or_create(
        conversation=conversation,
        client_message_id=client_message_id,
        defaults={'sender': sender, 'recipient_id': recipient_id, 'body': body},
    )
    if message.sender_id != sender.pk or message.recipient_id != recipient_id or message.body != body:
        raise ValidationError('This message reference was already used.')
    if created:
        conversation.save(update_fields=('updated_at',))
        _notify_message(message)
        _publish_after_commit(message)
    return message, created


@transaction.atomic
def send_bill_message(conversation, sender, bill, client_message_id):
    if sender.pk != conversation.shop.owner_id:
        raise ValidationError('Only this shopkeeper can share a bill in this conversation.')
    if bill.shop_id != conversation.shop_id or bill.customer_id != conversation.customer_id:
        raise ValidationError('This bill does not belong to this conversation.')
    try:
        client_message_id = UUID(str(client_message_id))
    except (ValueError, TypeError, AttributeError):
        raise ValidationError('Invalid message reference.')
    message, created = ChatMessage.objects.get_or_create(
        conversation=conversation,
        client_message_id=client_message_id,
        defaults={
            'sender': sender, 'recipient_id': conversation.customer.user_id, 'body': '',
            'message_type': ChatMessage.MessageType.BILL, 'bill': bill,
        },
    )
    if (message.sender_id != sender.pk or message.recipient_id != conversation.customer.user_id
            or message.message_type != ChatMessage.MessageType.BILL or message.bill_id != bill.pk):
        raise ValidationError('This message reference was already used.')
    if created:
        conversation.save(update_fields=('updated_at',))
        _notify_message(message)
        _publish_after_commit(message)
    return message, created


@transaction.atomic
def send_broadcast(shop, sender, body, client_broadcast_id, customer_ids=None, audience='all', message_mode='custom'):
    body = (body or '').strip()
    if sender.pk != shop.owner_id:
        raise ValidationError('Only this shopkeeper can send a broadcast.')
    if message_mode not in {'custom', 'auto'}:
        raise ValidationError('Invalid message type.')
    if message_mode == 'custom' and (not body or len(body) > 2000):
        raise ValidationError('Message must contain 1 to 2,000 characters.')
    if message_mode == 'auto':
        if audience == 'outstanding':
            body = '[Automatic private Udhar reminder]'
        else:
            body = '[Automatic shop message]'
    try:
        request_id = UUID(str(client_broadcast_id))
    except (ValueError, TypeError, AttributeError):
        raise ValidationError('Invalid broadcast reference.')
    if audience not in {'all', 'selected', 'outstanding'}:
        raise ValidationError('Invalid broadcast audience.')
    recipients = connected_customers(shop)
    outstanding_by_customer = {}
    if audience == 'outstanding':
        from transactions.models import Credit
        open_credits = Credit.objects.filter(
            shop=shop, status__in=(Credit.Status.UNPAID, Credit.Status.PARTIAL),
            original_amount__gt=models.F('paid_amount'), customer__connected_shop=shop,
            customer__is_deleted=False,
        ).select_related('bill').order_by('customer_id', 'created_at')
        for credit in open_credits:
            remaining = credit.remaining_amount
            entry = outstanding_by_customer.setdefault(credit.customer_id, {'total': Decimal('0.00'), 'bills': []})
            entry['total'] += remaining
            bill_label = credit.bill.bill_number if credit.bill_id else (credit.description or 'Udhar')
            entry['bills'].append(f'{bill_label}: ₹{remaining:.2f}')
        recipients = recipients.filter(pk__in=outstanding_by_customer)
    if customer_ids is not None:
        recipient_ids = set()
        try:
            recipient_ids = {int(pk) for pk in customer_ids}
        except (TypeError, ValueError):
            raise ValidationError('Invalid customer selection.')
        allowed_ids = set(recipients.filter(pk__in=recipient_ids).values_list('pk', flat=True))
        if allowed_ids != recipient_ids:
            raise ValidationError('One or more selected customers are not connected to this shop.')
        if audience == 'selected' and not recipient_ids:
            raise ValidationError('Select at least one customer for a selected-customer message.')
        recipients = recipients.filter(pk__in=recipient_ids)
    elif audience == 'selected':
        raise ValidationError('Select at least one customer for a selected-customer message.')
    recipient_list = list(recipients)
    if not recipient_list:
        raise ValidationError('There are no eligible connected customers for this broadcast.')
    broadcast, created = ChatBroadcast.objects.get_or_create(
        shop=shop, client_broadcast_id=request_id,
        defaults={'sender': sender, 'body': body, 'recipient_count': len(recipient_list)},
    )
    if broadcast.sender_id != sender.pk or broadcast.body != body:
        raise ValidationError('This broadcast reference was already used.')
    if not created:
        return broadcast, False
    sent = 0
    for customer in recipient_list:
        conversation = conversation_for(shop, customer)
        customer_body = body
        if message_mode == 'auto':
            hindi = getattr(getattr(customer.user, 'profile', None), 'preferred_language', 'en') == 'hi'
            customer_name = customer.user.first_name.strip() or ('ग्राहक' if hindi else 'there')
            if audience == 'outstanding':
                due = outstanding_by_customer[customer.pk]
                if hindi:
                    customer_body = f'नमस्ते {customer_name} जी, आपकी दुकान {shop.name} पर कुल ₹{due["total"]:.2f} का उधार बाकी है। कृपया सुविधानुसार भुगतान करें।'
                else:
                    customer_body = f'Hello {customer_name}, you have ₹{due["total"]:.2f} outstanding at {shop.name}. Please pay when convenient.'
            elif hindi:
                customer_body = f'{shop.name} की ओर से नमस्ते {customer_name} जी। हमसे जुड़े रहने के लिए धन्यवाद।'
            else:
                customer_body = f'Hello {customer_name}, a message from {shop.name}. Thank you for staying connected with us.'
        elif audience == 'outstanding':
            due = outstanding_by_customer[customer.pk]
            hindi = getattr(getattr(customer.user, 'profile', None), 'preferred_language', 'en') == 'hi'
            due_details = '\n'.join(f'• {line}' for line in due['bills'])
            label = 'आपका बाकी उधार' if hindi else 'Your outstanding Udhar'
            suffix = f"\n\n{label}: ₹{due['total']:.2f}\n{due_details}"
            customer_body = body[:max(0, 2000 - len(suffix))] + suffix
        message, _ = send_message(conversation, sender, customer_body, uuid4())
        message.broadcast = broadcast
        message.save(update_fields=('broadcast',))
        sent += 1
    broadcast.sent_count = sent
    broadcast.failed_count = max(0, broadcast.recipient_count - sent)
    broadcast.save(update_fields=('sent_count', 'failed_count'))
    return broadcast, True


def _publish_after_commit(message):
    message_id = message.pk

    def publish():
        try:
            from asgiref.sync import async_to_sync
            from channels.layers import get_channel_layer
            layer = get_channel_layer()
            if layer is None:
                return
            payload = {'event': 'message', 'message_id': message_id}
            async_to_sync(layer.group_send)(f'shopcoin_conversation_{message.conversation_id}', {'type': 'chat.event', **payload})
            async_to_sync(layer.group_send)(f'shopcoin_user_{message.recipient_id}', {'type': 'user.event', **payload})
        except Exception:
            # The message is durable and HTTP polling is the delivery fallback.
            import logging
            logging.getLogger(__name__).exception('Unable to publish chat event to channel layer.')

    transaction.on_commit(publish)


def _notify_message(message):
    recipient = message.recipient
    language = getattr(getattr(recipient, 'profile', None), 'preferred_language', 'en')
    is_customer = hasattr(recipient, 'customer_profile')
    if is_customer and not recipient.customer_profile.notifications_enabled:
        return
    if message.sender_id == message.conversation.shop.owner_id:
        title = 'दुकानदार का नया संदेश' if language == 'hi' else 'New message from your shop'
        sender_label = message.conversation.shop.name
        url = reverse('messaging:customer_messages')
    else:
        title = 'ग्राहक का नया संदेश' if language == 'hi' else 'New customer message'
        profile = message.conversation.customer
        sender_label = profile.user.get_full_name() or profile.phone or 'Customer'
        url = reverse('messaging:shopkeeper_chat', args=(profile.pk,))
    snippet = message.body[:240]
    if message.message_type == ChatMessage.MessageType.BILL and message.bill_id:
        snippet = f'Bill {message.bill.bill_number} · ₹{message.bill.total_amount}'
    text = f'{sender_label}: {snippet}'
    notification, created = InAppNotification.objects.get_or_create(
        event_key=f'chat-message:{message.pk}',
        defaults={'user': recipient, 'title': title, 'message': text, 'url': url},
    )
    if created:
        transaction.on_commit(lambda: _PUSH_EXECUTOR.submit(
            _deliver_web_push, user_id=recipient.pk, title=title, body=text, url=notification.url,
            tag=f'shopcoin-chat-{message.pk}',
        ))


def connected_customers(shop):
    return CustomerProfile.objects.filter(connected_shop=shop, is_deleted=False, user__profile__role='CUSTOMER').select_related('user', 'user__profile')
