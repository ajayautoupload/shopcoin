import hashlib
import hmac
import json

from django.test import Client, TestCase, override_settings
from django.urls import reverse

from .models import WhatsAppMessage, WhatsAppWebhookEvent


@override_settings(META_APP_SECRET='test-meta-secret', WHATSAPP_VERIFY_TOKEN='test-verify-token')
class WhatsAppWebhookTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.url = reverse('whatsapp_webhook')

    def post_signed(self, payload):
        body = json.dumps(payload, separators=(',', ':')).encode('utf-8')
        signature = hmac.new(b'test-meta-secret', body, hashlib.sha256).hexdigest()
        return self.client.post(
            self.url,
            data=body,
            content_type='application/json',
            HTTP_X_HUB_SIGNATURE_256=f'sha256={signature}',
        )

    @staticmethod
    def status_payload(status, timestamp='1790000000'):
        return {
            'object': 'whatsapp_business_account',
            'entry': [{
                'id': 'test-waba',
                'changes': [{
                    'field': 'messages',
                    'value': {
                        'metadata': {'display_phone_number': '+15550001111', 'phone_number_id': 'test-phone-id'},
                        'statuses': [{
                            'id': 'wamid.test-message', 'status': status,
                            'timestamp': timestamp, 'recipient_id': '15551234567',
                        }],
                    },
                }],
            }],
        }

    def test_get_verification_preserves_challenge_behavior(self):
        response = self.client.get(self.url, {
            'hub.mode': 'subscribe', 'hub.verify_token': 'test-verify-token', 'hub.challenge': 'challenge-123',
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b'challenge-123')
        rejected = self.client.get(self.url, {
            'hub.mode': 'subscribe', 'hub.verify_token': 'wrong', 'hub.challenge': 'challenge-123',
        })
        self.assertEqual(rejected.status_code, 403)

    def test_invalid_signature_is_rejected_without_persisting(self):
        response = self.client.post(
            self.url,
            data=json.dumps(self.status_payload('sent')),
            content_type='application/json',
            HTTP_X_HUB_SIGNATURE_256='sha256=invalid',
        )
        self.assertEqual(response.status_code, 403)
        self.assertFalse(WhatsAppWebhookEvent.objects.exists())

    def test_valid_signature_persists_event_and_sent_status(self):
        response = self.post_signed(self.status_payload('sent'))
        self.assertEqual(response.status_code, 200)
        event = WhatsAppWebhookEvent.objects.get()
        message = WhatsAppMessage.objects.get(provider_message_id='wamid.test-message')
        self.assertTrue(event.processed)
        self.assertEqual(event.event_type, 'status:sent')
        self.assertEqual(message.status, WhatsAppMessage.Status.SENT)
        self.assertEqual(message.recipient_phone, '15551234567')
        self.assertIsNotNone(message.sent_at)

    def test_delivered_read_and_failed_statuses_are_applied(self):
        for status, expected in (
            ('sent', WhatsAppMessage.Status.SENT),
            ('delivered', WhatsAppMessage.Status.DELIVERED),
            ('read', WhatsAppMessage.Status.READ),
        ):
            response = self.post_signed(self.status_payload(status))
            self.assertEqual(response.status_code, 200)
            message = WhatsAppMessage.objects.get(provider_message_id='wamid.test-message')
            self.assertEqual(message.status, expected)
        self.assertIsNotNone(message.delivered_at)
        self.assertIsNotNone(message.read_at)

        failed_payload = self.status_payload('failed', timestamp='1790000001')
        failed_payload['entry'][0]['changes'][0]['value']['statuses'][0]['id'] = 'wamid.failed-message'
        failed_payload['entry'][0]['changes'][0]['value']['statuses'][0]['errors'] = [
            {'code': 131000, 'title': 'Temporary provider error'},
        ]
        self.assertEqual(self.post_signed(failed_payload).status_code, 200)
        failed = WhatsAppMessage.objects.get(provider_message_id='wamid.failed-message')
        self.assertEqual(failed.status, WhatsAppMessage.Status.FAILED)
        self.assertEqual(failed.error_code, '131000')
        self.assertEqual(failed.error_details, 'Temporary provider error')
        self.assertIsNotNone(failed.failed_at)

    def test_duplicate_event_is_persisted_and_processed_once(self):
        payload = self.status_payload('delivered')
        first = self.post_signed(payload)
        second = self.post_signed(payload)
        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(WhatsAppWebhookEvent.objects.count(), 1)
        self.assertEqual(WhatsAppMessage.objects.count(), 1)

    def test_out_of_order_status_does_not_downgrade_read_message(self):
        self.assertEqual(self.post_signed(self.status_payload('read')).status_code, 200)
        self.assertEqual(self.post_signed(self.status_payload('delivered', timestamp='1789999999')).status_code, 200)
        message = WhatsAppMessage.objects.get(provider_message_id='wamid.test-message')
        self.assertEqual(message.status, WhatsAppMessage.Status.READ)

    def test_provider_delivery_after_a_retryable_failure_clears_retry_schedule(self):
        from django.utils import timezone
        from datetime import timedelta
        retry_at = timezone.now() + timedelta(minutes=1)
        WhatsAppMessage.objects.create(
            provider_message_id='wamid.retrying-message',
            recipient_phone='15551234567', message_type='TEMPLATE',
            status=WhatsAppMessage.Status.FAILED, next_retry_at=retry_at,
            error_code='HTTP_503', error_details='Temporary server issue',
        )
        payload = self.status_payload('delivered', timestamp='1790000001')
        payload['entry'][0]['changes'][0]['value']['statuses'][0]['id'] = 'wamid.retrying-message'
        self.assertEqual(self.post_signed(payload).status_code, 200)
        message = WhatsAppMessage.objects.get(provider_message_id='wamid.retrying-message')
        self.assertEqual(message.status, WhatsAppMessage.Status.DELIVERED)
        self.assertIsNone(message.next_retry_at)

    def test_incoming_message_and_unknown_event_are_safely_persisted(self):
        incoming = {
            'object': 'whatsapp_business_account',
            'entry': [{'id': 'test-waba', 'changes': [{
                'field': 'messages',
                'value': {'messages': [{'id': 'wamid.incoming', 'from': '15551234567', 'type': 'text', 'text': {'body': 'Hi'}}]},
            }]}],
        }
        self.assertEqual(self.post_signed(incoming).status_code, 200)
        event = WhatsAppWebhookEvent.objects.get()
        self.assertEqual(event.event_type, 'message:text')
        self.assertEqual(event.provider_message_id, 'wamid.incoming')
        unknown = {'object': 'whatsapp_business_account', 'entry': [{'id': 'test-waba', 'changes': [{'field': 'account_update', 'value': {'event': 'ACCOUNT_UPDATE'}}]}]}
        self.assertEqual(self.post_signed(unknown).status_code, 200)
        self.assertEqual(WhatsAppWebhookEvent.objects.count(), 2)
        self.assertTrue(WhatsAppWebhookEvent.objects.filter(event_type='change:ACCOUNT_UPDATE', processed=True).exists())

    def test_malformed_json_is_rejected_and_unknown_json_is_acknowledged(self):
        body = b'{not-json'
        signature = hmac.new(b'test-meta-secret', body, hashlib.sha256).hexdigest()
        malformed = self.client.post(self.url, data=body, content_type='application/json', HTTP_X_HUB_SIGNATURE_256=f'sha256={signature}')
        self.assertEqual(malformed.status_code, 400)
        self.assertEqual(self.post_signed([]).status_code, 200)
        self.assertEqual(WhatsAppWebhookEvent.objects.get().event_type, 'unknown:payload')
