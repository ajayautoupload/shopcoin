from django.urls import path
from . import chat_views

app_name = 'messaging'
urlpatterns = [
    path('messages/unread/', chat_views.chat_unread, name='chat_unread'),
    path('customer/messages/', chat_views.customer_messages, name='customer_messages'),
    path('customer/messages/poll/', chat_views.customer_poll, name='customer_poll'),
    path('customer/messages/send/', chat_views.customer_send, name='customer_send'),
    path('customer/messages/read/', chat_views.customer_read, name='customer_read'),
    path('customer/messages/conversation/<int:conversation_id>/poll/', chat_views.customer_conversation_poll, name='customer_conversation_poll'),
    path('customer/messages/conversation/<int:conversation_id>/send/', chat_views.customer_conversation_send, name='customer_conversation_send'),
    path('customer/messages/conversation/<int:conversation_id>/read/', chat_views.customer_conversation_read, name='customer_conversation_read'),
    path('shopkeeper/messages/', chat_views.shopkeeper_messages, name='shopkeeper_messages'),
    path('shopkeeper/messages/<int:customer_id>/', chat_views.shopkeeper_chat, name='shopkeeper_chat'),
    path('shopkeeper/messages/poll/<int:customer_id>/', chat_views.shopkeeper_poll, name='shopkeeper_poll'),
    path('shopkeeper/messages/send/<int:customer_id>/', chat_views.shopkeeper_send, name='shopkeeper_send'),
    path('shopkeeper/messages/read/<int:customer_id>/', chat_views.shopkeeper_read, name='shopkeeper_read'),
    path('shopkeeper/messages/broadcast/', chat_views.shopkeeper_broadcast, name='shopkeeper_broadcast'),
    path('shopkeeper/messages/<int:customer_id>/bill/', chat_views.shopkeeper_bill_send, name='shopkeeper_bill_send'),
]
