import signal
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from io import StringIO
from threading import Barrier
from unittest.mock import Mock, patch

import requests
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import connection, connections
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from accounts.models import CustomerProfile
from shops.models import Shop
from .models import MetaBusinessIntegration, WhatsAppMessage, WhatsAppMessageAttempt
from .meta_integrations import encrypt_access_token
from .whatsapp import queue_template_message
from .whatsapp_worker import claim_outbox_batch, recover_stale_sending


User = get_user_model()


@override_settings(
    WHATSAPP_ACCESS_TOKEN='worker-test-token',
    WHATSAPP_PHONE_NUMBER_ID='1234567890',
    WHATSAPP_MAX_RETRIES=2,
    WHATSAPP_RETRY_BASE_SECONDS=10,
    WHATSAPP_RETRY_MAX_SECONDS=120,
    WHATSAPP_STALE_SENDING_SECONDS=30,
)
class WhatsAppWorkerTests(TestCase):
    def setUp(self):
        owner = User.objects.create_user('worker-owner', password='TestPassword!421')
        user = User.objects.create_user('worker-customer', password='TestPassword!421')
        self.customer = CustomerProfile.objects.create(user=user, phone='+919876543210')
        self.shop = Shop.objects.create(
            owner=owner, name='Worker Shop', phone='+919876543211',
            address='1 Test Road', city='Pune', state='Maharashtra', pincode='411001',
        )
        MetaBusinessIntegration.objects.create(
            shop=self.shop,
            whatsapp_status=MetaBusinessIntegration.ConnectionStatus.CONNECTED,
            whatsapp_phone_number_id='1234567890',
            whatsapp_token_ciphertext=encrypt_access_token('worker-test-token'),
        )
        self.message, _ = queue_template_message(
            recipient=self.customer.phone,
            template_name='bill_ready', language='en_US',
            parameters=['Customer', 'Worker Shop', 'SC-1', '100.00'],
            idempotency_key='worker:test:1', customer=self.customer, shop=self.shop,
        )

    @staticmethod
    def response(status=200, data=None, headers=None):
        response = Mock()
        response.status_code = status
        response.json.return_value = data if data is not None else {'messages': [{'id': 'wamid.worker-ok'}]}
        response.headers = headers or {}
        return response

    @patch('notifications.whatsapp.requests.post')
    def test_successful_outbox_processing_persists_provider_id(self, post):
        post.return_value = self.response()
        call_command('process_whatsapp_outbox', '--once', stdout=StringIO())
        self.message.refresh_from_db()
        self.assertEqual(self.message.status, WhatsAppMessage.Status.SENT)
        self.assertEqual(self.message.provider_message_id, 'wamid.worker-ok')
        self.assertIsNotNone(self.message.last_attempt_at)
        post.assert_called_once()

    @patch('notifications.whatsapp.requests.post')
    def test_temporary_rate_limit_schedules_bounded_retry_and_respects_retry_after(self, post):
        post.return_value = self.response(
            429, {'error': {'message': 'Rate limited', 'code': 80007}}, {'Retry-After': '45'},
        )
        # Anchor retry scheduling to a deterministic instant. Database setup
        # and row-claim latency can otherwise make a valid Retry-After appear
        # to exceed the narrow wall-clock assertion on remote PostgreSQL.
        before = timezone.now()
        with patch('notifications.whatsapp.timezone.now', return_value=before):
            call_command('process_whatsapp_outbox', '--once', stdout=StringIO())
        self.message.refresh_from_db()
        self.assertEqual(self.message.status, WhatsAppMessage.Status.FAILED)
        self.assertEqual(self.message.retry_count, 1)
        self.assertGreaterEqual(self.message.next_retry_at, before + timedelta(seconds=45))
        self.assertLessEqual(self.message.next_retry_at, before + timedelta(seconds=47))
        call_command('process_whatsapp_outbox', '--once', stdout=StringIO())
        self.assertEqual(post.call_count, 1)

    @patch('notifications.whatsapp.requests.post')
    def test_permanent_auth_failure_is_not_retried(self, post):
        post.return_value = self.response(401, {'error': {'message': 'Bad token', 'code': 190}})
        call_command('process_whatsapp_outbox', '--once', stdout=StringIO())
        self.message.refresh_from_db()
        self.assertEqual(self.message.status, WhatsAppMessage.Status.FAILED)
        self.assertEqual(self.message.error_code, 'META_190')
        self.assertEqual(self.message.retry_count, 0)
        self.assertIsNone(self.message.next_retry_at)
        post.assert_called_once()

    @patch('notifications.whatsapp.requests.post')
    def test_paid_message_account_access_error_is_not_automatically_retried(self, post):
        post.return_value = self.response(400, {
            'error': {
                'message': 'Viewer cannot access the provided Paid Message Account',
                'type': 'OAuthException',
                'code': 10,
                'fbtrace_id': 'FTracePaidAccountTest',
            },
        })
        call_command('process_whatsapp_outbox', '--once', stdout=StringIO())
        self.message.refresh_from_db()
        self.assertEqual(self.message.status, WhatsAppMessage.Status.FAILED)
        self.assertEqual(self.message.error_code, 'META_10')
        self.assertEqual(self.message.retry_count, 0)
        self.assertIsNone(self.message.next_retry_at)
        self.assertIn('Paid Message Account', self.message.error_details)
        self.assertEqual(self.message.provider_response['error']['fbtrace_id'], 'FTracePaidAccountTest')
        post.assert_called_once()

    @patch('notifications.whatsapp.requests.post')
    @override_settings(WHATSAPP_MAX_RETRIES=1)
    def test_maximum_retry_limit_stops_scheduling(self, post):
        self.message.status = WhatsAppMessage.Status.FAILED
        self.message.retry_count = 1
        self.message.next_retry_at = timezone.now() - timedelta(seconds=1)
        self.message.save(update_fields=('status', 'retry_count', 'next_retry_at'))
        post.return_value = self.response(503, {'error': {'message': 'Temporary server failure'}})
        call_command('process_whatsapp_outbox', '--once', stdout=StringIO())
        self.message.refresh_from_db()
        self.assertEqual(self.message.retry_count, 1)
        self.assertIsNone(self.message.next_retry_at)
        self.assertEqual(post.call_count, 1)

    def test_concurrent_worker_claim_is_exclusive_and_duplicate_claim_does_not_repeat(self):
        claimed = claim_outbox_batch(batch_size=1)
        claimed_again = claim_outbox_batch(batch_size=1)
        self.assertEqual(claimed, [self.message.pk])
        self.assertEqual(claimed_again, [])
        self.message.refresh_from_db()
        self.assertEqual(self.message.status, WhatsAppMessage.Status.SENDING)

    def test_stale_sending_attempt_is_quarantined_without_automatic_resend(self):
        self.message.status = WhatsAppMessage.Status.SENDING
        self.message.last_attempt_at = timezone.now() - timedelta(minutes=5)
        self.message.save(update_fields=('status', 'last_attempt_at'))
        WhatsAppMessageAttempt.objects.create(
            message=self.message, attempt_number=1,
            outcome=WhatsAppMessageAttempt.Outcome.SENDING,
        )
        self.assertEqual(recover_stale_sending(), 1)
        self.message.refresh_from_db()
        self.assertEqual(self.message.status, WhatsAppMessage.Status.FAILED)
        self.assertEqual(self.message.error_code, 'WORKER_INTERRUPTED_AMBIGUOUS')
        self.assertIsNone(self.message.next_retry_at)
        with patch('notifications.whatsapp.requests.post') as post:
            call_command('process_whatsapp_outbox', '--once', stdout=StringIO())
            post.assert_not_called()

    @patch('notifications.whatsapp.requests.post')
    def test_stale_reserved_message_without_attempt_returns_to_worker_queue(self, post):
        post.return_value = self.response()
        self.message.status = WhatsAppMessage.Status.SENDING
        self.message.status_updated_at = timezone.now() - timedelta(minutes=5)
        self.message.last_attempt_at = timezone.now() - timedelta(minutes=5)
        self.message.save(update_fields=('status', 'status_updated_at', 'last_attempt_at'))
        self.assertEqual(recover_stale_sending(), 1)
        self.message.refresh_from_db()
        self.assertEqual(self.message.status, WhatsAppMessage.Status.PENDING)
        self.assertIsNone(self.message.last_attempt_at)
        call_command('process_whatsapp_outbox', '--once', stdout=StringIO())
        self.message.refresh_from_db()
        self.assertEqual(self.message.status, WhatsAppMessage.Status.SENT)
        post.assert_called_once()

    @patch('notifications.whatsapp.requests.post')
    def test_delivered_and_read_messages_are_never_resent(self, post):
        for status in (WhatsAppMessage.Status.DELIVERED, WhatsAppMessage.Status.READ):
            self.message.status = status
            self.message.next_retry_at = timezone.now() - timedelta(seconds=1)
            self.message.save(update_fields=('status', 'next_retry_at'))
            call_command('process_whatsapp_outbox', '--once', stdout=StringIO())
        post.assert_not_called()

    @patch('notifications.whatsapp.requests.post')
    def test_ambiguous_timeout_is_quarantined_and_not_retried(self, post):
        post.side_effect = requests.ReadTimeout()
        call_command('process_whatsapp_outbox', '--once', stdout=StringIO())
        self.message.refresh_from_db()
        self.assertEqual(self.message.error_code, 'AMBIGUOUS_TIMEOUT')
        self.assertEqual(self.message.retry_count, 0)
        self.assertIsNone(self.message.next_retry_at)
        call_command('process_whatsapp_outbox', '--once', stdout=StringIO())
        self.assertEqual(post.call_count, 1)


