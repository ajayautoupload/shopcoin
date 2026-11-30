from django import template
from notifications.models import ChatMessage

register = template.Library()


@register.simple_tag(takes_context=True)
def unread_notification_count(context):
    user = context.get('user')
    if not getattr(user, 'is_authenticated', False):
        return 0
    request = context.get('request')
    cached = getattr(request, '_shopcoin_unread_notification_count', None)
    if cached is not None:
        return cached
    profile = getattr(user, 'profile', None)
    if profile is None or profile.role != 'CUSTOMER':
        return 0
    count = user.shopcoin_notifications.filter(read_at__isnull=True).exclude(
        event_key__startswith='bill-redemption:',
    ).exclude(url__startswith='/customer/redemptions/').count()
    if request is not None:
        request._shopcoin_unread_notification_count = count
    return count


@register.simple_tag(takes_context=True)
def unread_chat_count(context):
    user = context.get('user')
    if not getattr(user, 'is_authenticated', False):
        return 0
    request = context.get('request')
    cached = getattr(request, '_shopcoin_unread_chat_count', None)
    if cached is None:
        cached = ChatMessage.objects.filter(recipient=user, read_at__isnull=True).count()
        if request is not None:
            request._shopcoin_unread_chat_count = cached
    return cached
