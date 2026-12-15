from django.conf import settings
from django.db import models
from django.utils import timezone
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


class WhatsAppMessage(models.Model):
    """Persisted WhatsApp message metadata and latest provider delivery state."""

    class Direction(models.TextChoices):
        INBOUND = 'INBOUND', 'Inbound'
        OUTBOUND = 'OUTBOUND', 'Outbound'

    class Status(models.TextChoices):
        PENDING = 'PENDING', 'Pending'
        SENDING = 'SENDING', 'Sending'
        SENT = 'SENT', 'Sent'
        DELIVERED = 'DELIVERED', 'Delivered'
        READ = 'READ', 'Read'
        FAILED = 'FAILED', 'Failed'

    provider_message_id = models.CharField(max_length=255, unique=True, null=True, blank=True)
    idempotency_key = models.CharField(max_length=128, unique=True, null=True, blank=True)
    shop = models.ForeignKey('shops.Shop', on_delete=models.SET_NULL, null=True, blank=True, related_name='whatsapp_messages')
    customer = models.ForeignKey('accounts.CustomerProfile', on_delete=models.SET_NULL, null=True, blank=True, related_name='whatsapp_messages')
    bill = models.ForeignKey('transactions.Bill', on_delete=models.SET_NULL, null=True, blank=True, related_name='whatsapp_messages')
    direction = models.CharField(max_length=8, choices=Direction.choices, default=Direction.OUTBOUND)
    recipient_phone = models.CharField(max_length=32, blank=True)
    message_type = models.CharField(max_length=32, default='UNKNOWN')
    notification_type = models.CharField(max_length=32, blank=True)
    template_name = models.CharField(max_length=255, blank=True)
    template_language = models.CharField(max_length=32, blank=True)
    template_parameters = models.JSONField(default=dict, blank=True)
    provider_response = models.JSONField(default=dict, blank=True)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.PENDING, db_index=True)
    status_updated_at = models.DateTimeField(null=True, blank=True)
    error_code = models.CharField(max_length=64, blank=True)
    error_details = models.TextField(blank=True)
    retry_count = models.PositiveSmallIntegerField(default=0)
    next_retry_at = models.DateTimeField(null=True, blank=True, db_index=True)
    last_attempt_at = models.DateTimeField(null=True, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    delivered_at = models.DateTimeField(null=True, blank=True)
    read_at = models.DateTimeField(null=True, blank=True)
    failed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ('-created_at', '-pk')
        indexes = [
            models.Index(fields=('status', 'created_at'), name='wa_msg_status_created_idx'),
            models.Index(fields=('recipient_phone', 'created_at'), name='wa_msg_phone_created_idx'),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=('bill', 'notification_type'),
                condition=~models.Q(bill__isnull=True) & ~models.Q(notification_type=''),
                name='unique_whatsapp_bill_notification_type',
            ),
        ]

    def __str__(self):
        return self.provider_message_id or f'WhatsApp message {self.pk}'

    @property
    def requires_manual_review(self):
        return self.status == self.Status.FAILED and self.next_retry_at is None


class WhatsAppMessageAttempt(models.Model):
    """Audit record for a send attempt or an administrator retry request."""

    class Trigger(models.TextChoices):
        WORKER = 'WORKER', 'Worker'
        ADMIN_RETRY = 'ADMIN_RETRY', 'Admin retry'

    class Outcome(models.TextChoices):
        QUEUED = 'QUEUED', 'Queued'
        SENDING = 'SENDING', 'Sending'
        SENT = 'SENT', 'Sent'
        FAILED = 'FAILED', 'Failed'

    message = models.ForeignKey(WhatsAppMessage, on_delete=models.CASCADE, related_name='attempts')
    attempt_number = models.PositiveIntegerField()
    trigger = models.CharField(max_length=16, choices=Trigger.choices, default=Trigger.WORKER)
    outcome = models.CharField(max_length=12, choices=Outcome.choices, default=Outcome.SENDING)
    initiated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name='whatsapp_retry_attempts')
    provider_message_id = models.CharField(max_length=255, blank=True)
    error_code = models.CharField(max_length=64, blank=True)
    error_details = models.TextField(blank=True)
    started_at = models.DateTimeField(default=timezone.now)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ('-started_at', '-pk')
        constraints = [models.UniqueConstraint(fields=('message', 'attempt_number'), name='unique_whatsapp_message_attempt_number')]


class MetaBusinessIntegration(models.Model):
    """Per-shop Meta assets and encrypted OAuth tokens.

    Tokens are ciphertext at rest and are intentionally never exposed through
    model string representations or template fields.
    """

    class ConnectionStatus(models.TextChoices):
        DISCONNECTED = 'DISCONNECTED', 'Disconnected'
        CONNECTED = 'CONNECTED', 'Connected'
        REAUTH_REQUIRED = 'REAUTH_REQUIRED', 'Reconnect required'

    shop = models.OneToOneField(
        'shops.Shop', on_delete=models.CASCADE, related_name='meta_integration',
    )
    instagram_status = models.CharField(
        max_length=20, choices=ConnectionStatus.choices,
        default=ConnectionStatus.DISCONNECTED,
    )
    instagram_account_id = models.CharField(max_length=64, blank=True)
    instagram_username = models.CharField(max_length=120, blank=True)
    instagram_token_ciphertext = models.TextField(blank=True)
    instagram_token_expires_at = models.DateTimeField(null=True, blank=True)
    instagram_health_checked_at = models.DateTimeField(null=True, blank=True)
    instagram_health_message = models.CharField(max_length=120, blank=True)

    whatsapp_status = models.CharField(
        max_length=20, choices=ConnectionStatus.choices,
        default=ConnectionStatus.DISCONNECTED,
    )
    whatsapp_business_account_id = models.CharField(max_length=64, blank=True)
    whatsapp_phone_number_id = models.CharField(max_length=64, blank=True)
    whatsapp_display_phone = models.CharField(max_length=32, blank=True)
    whatsapp_business_name = models.CharField(max_length=180, blank=True)
    whatsapp_token_ciphertext = models.TextField(blank=True)
    whatsapp_token_expires_at = models.DateTimeField(null=True, blank=True)
    whatsapp_health_checked_at = models.DateTimeField(null=True, blank=True)
    whatsapp_health_message = models.CharField(max_length=120, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Meta business integration'
        verbose_name_plural = 'Meta business integrations'

    def __str__(self):
        return f'Meta integration for shop {self.shop_id}'


class WhatsAppWorkerHeartbeat(models.Model):
    """Last heartbeat emitted by a running outbox worker process."""

    worker_id = models.CharField(max_length=100, unique=True, default='whatsapp-outbox')
    process_id = models.PositiveIntegerField(null=True, blank=True)
    started_at = models.DateTimeField(default=timezone.now)
    heartbeat_at = models.DateTimeField(default=timezone.now, db_index=True)
    stopped_at = models.DateTimeField(null=True, blank=True)


class WhatsAppWebhookEvent(models.Model):
    """Idempotency ledger for verified Meta webhook events."""

    event_key = models.CharField(max_length=64, unique=True)
    event_type = models.CharField(max_length=80, db_index=True)
    provider_message_id = models.CharField(max_length=255, blank=True, db_index=True)
    phone_number_id = models.CharField(max_length=64, blank=True, db_index=True)
    payload = models.JSONField(default=dict)
    processed = models.BooleanField(default=False, db_index=True)
    received_at = models.DateTimeField(auto_now_add=True, db_index=True)
    processed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ('-received_at', '-pk')

    def __str__(self):
        return f'{self.event_type} ({self.event_key[:12]})'
