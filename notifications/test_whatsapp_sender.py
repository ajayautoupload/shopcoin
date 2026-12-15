from unittest.mock import Mock, patch

import requests
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone

from accounts.models import CustomerProfile
from shops.models import Shop
from .models import MetaBusinessIntegration, WhatsAppMessage
from .meta_integrations import encrypt_access_token
from .whatsapp import (
    WhatsAppIdempotencyConflict,
    WhatsAppSendError,
    send_template_message,
)


@override_settings(
    WHATSAPP_ACCESS_TOKEN='test-access-token',
    WHATSAPP_PHONE_NUMBER_ID='1234567890',
    META_APP_SECRET='test-meta-secret',
    PASSWORD_HASHERS=('django.contrib.auth.hashers.MD5PasswordHasher',),
)
class WhatsAppSenderTests(TestCase):
    def setUp(self):
        user_model = get_user_model()
        owner = user_model.objects.create_user('sender-shop-owner', password='TestPassword!421')
        customer_user = user_model.objects.create_user('sender-customer', password='TestPassword!421')
        self.customer = CustomerProfile.objects.create(user=customer_user, phone='+919876543210')
        self.shop = Shop.objects.create(
            owner=owner, name='Sender Test Shop', phone='+919876543211',
            address='1 Test Road', city='Pune', state='Maharashtra', pincode='411001',
        )
        MetaBusinessIntegration.objects.create(
            shop=self.shop,
            whatsapp_status=MetaBusinessIntegration.ConnectionStatus.CONNECTED,
            whatsapp_phone_number_id='1234567890',
            whatsapp_token_ciphertext=encrypt_access_token('test-access-token'),
        )
        self.kwargs = {
            'recipient': self.customer.phone,
            'template_name': 'bill_ready',
            'language': 'en_US',
            'parameters': ['Ajay', 'SC-1001', 2500],
            'idempotency_key': 'bill:1001:customer:1',
            'customer': self.customer,
            'shop': self.shop,
        }

    @staticmethod
    def api_response(status=200, data=None):
        response = Mock()
        response.status_code = status
        response.json.return_value = data if data is not None else {'messages': [{'id': 'wamid.test-1001'}]}
        return response

    @patch('notifications.whatsapp.requests.post')
    def test_success_sends_template_and_persists_message_id_and_context(self, post):
        post.return_value = self.api_response(data={
            'messaging_product': 'whatsapp',
            'contacts': [{'input': '919876543210', 'wa_id': '919876543210'}],
            'messages': [{'id': 'wamid.test-1001'}],
            'access_token': 'accidentally-echoed-token',
        })
        result = send_template_message(**self.kwargs)
        message = result.message
        self.assertFalse(result.duplicate)
        self.assertEqual(message.provider_message_id, 'wamid.test-1001')
        self.assertEqual(message.status, WhatsAppMessage.Status.SENT)
        self.assertEqual(message.recipient_phone, '919876543210')
        self.assertEqual(message.customer, self.customer)
        self.assertEqual(message.shop, self.shop)
        self.assertEqual(message.template_name, 'bill_ready')
        self.assertEqual(message.template_language, 'en_US')
        self.assertEqual(message.template_parameters, ['Ajay', 'SC-1001', '2500'])
        self.assertEqual(message.provider_response['access_token'], '[REDACTED]')
        self.assertIsNotNone(message.sent_at)
        args, kwargs = post.call_args
        self.assertEqual(args[0], 'https://graph.facebook.com/v27.0/1234567890/messages')
        self.assertEqual(kwargs['timeout'], (3.05, 20))
        self.assertEqual(kwargs['json']['template']['language']['code'], 'en_US')
        self.assertEqual(
            kwargs['json']['template']['components'][0]['parameters'],
            [{'type': 'text', 'text': 'Ajay'}, {'type': 'text', 'text': 'SC-1001'}, {'type': 'text', 'text': '2500'}],
        )

    @patch('notifications.whatsapp.requests.post')
    def test_meta_api_failure_is_persisted_without_secret_response_data(self, post):
        post.return_value = self.api_response(400, {
            'error': {'message': 'Template not approved', 'type': 'OAuthException', 'code': 132001},
            'access_token': 'test-access-token',
        })
        with self.assertRaises(WhatsAppSendError) as raised:
            send_template_message(**self.kwargs)
        message = raised.exception.record
        self.assertEqual(raised.exception.code, 'META_132001')
        self.assertEqual(message.status, WhatsAppMessage.Status.FAILED)
        self.assertEqual(message.error_code, 'META_132001')
        self.assertNotIn('test-access-token', str(message.provider_response))
        self.assertEqual(message.provider_response['access_token'], '[REDACTED]')

    @patch('notifications.whatsapp.requests.post')
    def test_non_json_meta_error_body_is_retained_redacted(self, post):
        response = self.api_response(400)
        response.json.side_effect = ValueError('response was not JSON')
        response.text = (
            'Bad request for +919876543210: Ajay SC-1001 '
            'test-access-token test-meta-secret'
        )
        post.return_value = response

        with self.assertRaises(WhatsAppSendError) as raised:
            send_template_message(**self.kwargs)

        provider_response = raised.exception.record.provider_response
        self.assertEqual(raised.exception.code, 'HTTP_400')
        self.assertIn('[REDACTED_PHONE]', provider_response['raw_body'])
        self.assertIn('[REDACTED]', provider_response['raw_body'])
        for sensitive in (
            'test-access-token', 'test-meta-secret', '+919876543210',
            'Ajay', 'SC-1001',
        ):
            self.assertNotIn(sensitive, str(provider_response))

    @patch('notifications.whatsapp.requests.post')
    def test_meta_error_diagnostics_are_logged_without_phone_or_template_parameters(self, post):
        post.return_value = self.api_response(400, {
            'error': {
                'message': 'Rejected Ajay at +919876543210 for bill SC-1001',
                'type': 'OAuthException',
                'code': 10,
                'error_subcode': 1234,
                'fbtrace_id': 'FTraceDiagnostic123',
            },
        })
        with self.assertLogs('notifications.whatsapp', level='WARNING') as captured:
            with self.assertRaises(WhatsAppSendError):
                send_template_message(**self.kwargs)

        log_output = '\n'.join(captured.output)
        self.assertIn('Rejected [REDACTED] at [REDACTED_PHONE] for bill [REDACTED]', log_output)
        self.assertIn('meta_type=OAuthException', log_output)
        self.assertIn('meta_code=10', log_output)
        self.assertIn('meta_error_subcode=1234', log_output)
        self.assertIn('meta_fbtrace_id=FTraceDiagnostic123', log_output)
        for sensitive in ('test-access-token', 'test-meta-secret', '+919876543210', 'Ajay', 'SC-1001', '2500'):
            self.assertNotIn(sensitive, log_output)

    @patch('notifications.whatsapp.requests.post')
    def test_invalid_credentials_are_reported_without_exposing_token(self, post):
        post.return_value = self.api_response(401, {
            'error': {'message': 'Invalid OAuth access token.', 'type': 'OAuthException', 'code': 190},
        })
        with self.assertRaises(WhatsAppSendError) as raised:
            send_template_message(**self.kwargs)
        self.assertEqual(raised.exception.code, 'META_190')
        self.assertEqual(raised.exception.record.status, WhatsAppMessage.Status.FAILED)
        self.assertNotIn('test-access-token', str(raised.exception))
        integration = MetaBusinessIntegration.objects.get(shop=self.shop)
        self.assertEqual(integration.whatsapp_status, MetaBusinessIntegration.ConnectionStatus.REAUTH_REQUIRED)

    @patch('notifications.whatsapp.requests.post')
    def test_timeout_is_persisted_and_secret_is_not_logged(self, post):
        post.side_effect = requests.Timeout('request failed with test-access-token')
        with self.assertLogs('notifications.whatsapp', level='WARNING') as captured:
            with self.assertRaises(WhatsAppSendError) as raised:
                send_template_message(**self.kwargs)
        self.assertEqual(raised.exception.code, 'AMBIGUOUS_TIMEOUT')
        self.assertEqual(raised.exception.record.status, WhatsAppMessage.Status.FAILED)
        self.assertIsNone(raised.exception.record.next_retry_at)
        self.assertIn('may have accepted', raised.exception.record.error_details)
        self.assertNotIn('test-access-token', '\n'.join(captured.output))
        self.assertNotIn('request failed', '\n'.join(captured.output))

    @patch('notifications.whatsapp.requests.post')
    @override_settings(WHATSAPP_ACCESS_TOKEN='', WHATSAPP_PHONE_NUMBER_ID='')
    def test_configuration_failure_logs_presence_booleans_without_values(self, post):
        configurations = (
            ('', '138942194264115', (False, True, True)),
            ('test-access-token', '', (True, False, False)),
            ('test-access-token', 'not-numeric', (True, True, False)),
        )
        for index, (token, phone_id, expected) in enumerate(configurations):
            with self.subTest(token_present=bool(token), phone_id=phone_id != ''):
                with override_settings(WHATSAPP_ACCESS_TOKEN=token, WHATSAPP_PHONE_NUMBER_ID=phone_id):
                    kwargs = {**self.kwargs, 'shop': None, 'idempotency_key': f'config-check:{index}'}
                    with self.assertLogs('notifications.whatsapp', level='WARNING') as captured:
                        with self.assertRaises(WhatsAppSendError) as raised:
                            send_template_message(**kwargs)
                self.assertEqual(raised.exception.code, 'CONFIGURATION_MISSING')
                self.assertEqual(raised.exception.record.status, WhatsAppMessage.Status.FAILED)
                diagnostic = '\n'.join(captured.output)
                self.assertIn(f'token_present={expected[0]}', diagnostic)
                self.assertIn(f'phone_id_present={expected[1]}', diagnostic)
                self.assertIn(f'phone_id_numeric={expected[2]}', diagnostic)
                if phone_id:
                    self.assertNotIn(phone_id, diagnostic)
                if token:
                    self.assertNotIn(token, diagnostic)
        post.assert_not_called()

    @patch('notifications.whatsapp.requests.post')
    def test_invalid_phone_is_rejected_before_persistence_or_api_call(self, post):
        kwargs = {**self.kwargs, 'recipient': 'call-me-at-123'}
        with self.assertRaisesRegex(ValueError, 'E.164'):
            send_template_message(**kwargs)
        self.assertFalse(WhatsAppMessage.objects.exists())
        post.assert_not_called()

    @patch('notifications.whatsapp.requests.post')
    def test_shop_message_never_falls_back_to_central_credentials(self, post):
        MetaBusinessIntegration.objects.filter(shop=self.shop).delete()
        with self.assertRaises(WhatsAppSendError) as raised:
            send_template_message(**self.kwargs)
        self.assertEqual(raised.exception.code, 'SHOP_WHATSAPP_NOT_CONNECTED')
        post.assert_not_called()

    @patch('notifications.whatsapp.requests.post')
    def test_each_shop_uses_its_own_connected_whatsapp_account(self, post):
        other_owner = get_user_model().objects.create_user('other-wa-owner', password='TestPassword!421')
        other_shop = Shop.objects.create(
            owner=other_owner, name='Other WA Shop', phone='+919876543212',
            address='2 Test Road', city='Pune', state='Maharashtra', pincode='411002',
        )
        MetaBusinessIntegration.objects.create(
            shop=other_shop,
            whatsapp_status=MetaBusinessIntegration.ConnectionStatus.CONNECTED,
            whatsapp_phone_number_id='9988776655',
            whatsapp_token_ciphertext=encrypt_access_token('other-shop-token'),
        )
        post.return_value = self.api_response()
        send_template_message(**{**self.kwargs, 'shop': other_shop, 'idempotency_key': 'other-shop:send:1'})
        args, request_kwargs = post.call_args
        self.assertEqual(args[0], 'https://graph.facebook.com/v27.0/9988776655/messages')
        self.assertEqual(request_kwargs['headers']['Authorization'], 'Bearer other-shop-token')

    @patch('notifications.whatsapp.requests.post')
    def test_expired_shop_token_requires_reconnection_without_sending(self, post):
        integration = MetaBusinessIntegration.objects.get(shop=self.shop)
        integration.whatsapp_token_expires_at = timezone.now() - timezone.timedelta(seconds=1)
        integration.save(update_fields=('whatsapp_token_expires_at',))
        with self.assertRaises(WhatsAppSendError) as raised:
            send_template_message(**self.kwargs)
        self.assertEqual(raised.exception.code, 'SHOP_WHATSAPP_NOT_CONNECTED')
        integration.refresh_from_db()
        self.assertEqual(integration.whatsapp_status, MetaBusinessIntegration.ConnectionStatus.REAUTH_REQUIRED)
        post.assert_not_called()

    @patch('notifications.whatsapp.requests.post')
    def test_idempotency_key_prevents_duplicate_api_send(self, post):
        post.return_value = self.api_response()
        first = send_template_message(**self.kwargs)
        second = send_template_message(**self.kwargs)
        self.assertEqual(first.message.pk, second.message.pk)
        self.assertFalse(first.duplicate)
        self.assertTrue(second.duplicate)
        self.assertEqual(post.call_count, 1)
        self.assertEqual(WhatsAppMessage.objects.count(), 1)

    @patch('notifications.whatsapp.requests.post')
    def test_webhook_status_placeholder_is_reconciled_with_send_record(self, post):
        post.return_value = self.api_response()
        delivered_at = timezone.now()
        placeholder = WhatsAppMessage.objects.create(
            provider_message_id='wamid.test-1001',
            recipient_phone='919876543210',
            message_type='UNKNOWN',
            status=WhatsAppMessage.Status.DELIVERED,
            status_updated_at=delivered_at,
            delivered_at=delivered_at,
        )
        result = send_template_message(**self.kwargs)
        self.assertEqual(result.message.pk, placeholder.pk)
        self.assertEqual(result.message.status, WhatsAppMessage.Status.DELIVERED)
        self.assertEqual(result.message.customer, self.customer)
        self.assertEqual(result.message.shop, self.shop)
        self.assertEqual(result.message.idempotency_key, self.kwargs['idempotency_key'])
        self.assertEqual(WhatsAppMessage.objects.count(), 1)

    @patch('notifications.whatsapp.requests.post')
    def test_reusing_key_for_different_payload_is_rejected(self, post):
        post.return_value = self.api_response()
        send_template_message(**self.kwargs)
        kwargs = {**self.kwargs, 'parameters': ['Different customer', 'SC-1001', 2500]}
        with self.assertRaises(WhatsAppIdempotencyConflict):
            send_template_message(**kwargs)
        self.assertEqual(post.call_count, 1)

    @patch('notifications.whatsapp.requests.post')
    def test_malformed_success_response_is_persisted_as_failure(self, post):
        post.return_value = self.api_response(200, {'messages': []})
        with self.assertRaises(WhatsAppSendError) as raised:
            send_template_message(**self.kwargs)
        self.assertEqual(raised.exception.code, 'MALFORMED_RESPONSE')
        self.assertEqual(raised.exception.record.status, WhatsAppMessage.Status.FAILED)

    @patch('notifications.whatsapp.requests.post')
    def test_rate_limit_is_scheduled_for_worker_retry_without_inline_resend(self, post):
        post.return_value = self.api_response(429, {'error': {'message': 'Rate limit', 'code': 80008}})
        with self.assertRaises(WhatsAppSendError) as raised:
            send_template_message(**self.kwargs)
        self.assertEqual(raised.exception.code, 'RATE_LIMITED')
        self.assertEqual(post.call_count, 1)
        self.assertEqual(raised.exception.record.retry_count, 1)
        self.assertIsNotNone(raised.exception.record.next_retry_at)

    @patch('notifications.whatsapp.requests.post')
    @override_settings(WHATSAPP_RETRY_BASE_SECONDS=7, WHATSAPP_RETRY_MAX_SECONDS=60, WHATSAPP_MAX_RETRIES=3)
    def test_connect_timeout_is_retryable_but_ambiguous_read_timeout_is_not(self, post):
        post.side_effect = requests.ConnectTimeout()
        with self.assertRaises(WhatsAppSendError) as connect_error:
            send_template_message(**self.kwargs)
        self.assertEqual(connect_error.exception.code, 'CONNECT_TIMEOUT')
        self.assertEqual(connect_error.exception.record.retry_count, 1)
        self.assertIsNotNone(connect_error.exception.record.next_retry_at)

        kwargs = {**self.kwargs, 'idempotency_key': 'bill:1001:timeout:2'}
        post.side_effect = requests.ReadTimeout()
        with self.assertRaises(WhatsAppSendError) as read_error:
            send_template_message(**kwargs)
        self.assertEqual(read_error.exception.code, 'AMBIGUOUS_TIMEOUT')
        self.assertEqual(read_error.exception.record.retry_count, 0)
        self.assertIsNone(read_error.exception.record.next_retry_at)
