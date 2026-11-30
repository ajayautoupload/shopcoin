import json
import os
import unittest
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.urls import reverse

from accounts.models import CustomerProfile, ShopkeeperProfile, UserProfile
from shops.models import Shop
from transactions.models import Bill
from transactions.models import Credit
from .chat_services import conversation_for
from .models import ChatBroadcast, ChatConversation, ChatMessage, InAppNotification, PushSubscription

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
        self.assertNotContains(customer_response, 'Private conversations with your shops')
        self.client.force_login(self.owner)
        self.customer.customer_profile.privacy_show_name = True
        self.customer.customer_profile.save(update_fields=('privacy_show_name',))
        shop_response = self.client.get(reverse('messaging:shopkeeper_messages'))
        self.assertContains(shop_response, 'Chat')
        self.assertNotContains(shop_response, 'Customer messages')
        self.assertContains(shop_response, 'Ajay Saini')

    def test_shopkeeper_contact_list_respects_customer_name_privacy(self):
        self.client.force_login(self.owner)
        response = self.client.get(reverse('messaging:shopkeeper_messages'))
        self.assertNotContains(response, 'Ajay Saini')
        self.assertContains(response, '9876543211')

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

    @override_settings(WEBPUSH_VAPID_PUBLIC_KEY='public-test-key', WEBPUSH_ENABLED=True)
    def test_authenticated_user_can_register_and_remove_owned_push_subscription(self):
        payload = {
            'endpoint': 'https://push.example.test/subscription/abc',
            'keys': {'p256dh': 'test-public-key', 'auth': 'test-auth-key'},
            'sound_enabled': False,
        }
        self.client.force_login(self.customer)
        subscribe = reverse('push_subscribe')
        response = self._post(self.client, subscribe, body='', **payload)
        self.assertEqual(response.status_code, 200)
        subscription = PushSubscription.objects.get()
        self.assertEqual(subscription.user, self.customer)
        self.assertFalse(subscription.sound_enabled)
        preferences = self._post(self.client, reverse('push_preferences'), body='', sound_enabled=True)
        self.assertEqual(preferences.status_code, 200)
        subscription.refresh_from_db()
        self.assertTrue(subscription.sound_enabled)
        removed = self._post(self.client, reverse('push_unsubscribe'), body='', endpoint=payload['endpoint'])
        self.assertEqual(removed.status_code, 200)
        self.assertFalse(PushSubscription.objects.exists())

    @override_settings(WEBPUSH_VAPID_PUBLIC_KEY='public-test-key', WEBPUSH_ENABLED=True)
    def test_push_endpoint_cannot_be_claimed_by_another_user(self):
        endpoint = 'https://push.example.test/subscription/private'
        PushSubscription.objects.create(user=self.customer, endpoint=endpoint, p256dh='key', auth='auth')
        self.client.force_login(self.owner)
        response = self._post(self.client, reverse('push_subscribe'), body='', endpoint=endpoint, keys={'p256dh': 'x', 'auth': 'y'})
        self.assertEqual(response.status_code, 409)
        self.assertEqual(PushSubscription.objects.get().user, self.customer)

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

    def test_outstanding_udhar_broadcast_is_private_and_customer_specific(self):
        second = self.make_customer('second-due', 'Second', 'Customer', '9876543213')
        second.customer_profile.connected_shop = self.shop
        second.customer_profile.save(update_fields=('connected_shop',))
        first_bill = Bill.objects.create(
            shop=self.shop, customer=self.customer.customer_profile, created_by=self.owner,
            subtotal='800.00', discount='0.00', total_amount='800.00', paid_amount='300.00',
            payment_status=Bill.PaymentStatus.PARTIAL,
        )
        Credit.objects.create(shop=self.shop, customer=self.customer.customer_profile, bill=first_bill,
                              created_by=self.owner, original_amount='500.00', paid_amount='100.00')
        Credit.objects.create(shop=self.shop, customer=second.customer_profile, created_by=self.owner,
                              original_amount='200.00', paid_amount='0.00', description='Other customer debt')
        self.client.force_login(self.owner)
        response = self._post(self.client, reverse('messaging:shopkeeper_broadcast'), body='Please review your balance', audience='outstanding')
        self.assertEqual(response.status_code, 201)
        first_message = ChatMessage.objects.get(recipient=self.customer)
        second_message = ChatMessage.objects.get(recipient=second)
        self.assertIn('₹400.00', first_message.body)
        self.assertIn(first_bill.bill_number, first_message.body)
        self.assertNotIn('₹200.00', first_message.body)
        self.assertIn('₹200.00', second_message.body)
        self.assertNotIn(first_bill.bill_number, second_message.body)

    def test_automatic_udhar_reminder_is_personalized_private_and_excludes_zero_balance(self):
        self.customer.profile.preferred_language = 'hi'
        self.customer.profile.save(update_fields=('preferred_language',))
        bill = Bill.objects.create(
            shop=self.shop, customer=self.customer.customer_profile, created_by=self.owner,
            subtotal='800.00', discount='0.00', total_amount='800.00', paid_amount='0.00',
            payment_status=Bill.PaymentStatus.UNPAID,
        )
        Credit.objects.create(
            shop=self.shop, customer=self.customer.customer_profile, bill=bill,
            created_by=self.owner, original_amount='800.00', paid_amount='100.00',
        )
        self.client.force_login(self.owner)
        response = self._post(
            self.client, reverse('messaging:shopkeeper_broadcast'), body='',
            message_mode='auto', audience='outstanding',
        )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(ChatMessage.objects.count(), 1)
        message = ChatMessage.objects.get()
        self.assertEqual(message.recipient, self.customer)
        self.assertIn('Ajay जी', message.body)
        self.assertIn('₹700.00', message.body)
        self.assertNotIn('Other Person', message.body)

    def test_disabled_customer_notification_preference_is_respected(self):
        profile = self.customer.customer_profile
        profile.notifications_enabled = False
        profile.save(update_fields=('notifications_enabled',))
        self.client.force_login(self.owner)
        response = self._post(self.client, reverse('messaging:shopkeeper_send', args=(profile.pk,)), body='Shop update')
        self.assertEqual(response.status_code, 201)
        self.assertEqual(ChatMessage.objects.count(), 1)
        self.assertFalse(InAppNotification.objects.filter(user=self.customer).exists())

    def test_shopkeeper_can_broadcast_to_selected_customers_and_request_is_idempotent(self):
        second = self.make_customer('second', 'Second', 'Customer', '9876543213')
        second.customer_profile.connected_shop = self.shop
        second.customer_profile.save(update_fields=('connected_shop',))
        self.client.force_login(self.owner)
        request_id = uuid4()
        url = reverse('messaging:shopkeeper_broadcast')
        first = self._post(self.client, url, body='Selected update', message_id=request_id, customer_ids=[self.customer.customer_profile.pk])
        retry = self._post(self.client, url, body='Selected update', message_id=request_id, customer_ids=[self.customer.customer_profile.pk])
        self.assertEqual(first.status_code, 201)
        self.assertEqual(retry.status_code, 200)
        self.assertEqual(first.json()['sent_count'], 1)
        self.assertEqual(ChatMessage.objects.count(), 1)
        self.assertEqual(ChatMessage.objects.get().recipient, self.customer)
        self.assertEqual(ChatBroadcast.objects.count(), 1)

    def test_bill_message_uses_existing_authorized_bill_record(self):
        bill = Bill.objects.create(
            shop=self.shop, customer=self.customer.customer_profile, created_by=self.owner,
            subtotal='2500.00', discount='0.00', total_amount='2500.00', paid_amount='1000.00',
            payment_status=Bill.PaymentStatus.PARTIAL,
        )
        self.client.force_login(self.owner)
        response = self._post(
            self.client, reverse('messaging:shopkeeper_bill_send', args=(self.customer.customer_profile.pk,)),
            body='', bill_id=bill.pk,
        )
        self.assertEqual(response.status_code, 201)
        message = ChatMessage.objects.get()
        self.assertEqual(message.message_type, ChatMessage.MessageType.BILL)
        self.assertEqual(message.bill, bill)
        self.assertEqual(response.json()['message']['bill']['number'], bill.bill_number)
        self.assertEqual(response.json()['message']['bill']['remaining'], '1500.00')
        self.client.force_login(self.customer)
        customer_view = self.client.get(reverse('messaging:customer_messages'))
        self.assertContains(customer_view, bill.bill_number)
        self.assertContains(customer_view, reverse('customers:bill_detail', args=(bill.pk,)))

    def test_bill_cannot_be_shared_to_another_customer_chat(self):
        bill = Bill.objects.create(
            shop=self.shop, customer=self.other_customer.customer_profile, created_by=self.owner,
            subtotal='50.00', discount='0.00', total_amount='50.00',
        )
        self.client.force_login(self.owner)
        response = self._post(
            self.client, reverse('messaging:shopkeeper_bill_send', args=(self.customer.customer_profile.pk,)),
            body='', bill_id=bill.pk,
        )
        self.assertEqual(response.status_code, 404)
        self.assertFalse(ChatMessage.objects.exists())

    def test_customer_cannot_access_another_customers_conversation_by_id(self):
        conversation = conversation_for(self.shop, self.customer.customer_profile)
        self.client.force_login(self.other_customer)
        response = self.client.get(reverse('messaging:customer_conversation_poll', args=(conversation.pk,)))
        self.assertEqual(response.status_code, 404)

    def test_deleted_customer_cannot_access_historical_chat(self):
        conversation = conversation_for(self.shop, self.customer.customer_profile)
        self.customer.customer_profile.is_deleted = True
        self.customer.customer_profile.save(update_fields=('is_deleted',))
        response = self.client.get(reverse('messaging:customer_conversation_poll', args=(conversation.pk,)))
        self.assertEqual(response.status_code, 404)

    def test_messaging_page_uses_selected_language(self):
        self.client.force_login(self.customer)
        self.customer.profile.preferred_language = 'hi'
        self.customer.profile.save(update_fields=('preferred_language',))
        hindi = self.client.get(reverse('messaging:customer_messages'))
        self.assertContains(hindi, 'संदेश')
        self.assertNotContains(hindi, 'अपने दुकानदार से निजी बातचीत')
        self.customer.profile.preferred_language = 'en'
        self.customer.profile.save(update_fields=('preferred_language',))
        english = self.client.get(reverse('messaging:customer_messages'))
        self.assertContains(english, 'Messages')
        self.assertNotContains(english, 'Private conversations with your shops')


