from uuid import UUID

from django.core.exceptions import ValidationError
from django.db import transaction
from django.urls import reverse

from accounts.models import CustomerProfile
from .models import ChatConversation, ChatMessage, InAppNotification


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
    return message, created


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
    text = f'{sender_label}: {snippet}'
    InAppNotification.objects.get_or_create(
        event_key=f'chat-message:{message.pk}',
        defaults={'user': recipient, 'title': title, 'message': text, 'url': url},
    )


def connected_customers(shop):
    return CustomerProfile.objects.filter(connected_shop=shop, is_deleted=False, user__profile__role='CUSTOMER').select_related('user')
