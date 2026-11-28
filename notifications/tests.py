import json
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse

from accounts.models import CustomerProfile, ShopkeeperProfile, UserProfile
from shops.models import Shop
from .models import ChatConversation, ChatMessage, InAppNotification

User = get_user_model()


class ShopChatTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user('shopkeeper', password='StrongPass!482', first_name='Shop', last_name='Owner')
        UserProfile.objects.create(user=self.owner, role=UserProfile.Role.SHOPKEEPER)
        ShopkeeperProfile.objects.create(user=self.owner, phone='9876543210')
        self.shop = Shop.objects.create(
            owner=self.owner, name='Mango Market', phone='9876543210', email='', address='1 Main Street',
            city='Pune', state='Maharashtra', pincode='411001', status=Shop.Status.APPROVED,
        )
        self.customer = self.make_customer('customer', 'Ajay', 'Saini', '9876543211')
        self.customer.customer_profile.connected_shop = self.shop
        self.customer.customer_profile.save(update_fields=('connected_shop',))
        self.other_customer = self.make_customer('other', 'Other', 'Person', '9876543212')
        self.client.force_login(self.customer)

    @staticmethod
    def make_customer(username, first, last, phone):
        user = User.objects.create_user(username, password='StrongPass!482', first_name=first, last_name=last)
        UserProfile.objects.create(user=user, role=UserProfile.Role.CUSTOMER)
        CustomerProfile.objects.create(user=user, phone=phone)
        return user

    def _post(self, client, url, body='Need help with my bill', message_id=None, **extra):
        data = {'body': body, 'client_message_id': str(message_id or uuid4()), **extra}
        return client.post(url, data=json.dumps(data), content_type='application/json')

    def test_customer_can_send_message_and_shopkeeper_gets_notification(self):
        response = self._post(self.client, reverse('messaging:customer_send'))
        self.assertEqual(response.status_code, 201)
        message = ChatMessage.objects.get()
        self.assertEqual(message.sender, self.customer)
        self.assertEqual(message.recipient, self.owner)
        notification = InAppNotification.objects.get(user=self.owner)
        self.assertIn('Ajay Saini', notification.message)
        self.assertEqual(notification.url, reverse('messaging:shopkeeper_chat', args=(self.customer.customer_profile.pk,)))

    def test_duplicate_client_message_id_is_idempotent(self):
        message_id = uuid4()
        first = self._post(self.client, reverse('messaging:customer_send'), message_id=message_id)
        second = self._post(self.client, reverse('messaging:customer_send'), message_id=message_id)
        self.assertEqual(first.status_code, 201)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(ChatMessage.objects.count(), 1)
        self.assertEqual(InAppNotification.objects.count(), 1)

    def test_reusing_message_id_for_different_content_is_rejected(self):
        message_id = uuid4()
        self.assertEqual(self._post(self.client, reverse('messaging:customer_send'), message_id=message_id).status_code, 201)
        response = self._post(self.client, reverse('messaging:customer_send'), body='Different content', message_id=message_id)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(ChatMessage.objects.count(), 1)

    def test_customer_and_shopkeeper_chat_pages_render(self):
        customer_response = self.client.get(reverse('messaging:customer_messages'))
        self.assertContains(customer_response, 'Mango Market')
        self.assertContains(customer_response, 'Shop messages')
        self.client.force_login(self.owner)
        shop_response = self.client.get(reverse('messaging:shopkeeper_messages'))
        self.assertContains(shop_response, 'Customer messages')
        self.assertContains(shop_response, 'Ajay Saini')

    def test_customer_can_poll_and_read_only_own_incoming_messages(self):
        conversation = ChatConversation.objects.create(shop=self.shop, customer=self.customer.customer_profile)
        incoming = ChatMessage.objects.create(conversation=conversation, sender=self.owner, recipient=self.customer, body='Hello')
        notification = InAppNotification.objects.create(user=self.customer, event_key=f'chat-message:{incoming.pk}', title='New message', message='Hello')
        response = self.client.get(reverse('messaging:customer_poll'), {'after': 0})
        self.assertEqual(response.status_code, 200)
        incoming.refresh_from_db()
        notification.refresh_from_db()
        self.assertIsNotNone(incoming.read_at)
        self.assertIsNotNone(notification.read_at)
        self.assertEqual(response.json()['messages'][0]['body'], 'Hello')

    def test_other_shopkeeper_cannot_open_customer_conversation(self):
        other_owner = User.objects.create_user('other_shopkeeper', password='StrongPass!482')
        UserProfile.objects.create(user=other_owner, role=UserProfile.Role.SHOPKEEPER)
        ShopkeeperProfile.objects.create(user=other_owner, phone='9876543299')
        other_shop = Shop.objects.create(
            owner=other_owner, name='Other Market', phone='9876543299', address='2 Main Street',
            city='Pune', state='Maharashtra', pincode='411002', status=Shop.Status.APPROVED,
        )
        self.client.force_login(other_owner)
        response = self.client.get(reverse('messaging:shopkeeper_chat', args=(self.customer.customer_profile.pk,)))
        self.assertEqual(response.status_code, 404)
        self.assertFalse(ChatConversation.objects.filter(shop=other_shop).exists())

    def test_other_customer_cannot_read_another_customers_messages(self):
        conversation = ChatConversation.objects.create(shop=self.shop, customer=self.customer.customer_profile)
        ChatMessage.objects.create(conversation=conversation, sender=self.owner, recipient=self.customer, body='Private message')
        self.client.force_login(self.other_customer)
        response = self.client.get(reverse('messaging:customer_poll'), {'after': 0})
        self.assertEqual(response.json()['messages'], [])

    def test_chat_send_requires_csrf(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.customer)
        response = self._post(client, reverse('messaging:customer_send'))
        self.assertEqual(response.status_code, 403)

    def test_shopkeeper_can_reply_and_customer_notification_uses_saved_language(self):
        self.customer.profile.preferred_language = 'hi'
        self.customer.profile.save(update_fields=('preferred_language',))
        self._post(self.client, reverse('messaging:customer_send'))
        self.client.force_login(self.owner)
        response = self._post(self.client, reverse('messaging:shopkeeper_send', args=(self.customer.customer_profile.pk,)), body='Your bill is ready')
        self.assertEqual(response.status_code, 201)
        notification = InAppNotification.objects.get(user=self.customer)
        self.assertEqual(notification.title, 'दुकानदार का नया संदेश')

    def test_shopkeeper_broadcast_only_reaches_connected_customers(self):
        self.client.force_login(self.owner)
        response = self._post(self.client, reverse('messaging:shopkeeper_broadcast'), body='Store closes at 6')
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()['sent_count'], 1)
        self.assertEqual(ChatMessage.objects.count(), 1)
        self.assertEqual(ChatMessage.objects.get().recipient, self.customer)
        self.assertEqual(InAppNotification.objects.filter(user=self.customer).count(), 1)

    def test_disabled_customer_notification_preference_is_respected(self):
        profile = self.customer.customer_profile
        profile.notifications_enabled = False
        profile.save(update_fields=('notifications_enabled',))
        self.client.force_login(self.owner)
        response = self._post(self.client, reverse('messaging:shopkeeper_send', args=(profile.pk,)), body='Shop update')
        self.assertEqual(response.status_code, 201)
        self.assertEqual(ChatMessage.objects.count(), 1)
        self.assertFalse(InAppNotification.objects.filter(user=self.customer).exists())