@unittest.skipIf(os.name == 'nt', 'Django Channels WebsocketCommunicator hangs on this Windows asyncio socket-pair implementation; run these transport tests on Linux.')
class ChatWebsocketTests(TransactionTestCase):
    reset_sequences = True

    def setUp(self):
        self.owner = User.objects.create_user('socket-shopkeeper', password='StrongPass!482')
        UserProfile.objects.create(user=self.owner, role=UserProfile.Role.SHOPKEEPER)
        ShopkeeperProfile.objects.create(user=self.owner, phone='9876543210')
        self.shop = Shop.objects.create(
            owner=self.owner, name='Socket Market', phone='9876543210', email='', address='1 Main Street',
            city='Pune', state='Maharashtra', pincode='411001', status=Shop.Status.APPROVED,
        )
        self.customer = User.objects.create_user('socket-customer', password='StrongPass!482', first_name='Socket', last_name='Customer')
        UserProfile.objects.create(user=self.customer, role=UserProfile.Role.CUSTOMER)
        CustomerProfile.objects.create(user=self.customer, phone='9876543211', connected_shop=self.shop)
        self.conversation = conversation_for(self.shop, self.customer.customer_profile)
        self.client = Client()

    def _socket(self, user, path):
        from channels.testing import WebsocketCommunicator
        from config.asgi import application
        self.client.force_login(user)
        headers = [
            (b'cookie', f"sessionid={self.client.cookies['sessionid'].value}".encode()),
            (b'origin', b'http://testserver'),
        ]
        return WebsocketCommunicator(application, path, headers=headers)

    def test_authenticated_participant_receives_new_message_over_websocket(self):
        from asgiref.sync import async_to_sync
        from asgiref.sync import sync_to_async
        communicator = self._socket(self.customer, f'/ws/messages/{self.conversation.pk}/')
        async def exercise():
            connected, _ = await communicator.connect()
            if not connected:
                return False, None
            self.client.force_login(self.owner)
            response = await sync_to_async(self.client.post, thread_sensitive=False)(
                reverse('messaging:shopkeeper_send', args=(self.customer.customer_profile.pk,)),
                data=json.dumps({'body': 'Instant hello', 'client_message_id': str(uuid4())}),
                content_type='application/json',
            )
            event = await communicator.receive_json_from(timeout=2)
            if event.get('event') != 'message':
                event = await communicator.receive_json_from(timeout=2)
            await communicator.disconnect()
            return response.status_code == 201, event
        ok, event = async_to_sync(exercise)()
        self.assertTrue(ok)
        self.assertEqual(event['message']['body'], 'Instant hello')

    def test_anonymous_websocket_is_rejected(self):
        from asgiref.sync import async_to_sync
        from channels.testing import WebsocketCommunicator
        from config.asgi import application
        communicator = WebsocketCommunicator(
            application, f'/ws/messages/{self.conversation.pk}/',
            headers=[(b'origin', b'http://testserver')],
        )
        async def connect():
            return await communicator.connect()
        connected, code = async_to_sync(connect)()
        self.assertFalse(connected)
        self.assertEqual(code, 4401)

    def test_unrelated_user_cannot_subscribe_to_conversation(self):
        from asgiref.sync import async_to_sync
        outsider = User.objects.create_user('socket-outsider', password='StrongPass!482')
        UserProfile.objects.create(user=outsider, role=UserProfile.Role.CUSTOMER)
        CustomerProfile.objects.create(user=outsider, phone='9876543212')
        communicator = self._socket(outsider, f'/ws/messages/{self.conversation.pk}/')
        async def connect():
            return await communicator.connect()
        connected, code = async_to_sync(connect)()
        self.assertFalse(connected)
        self.assertEqual(code, 4403)

