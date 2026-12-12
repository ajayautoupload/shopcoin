from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import ShopkeeperProfile, UserProfile
from notifications.models import WhatsAppMessage, WhatsAppMessageAttempt, WhatsAppWorkerHeartbeat
from shops.models import Shop

User = get_user_model()


class WhatsAppAdminDashboardTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser('wa-admin', 'wa-admin@example.test', 'StrongPass!482')
        self.staff = User.objects.create_user('wa-staff', password='StrongPass!482', is_staff=True)
        self.owner = User.objects.create_user('wa-owner', password='StrongPass!482')
        UserProfile.objects.create(user=self.owner, role=UserProfile.Role.SHOPKEEPER)
        ShopkeeperProfile.objects.create(user=self.owner, phone='9000000011', business_name='WA Shop')
        self.shop = Shop.objects.create(
            owner=self.owner, name='WA Shop', phone='9000000011', address='1 Road',
            city='Pune', state='Maharashtra', pincode='411001', status=Shop.Status.APPROVED,
        )
        self.url = reverse('admin_whatsapp_messages')
        self.client.force_login(self.admin)

    def make_message(self, **kwargs):
        values = {
            'shop': self.shop, 'direction': WhatsAppMessage.Direction.OUTBOUND,
            'recipient_phone': '919876543210', 'message_type': 'TEMPLATE',
            'template_name': 'bill_ready', 'template_language': 'en',
        }
        values.update(kwargs)
        return WhatsAppMessage.objects.create(**values)

    def test_monitoring_is_superuser_only(self):
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 302)
        self.client.force_login(self.staff)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(self.url).status_code, 200)

    def test_statistics_are_aggregated_from_real_messages(self):
        for status in WhatsAppMessage.Status.values:
            self.make_message(status=status)
        response = self.client.get(self.url)
        summary = response.context['summary']
        self.assertEqual(summary['total'], len(WhatsAppMessage.Status.values))
        self.assertEqual(summary['pending'], 1)
        self.assertEqual(summary['sending'], 1)
        self.assertEqual(summary['sent'], 1)
        self.assertEqual(summary['delivered'], 1)
        self.assertEqual(summary['read'], 1)
        self.assertEqual(summary['failed'], 1)
        self.assertEqual(summary['today'], len(WhatsAppMessage.Status.values))

    def test_history_is_paginated_at_25_rows(self):
        for _ in range(26):
            self.make_message()
        response = self.client.get(self.url)
        self.assertEqual(response.context['page_obj'].paginator.count, 26)
        self.assertEqual(len(response.context['message_rows']), 25)
        self.assertContains(response, 'Page 1 of 2')

    def test_status_filter(self):
        self.make_message(status=WhatsAppMessage.Status.READ)
        self.make_message(status=WhatsAppMessage.Status.FAILED)
        response = self.client.get(self.url, {'status': 'READ'})
        self.assertEqual(response.context['page_obj'].paginator.count, 1)

    def test_shop_filter(self):
        self.make_message(shop=None)
        self.make_message(shop=self.shop)
        response = self.client.get(self.url, {'shop': self.shop.pk})
        self.assertEqual(response.context['page_obj'].paginator.count, 1)

    def test_date_range_filter_is_validated(self):
        old_message = self.make_message()
        WhatsAppMessage.objects.filter(pk=old_message.pk).update(created_at=timezone.now() - timedelta(days=3))
        self.make_message()
        response = self.client.get(self.url, {'start': timezone.localdate().isoformat(), 'end': timezone.localdate().isoformat()})
        self.assertEqual(response.context['page_obj'].paginator.count, 1)
        self.assertEqual(self.client.get(self.url, {'start': 'not-a-date'}).status_code, 400)

    def test_message_type_filter(self):
        self.make_message(message_type='UNKNOWN')
        self.make_message(message_type='TEMPLATE')
        response = self.client.get(self.url, {'type': 'TEMPLATE'})
        self.assertEqual(response.context['page_obj'].paginator.count, 1)

    def test_failed_and_manual_review_filters(self):
        self.make_message(status=WhatsAppMessage.Status.FAILED, error_code='META_190')
        self.make_message(status=WhatsAppMessage.Status.FAILED, error_code='HTTP_503', next_retry_at=timezone.now() + timedelta(minutes=1))
        failed = self.client.get(self.url, {'failed': '1'})
        review = self.client.get(self.url, {'manual_review': '1'})
        self.assertEqual(failed.context['page_obj'].paginator.count, 2)
        self.assertEqual(review.context['page_obj'].paginator.count, 1)

    def test_detail_only_exposes_outbound_records(self):
        message = self.make_message()
        self.assertEqual(self.client.get(reverse('admin_whatsapp_detail', args=(message.pk,))).status_code, 200)
        inbound = self.make_message(direction=WhatsAppMessage.Direction.INBOUND)
        self.assertEqual(self.client.get(reverse('admin_whatsapp_detail', args=(inbound.pk,))).status_code, 404)

    @override_settings(WHATSAPP_ACCESS_TOKEN='test-access-secret', META_APP_SECRET='test-app-secret', WHATSAPP_VERIFY_TOKEN='verify-secret')
    def test_detail_masks_secrets_and_customer_phone(self):
        message = self.make_message(
            provider_response={'access_token': 'test-access-secret', 'safe': 'ok'},
            template_parameters={'customer': 'Ajay', 'phone_number': '919876543210'},
            error_details='Credential test-app-secret',
        )
        response = self.client.get(reverse('admin_whatsapp_detail', args=(message.pk,)))
        html = response.content.decode()
        self.assertNotIn('test-access-secret', html)
        self.assertNotIn('test-app-secret', html)
        self.assertNotIn('verify-secret', html)
        self.assertNotIn('919876543210', html)
        self.assertContains(response, '[redacted]')

    def test_manual_retry_queues_only_transient_failures_and_records_initiator(self):
        message = self.make_message(status=WhatsAppMessage.Status.FAILED, error_code='HTTP_503', retry_count=0)
        response = self.client.post(reverse('admin_whatsapp_retry', args=(message.pk,)), {'confirm_retry': 'yes'})
        self.assertRedirects(response, reverse('admin_whatsapp_detail', args=(message.pk,)))
        message.refresh_from_db()
        self.assertLessEqual(message.next_retry_at, timezone.now())
        attempt = message.attempts.get()
        self.assertEqual(attempt.trigger, WhatsAppMessageAttempt.Trigger.ADMIN_RETRY)
        self.assertEqual(attempt.initiated_by, self.admin)

    def test_meta_paid_message_account_error_can_only_be_manually_queued(self):
        message = self.make_message(status=WhatsAppMessage.Status.FAILED, error_code='META_10', retry_count=0)
        response = self.client.post(
            reverse('admin_whatsapp_retry', args=(message.pk,)), {'confirm_retry': 'yes'},
        )
        self.assertRedirects(response, reverse('admin_whatsapp_detail', args=(message.pk,)))
        message.refresh_from_db()
        self.assertLessEqual(message.next_retry_at, timezone.now())
        attempt = message.attempts.get()
        self.assertEqual(attempt.trigger, WhatsAppMessageAttempt.Trigger.ADMIN_RETRY)
        self.assertEqual(attempt.initiated_by, self.admin)

    def test_delivered_and_read_messages_cannot_be_retried(self):
        for status in (WhatsAppMessage.Status.DELIVERED, WhatsAppMessage.Status.READ):
            message = self.make_message(status=status, error_code='HTTP_503')
            response = self.client.post(reverse('admin_whatsapp_retry', args=(message.pk,)), {'confirm_retry': 'yes'})
            self.assertEqual(response.status_code, 400)
            self.assertFalse(message.attempts.exists())

    def test_permanent_and_ambiguous_failures_cannot_be_retried(self):
        for code in ('META_190', 'META_132001', 'AMBIGUOUS_TIMEOUT', 'WORKER_INTERRUPTED_AMBIGUOUS'):
            message = self.make_message(status=WhatsAppMessage.Status.FAILED, error_code=code)
            response = self.client.post(reverse('admin_whatsapp_retry', args=(message.pk,)), {'confirm_retry': 'yes'})
            self.assertEqual(response.status_code, 400)

    @override_settings(WHATSAPP_MAX_RETRIES=1)
    def test_manual_retry_respects_retry_limit(self):
        message = self.make_message(status=WhatsAppMessage.Status.FAILED, error_code='HTTP_503', retry_count=1)
        response = self.client.post(reverse('admin_whatsapp_retry', args=(message.pk,)), {'confirm_retry': 'yes'})
        self.assertEqual(response.status_code, 400)

    def test_duplicate_manual_retry_post_does_not_enqueue_twice(self):
        message = self.make_message(status=WhatsAppMessage.Status.FAILED, error_code='HTTP_503')
        url = reverse('admin_whatsapp_retry', args=(message.pk,))
        self.assertEqual(self.client.post(url, {'confirm_retry': 'yes'}).status_code, 302)
        self.assertEqual(self.client.post(url, {'confirm_retry': 'yes'}).status_code, 400)
        self.assertEqual(message.attempts.filter(outcome=WhatsAppMessageAttempt.Outcome.QUEUED).count(), 1)

    def test_retry_post_requires_csrf(self):
        message = self.make_message(status=WhatsAppMessage.Status.FAILED, error_code='HTTP_503')
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.admin)
        url = reverse('admin_whatsapp_retry', args=(message.pk,))
        self.assertEqual(client.post(url, {'confirm_retry': 'yes'}).status_code, 403)
        detail = client.get(reverse('admin_whatsapp_detail', args=(message.pk,)))
        token = detail.cookies['csrftoken'].value
        accepted = client.post(url, {'confirm_retry': 'yes'}, HTTP_X_CSRFTOKEN=token)
        self.assertEqual(accepted.status_code, 302)

    def test_worker_status_uses_fresh_heartbeat_not_row_existence(self):
        heartbeat = WhatsAppWorkerHeartbeat.objects.create(heartbeat_at=timezone.now())
        active = self.client.get(self.url).context['summary']
        self.assertTrue(active['worker_active'])
        heartbeat.heartbeat_at = timezone.now() - timedelta(hours=1)
        heartbeat.stopped_at = None
        heartbeat.save(update_fields=('heartbeat_at',))
        stale = self.client.get(self.url).context['summary']
        self.assertFalse(stale['worker_active'])
        self.assertIsNotNone(stale['worker_heartbeat'])
        heartbeat.heartbeat_at = timezone.now()
        heartbeat.stopped_at = timezone.now()
        heartbeat.save(update_fields=('heartbeat_at', 'stopped_at'))
        stopped = self.client.get(self.url).context['summary']
        self.assertFalse(stopped['worker_active'])

