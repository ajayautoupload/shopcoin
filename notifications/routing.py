from django.urls import path

from .consumers import ChatConversationConsumer, ChatUpdatesConsumer

websocket_urlpatterns = [
    path('ws/messages/updates/', ChatUpdatesConsumer.as_asgi()),
    path('ws/messages/<int:conversation_id>/', ChatConversationConsumer.as_asgi()),
]
