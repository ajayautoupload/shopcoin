from django.conf import settings
from django.db import models
import uuid


class InAppNotification(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='shopcoin_notifications')
    event_key = models.CharField(max_length=140, unique=True, null=True, blank=True, editable=False)
    redemption_request = models.ForeignKey(
        'wallet.CoinRedemptionRequest', null=True, blank=True,
        on_delete=models.SET_NULL, related_name='notifications',
    )
    title = models.CharField(max_length=180)
    message = models.TextField()
    url = models.CharField(max_length=500, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    read_at = models.DateTimeField(null=True, blank=True)


class ChatConversation(models.Model):
    shop = models.ForeignKey('shops.Shop', on_delete=models.CASCADE, related_name='chat_conversations')
    customer = models.ForeignKey('accounts.CustomerProfile', on_delete=models.CASCADE, related_name='chat_conversations')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True, db_index=True)

    class Meta:
        ordering = ('-updated_at', '-pk')
        constraints = [models.UniqueConstraint(fields=('shop', 'customer'), name='unique_shop_customer_chat')]

    def __str__(self):
        return f'{self.shop.name} · {self.customer.user.get_full_name() or self.customer.phone}'


class ChatMessage(models.Model):
    class MessageType(models.TextChoices):
        TEXT = 'TEXT', 'Text'
        BILL = 'BILL', 'Bill'

    conversation = models.ForeignKey(ChatConversation, on_delete=models.CASCADE, related_name='messages')
    sender = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='chat_messages_sent')
    recipient = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='chat_messages_received')
    client_message_id = models.UUIDField(default=uuid.uuid4)
    body = models.CharField(max_length=2000, blank=True)
    message_type = models.CharField(max_length=8, choices=MessageType.choices, default=MessageType.TEXT)
    bill = models.ForeignKey('transactions.Bill', null=True, blank=True, on_delete=models.PROTECT, related_name='chat_messages')
    broadcast = models.ForeignKey('notifications.ChatBroadcast', null=True, blank=True, on_delete=models.PROTECT, related_name='messages')
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    read_at = models.DateTimeField(null=True, blank=True, db_index=True)

    class Meta:
        ordering = ('created_at', 'pk')
        constraints = [
            models.UniqueConstraint(fields=('conversation', 'client_message_id'), name='unique_chat_client_message'),
            models.CheckConstraint(
                condition=(models.Q(message_type='TEXT', bill__isnull=True) | models.Q(message_type='BILL', bill__isnull=False)),
                name='chat_message_type_bill_consistent',
            ),
        ]
        indexes = [models.Index(fields=('recipient', 'read_at', 'created_at'), name='chat_recipient_read_idx')]

    def __str__(self):
        return f'Message {self.pk} in conversation {self.conversation_id}'


class ChatBroadcast(models.Model):
    shop = models.ForeignKey('shops.Shop', on_delete=models.CASCADE, related_name='chat_broadcasts')
    sender = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='chat_broadcasts_sent')
    client_broadcast_id = models.UUIDField()
    body = models.CharField(max_length=2000)
    recipient_count = models.PositiveIntegerField(default=0)
    sent_count = models.PositiveIntegerField(default=0)
    failed_count = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ('-created_at', '-pk')
        constraints = [models.UniqueConstraint(fields=('shop', 'client_broadcast_id'), name='unique_chat_broadcast_request')]

    def __str__(self):
        return f'Broadcast {self.pk} for {self.shop.name}'


class PushSubscription(models.Model):
    """Browser push endpoint owned by one authenticated ShopCoin account."""
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='shopcoin_push_subscriptions')
    endpoint = models.URLField(max_length=2048, unique=True)
    p256dh = models.CharField(max_length=256)
    auth = models.CharField(max_length=128)
    sound_enabled = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ('-updated_at', '-pk')

    def __str__(self):
        return f'Push endpoint for user {self.user_id}'
