from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncJsonWebsocketConsumer


class ChatUpdatesConsumer(AsyncJsonWebsocketConsumer):
    """Authenticated per-user unread-count events for the shared navbar badge."""

    async def connect(self):
        user = self.scope.get('user')
        if not user or not user.is_authenticated:
            await self.close(code=4401)
            return
        self.group_name = f'shopcoin_user_{user.pk}'
        await self.channel_layer.group_add(self.group_name, self.channel_name)
        await self.accept()
        await self.send_json({'event': 'unread', 'unread': await self._unread_count()})

    async def disconnect(self, close_code):
        if getattr(self, 'group_name', None):
            await self.channel_layer.group_discard(self.group_name, self.channel_name)

    async def user_event(self, event):
        await self.send_json({'event': event.get('event', 'unread'), 'unread': await self._unread_count()})

    @database_sync_to_async
    def _unread_count(self):
        from .models import ChatMessage
        return ChatMessage.objects.filter(recipient=self.scope['user'], read_at__isnull=True).count()


class ChatConversationConsumer(AsyncJsonWebsocketConsumer):
    """Realtime transport only; sends/reads remain authenticated HTTP actions."""

    async def connect(self):
        user = self.scope.get('user')
        if not user or not user.is_authenticated:
            await self.close(code=4401)
            return
        self.conversation_id = self.scope['url_route']['kwargs']['conversation_id']
        if not await self._can_access():
            await self.close(code=4403)
            return
        self.group_name = f'shopcoin_conversation_{self.conversation_id}'
        self.user_group = f'shopcoin_user_{user.pk}'
        await self.channel_layer.group_add(self.group_name, self.channel_name)
        await self.channel_layer.group_add(self.user_group, self.channel_name)
        await self.accept()
        await self.send_json({'event': 'connected'})

    async def disconnect(self, close_code):
        if getattr(self, 'group_name', None):
            await self.channel_layer.group_discard(self.group_name, self.channel_name)
        if getattr(self, 'user_group', None):
            await self.channel_layer.group_discard(self.user_group, self.channel_name)

    async def chat_event(self, event):
        if event.get('event') != 'message':
            return
        payload = await self._message_payload(event.get('message_id'))
        if payload:
            await self.send_json({'event': 'message', **payload})

    async def chat_read(self, event):
        if self.scope['user'].pk in event.get('sender_ids', []):
            await self.send_json({'event': 'read', 'message_ids': event.get('message_ids', [])})

    async def user_event(self, event):
        payload = {'event': event.get('event', 'unread'), 'unread': await self._unread_count()}
        if event.get('event') == 'message':
            message = await self._message_payload(event.get('message_id'))
            if message and message['conversation_id'] == self.conversation_id:
                payload.update(message)
        await self.send_json(payload)

    @database_sync_to_async
    def _can_access(self):
        from .models import ChatConversation
        from accounts.models import UserProfile
        try:
            conversation = ChatConversation.objects.select_related('shop', 'customer__user').get(pk=self.conversation_id)
        except ChatConversation.DoesNotExist:
            return False
        user = self.scope['user']
        try:
            role = user.profile.role
        except (AttributeError, UserProfile.DoesNotExist):
            return False
        if role == UserProfile.Role.CUSTOMER:
            return conversation.customer.user_id == user.pk and not conversation.customer.is_deleted
        return (
            role == UserProfile.Role.SHOPKEEPER
            and conversation.shop.owner_id == user.pk
            and conversation.customer.connected_shop_id == conversation.shop_id
            and not conversation.customer.is_deleted
        )

    @database_sync_to_async
    def _message_payload(self, message_id):
        from .chat_views import _serialize_messages
        from .models import ChatMessage
        message = ChatMessage.objects.filter(pk=message_id, conversation_id=self.conversation_id).select_related(
            'sender', 'bill__shop', 'conversation__shop'
        ).first()
        if not message:
            return None
        return {
            'conversation_id': self.conversation_id,
            'message': _serialize_messages([message], self.scope['user'])[0],
            'unread': self._unread_count_sync(),
        }

    def _unread_count_sync(self):
        from .models import ChatMessage
        return ChatMessage.objects.filter(recipient=self.scope['user'], read_at__isnull=True).count()

    @database_sync_to_async
    def _unread_count(self):
        return self._unread_count_sync()
