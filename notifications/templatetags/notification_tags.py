from django import template
from notifications.models import ChatMessage

register = template.Library()


@register.simple_tag(takes_context=True)
def unread_notification_count(context):
    user = context.get('user')
    if not getattr(user, 'is_authenticated', False):
        return 0
    profile = getattr(user, 'profile', None)
    if profile is None or profile.role != 'CUSTOMER':
        return 0
    return user.shopcoin_notifications.filter(read_at__isnull=True).exclude(
        event_key__startswith='bill-redemption:',
    ).exclude(url__startswith='/customer/redemptions/').count()


@register.simple_tag(takes_context=True)
def unread_chat_count(context):
    user = context.get('user')
    if not getattr(user, 'is_authenticated', False):
        return 0
    return ChatMessage.objects.filter(recipient=user, read_at__isnull=True).count()