class WhatsAppWorkerConcurrencyTests(TransactionTestCase):
    reset_sequences = True

    def test_claims_use_database_guard_across_sequential_worker_processes(self):
        owner = User.objects.create_user('worker-concurrent-owner', password='TestPassword!421')
        user = User.objects.create_user('worker-concurrent-customer', password='TestPassword!421')
        customer = CustomerProfile.objects.create(user=user, phone='+919876543212')
        shop = Shop.objects.create(
            owner=owner, name='Concurrent Worker Shop', phone='+919876543213',
            address='1 Test Road', city='Pune', state='Maharashtra', pincode='411001',
        )
        message, _ = queue_template_message(
            recipient=customer.phone, template_name='bill_ready', language='en_US',
            parameters=['Customer'], idempotency_key='worker:concurrent:1', customer=customer, shop=shop,
        )
        self.assertEqual(claim_outbox_batch(batch_size=1), [message.pk])
        self.assertEqual(claim_outbox_batch(batch_size=1), [])

    @unittest.skipUnless(connection.vendor == 'postgresql', 'SELECT FOR UPDATE SKIP LOCKED concurrency requires PostgreSQL.')
    def test_two_postgresql_workers_cannot_claim_the_same_message(self):
        owner = User.objects.create_user('worker-parallel-owner', password='TestPassword!421')
        user = User.objects.create_user('worker-parallel-customer', password='TestPassword!421')
        customer = CustomerProfile.objects.create(user=user, phone='+919876543214')
        shop = Shop.objects.create(
            owner=owner, name='Parallel Worker Shop', phone='+919876543215',
            address='1 Test Road', city='Pune', state='Maharashtra', pincode='411001',
        )
        message, _ = queue_template_message(
            recipient=customer.phone, template_name='bill_ready', language='en_US',
            parameters=['Customer'], idempotency_key='worker:parallel:1', customer=customer, shop=shop,
        )
        start = Barrier(2)

        def claim_in_worker():
            connections.close_all()
            try:
                start.wait(timeout=5)
                return claim_outbox_batch(batch_size=1)
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(lambda _index: claim_in_worker(), range(2)))
        flattened = [message_id for result in results for message_id in result]
        self.assertEqual(flattened, [message.pk])


class WhatsAppWorkerShutdownTests(TestCase):
    @patch('notifications.management.commands.process_whatsapp_outbox.recover_stale_sending', return_value=0)
    @patch('notifications.management.commands.process_whatsapp_outbox.claim_outbox_batch', return_value=[11, 12])
    @patch('notifications.management.commands.process_whatsapp_outbox.process_claimed_message')
    @patch('notifications.management.commands.process_whatsapp_outbox.release_unstarted_claims')
    def test_sigterm_stops_after_current_send_and_releases_unstarted_batch(self, release, process, claim, recover):
        process.side_effect = lambda _message_id: signal.raise_signal(signal.SIGTERM)
        call_command('process_whatsapp_outbox', batch_size=2, poll_interval=1, stdout=StringIO())
        process.assert_called_once_with(11)
        release.assert_called_once_with([12])
