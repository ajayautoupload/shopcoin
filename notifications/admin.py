from django.contrib import admin

from .models import ChatBroadcast, ChatConversation, ChatMessage, InAppNotification


@admin.register(InAppNotification)
class InAppNotificationAdmin(admin.ModelAdmin):
    list_display = ('title', 'user', 'created_at', 'read_at')
    list_filter = ('created_at', 'read_at')
    search_fields = ('title', 'message', 'user__username', 'user__email')
    readonly_fields = ('user', 'title', 'message', 'url', 'created_at', 'read_at')

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(ChatConversation)
class ChatConversationAdmin(admin.ModelAdmin):
    list_display = ('shop', 'customer', 'created_at', 'updated_at')
    list_filter = ('shop',)
    search_fields = ('shop__name', 'customer__user__first_name', 'customer__user__last_name', 'customer__phone')
    readonly_fields = ('shop', 'customer', 'created_at', 'updated_at')

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(ChatMessage)
class ChatMessageAdmin(admin.ModelAdmin):
    list_display = ('id', 'conversation', 'sender', 'recipient', 'created_at', 'read_at')
    list_filter = ('created_at', 'read_at')
    search_fields = ('body', 'sender__username', 'recipient__username', 'conversation__shop__name')
    readonly_fields = ('conversation', 'sender', 'recipient', 'client_message_id', 'body', 'message_type', 'bill', 'broadcast', 'created_at', 'read_at')

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(ChatBroadcast)
class ChatBroadcastAdmin(admin.ModelAdmin):
    list_display = ('shop', 'sender', 'recipient_count', 'sent_count', 'failed_count', 'created_at')
    search_fields = ('shop__name', 'body', 'sender__username')
    readonly_fields = ('shop', 'sender', 'client_broadcast_id', 'body', 'recipient_count', 'sent_count', 'failed_count', 'created_at')

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
