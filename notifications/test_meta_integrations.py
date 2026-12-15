import json
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from accounts.models import UserProfile
from shops.models import Shop

from .meta_integrations import (
    MetaIntegrationError,
    decrypt_access_token,
    encrypt_access_token,
    get_whatsapp_credentials,
)
from .models import MetaBusinessIntegration


META_SETTINGS = {
    'META_APP_ID': 'test-public-app-id',
    'META_APP_SECRET': 'test-app-secret',
    'META_GRAPH_API_VERSION': 'v27.0',
    'INSTAGRAM_REDIRECT_URI': 'https://shopcoin.test/shopkeeper/integrations/instagram/callback/',
    'WHATSAPP_EMBEDDED_SIGNUP_CONFIG_ID': 'test-public-config-id',
}


@override_settings(**META_SETTINGS)
@override_settings(PASSWORD_HASHERS=('django.contrib.auth.hashers.MD5PasswordHasher',))
class PerShopMetaIntegrationTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.owner_a = User.objects.create_user('meta-owner-a', password='StrongPassword!451')
        self.owner_b = User.objects.create_user('meta-owner-b', password='StrongPassword!452')
        UserProfile.objects.create(user=self.owner_a, role=UserProfile.Role.SHOPKEEPER)
        UserProfile.objects.create(user=self.owner_b, role=UserProfile.Role.SHOPKEEPER)
        self.shop_a = self.make_shop(self.owner_a, 'Meta Shop A', '+919876540001')
        self.shop_b = self.make_shop(self.owner_b, 'Meta Shop B', '+919876540002')
        self.client.force_login(self.owner_a)

    @staticmethod
    def make_shop(owner, name, phone):
        return Shop.objects.create(
            owner=owner, name=name, phone=phone, address='1 Test Street',
            city='Pune', state='Maharashtra', pincode='411001',
        )

    def _instagram_state(self, shop):
        response = self.client.post(reverse('shops:instagram_connect_start', args=[shop.pk]))
        self.assertEqual(response.status_code, 302)
        query = parse_qs(urlsplit(response['Location']).query)
        return query['state'][0]

    def test_tokens_are_authenticated_ciphertext_at_rest(self):
        encrypted = encrypt_access_token('private-meta-token-value')
        self.assertNotEqual(encrypted, 'private-meta-token-value')
        self.assertNotIn('private-meta-token-value', encrypted)
        self.assertEqual(decrypt_access_token(encrypted), 'private-meta-token-value')
        with self.assertRaises(MetaIntegrationError):
            decrypt_access_token('not-valid-ciphertext')

    def test_shop_a_and_shop_b_credentials_are_isolated(self):
        integration_a = MetaBusinessIntegration.objects.create(
            shop=self.shop_a,
            whatsapp_status=MetaBusinessIntegration.ConnectionStatus.CONNECTED,
            whatsapp_phone_number_id='111111111111111',
            whatsapp_token_ciphertext=encrypt_access_token('shop-a-secret-token'),
        )
        MetaBusinessIntegration.objects.create(
            shop=self.shop_b,
            whatsapp_status=MetaBusinessIntegration.ConnectionStatus.CONNECTED,
            whatsapp_phone_number_id='222222222222222',
            whatsapp_token_ciphertext=encrypt_access_token('shop-b-secret-token'),
        )
        token_a, phone_a = get_whatsapp_credentials(self.shop_a)
        token_b, phone_b = get_whatsapp_credentials(self.shop_b)
        self.assertEqual((token_a, phone_a), ('shop-a-secret-token', '111111111111111'))
        self.assertEqual((token_b, phone_b), ('shop-b-secret-token', '222222222222222'))
        self.assertNotEqual(token_a, token_b)
        self.assertNotIn(token_a, str(integration_a))

    def test_other_shopkeeper_cannot_view_shop_integration_page(self):
        self.client.force_login(self.owner_b)
        response = self.client.get(reverse('shops:meta_integrations', args=[self.shop_a.pk]))
        self.assertEqual(response.status_code, 404)

    def test_dashboard_shows_not_configured_instead_of_fake_connected_state(self):
        with override_settings(META_APP_ID='', META_APP_SECRET='', INSTAGRAM_REDIRECT_URI='', WHATSAPP_EMBEDDED_SIGNUP_CONFIG_ID=''):
            response = self.client.get(reverse('shops:meta_integrations', args=[self.shop_a.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Meta App ID')
        self.assertContains(response, 'Not connected')
        self.assertNotContains(response, 'Connected and reachable')
        self.assertNotContains(response, 'whatsapp_token_ciphertext')

    def test_instagram_start_has_state_and_only_supported_basic_scope(self):
        response = self.client.post(reverse('shops:instagram_connect_start', args=[self.shop_a.pk]))
        self.assertEqual(response.status_code, 302)
        parsed = parse_qs(urlsplit(response['Location']).query)
        self.assertEqual(parsed['scope'], ['instagram_business_basic'])
        self.assertTrue(parsed['state'][0])
        self.assertEqual(parsed['redirect_uri'], [META_SETTINGS['INSTAGRAM_REDIRECT_URI']])

    @patch('notifications.meta_views.complete_instagram_oauth')
    def test_instagram_callback_success_stores_only_encrypted_token_for_state_shop(self, complete):
        state = self._instagram_state(self.shop_a)
        complete.return_value = {
            'token': 'instagram-private-token', 'account_id': 'ig-a-123',
            'username': 'shop_a_ig', 'expires_at': None,
        }
        response = self.client.get(reverse('shops:instagram_callback'), {'state': state, 'code': 'oauth-code'})
        self.assertRedirects(response, reverse('shops:meta_integrations', args=[self.shop_a.pk]), fetch_redirect_response=False)
        integration = MetaBusinessIntegration.objects.get(shop=self.shop_a)
        self.assertEqual(integration.instagram_status, MetaBusinessIntegration.ConnectionStatus.CONNECTED)
        self.assertEqual(integration.instagram_username, 'shop_a_ig')
        self.assertNotEqual(integration.instagram_token_ciphertext, 'instagram-private-token')
        self.assertEqual(decrypt_access_token(integration.instagram_token_ciphertext), 'instagram-private-token')
        self.assertFalse(MetaBusinessIntegration.objects.filter(shop=self.shop_b).exists())

    @patch('notifications.meta_views.complete_instagram_oauth')
    def test_invalid_instagram_state_never_calls_meta_or_creates_connection(self, complete):
        response = self.client.get(reverse('shops:instagram_callback'), {'state': 'invalid', 'code': 'oauth-code'})
        self.assertRedirects(response, reverse('shops:dashboard'), fetch_redirect_response=False)
        complete.assert_not_called()
        self.assertFalse(MetaBusinessIntegration.objects.exists())

    def test_instagram_authorization_denial_keeps_existing_account(self):
        encrypted = encrypt_access_token('preserved-instagram-token')
        MetaBusinessIntegration.objects.create(
            shop=self.shop_a, instagram_status=MetaBusinessIntegration.ConnectionStatus.CONNECTED,
            instagram_username='existing_ig', instagram_token_ciphertext=encrypted,
        )
        state = self._instagram_state(self.shop_a)
        self.client.get(reverse('shops:instagram_callback'), {'state': state, 'error': 'access_denied'})
        integration = MetaBusinessIntegration.objects.get(shop=self.shop_a)
        self.assertEqual(integration.instagram_status, MetaBusinessIntegration.ConnectionStatus.CONNECTED)
        self.assertEqual(integration.instagram_token_ciphertext, encrypted)

    @patch('notifications.meta_views.complete_instagram_oauth', side_effect=MetaIntegrationError('META_400', 'Safe error.'))
    def test_instagram_reconnect_failure_preserves_existing_account(self, _complete):
        old_token = encrypt_access_token('still-valid-old-token')
        MetaBusinessIntegration.objects.create(
            shop=self.shop_a, instagram_status=MetaBusinessIntegration.ConnectionStatus.CONNECTED,
            instagram_account_id='old-ig', instagram_username='old_shop_account',
            instagram_token_ciphertext=old_token,
        )
        state = self._instagram_state(self.shop_a)
        self.client.get(reverse('shops:instagram_callback'), {'state': state, 'code': 'bad-code'})
        integration = MetaBusinessIntegration.objects.get(shop=self.shop_a)
        self.assertEqual(integration.instagram_username, 'old_shop_account')
        self.assertEqual(integration.instagram_token_ciphertext, old_token)

    def test_disconnect_is_post_only_and_clears_only_selected_shop_platform(self):
        integration = MetaBusinessIntegration.objects.create(
            shop=self.shop_a,
            instagram_status=MetaBusinessIntegration.ConnectionStatus.CONNECTED,
            instagram_username='shop_a', instagram_token_ciphertext=encrypt_access_token('ig-token'),
            whatsapp_status=MetaBusinessIntegration.ConnectionStatus.CONNECTED,
            whatsapp_phone_number_id='123456789',
            whatsapp_token_ciphertext=encrypt_access_token('wa-token'),
        )
        url = reverse('shops:meta_disconnect', args=[self.shop_a.pk, 'instagram'])
        self.assertEqual(self.client.get(url).status_code, 405)
        self.client.post(url)
        integration.refresh_from_db()
        self.assertEqual(integration.instagram_status, MetaBusinessIntegration.ConnectionStatus.DISCONNECTED)
        self.assertEqual(integration.instagram_token_ciphertext, '')
        self.assertEqual(integration.whatsapp_status, MetaBusinessIntegration.ConnectionStatus.CONNECTED)
        self.assertEqual(decrypt_access_token(integration.whatsapp_token_ciphertext), 'wa-token')

    def test_whatsapp_disconnect_clears_that_shops_credential(self):
        integration = MetaBusinessIntegration.objects.create(
            shop=self.shop_a,
            whatsapp_status=MetaBusinessIntegration.ConnectionStatus.CONNECTED,
            whatsapp_phone_number_id='123456789',
            whatsapp_token_ciphertext=encrypt_access_token('wa-token'),
        )
        self.client.post(reverse('shops:meta_disconnect', args=[self.shop_a.pk, 'whatsapp']))
        integration.refresh_from_db()
        self.assertEqual(integration.whatsapp_status, MetaBusinessIntegration.ConnectionStatus.DISCONNECTED)
        self.assertEqual(integration.whatsapp_token_ciphertext, '')
        self.assertEqual(integration.whatsapp_phone_number_id, '')

    def test_whatsapp_signup_start_requires_server_configuration(self):
        with override_settings(WHATSAPP_EMBEDDED_SIGNUP_CONFIG_ID=''):
            response = self.client.post(reverse('shops:whatsapp_signup_start', args=[self.shop_a.pk]))
        self.assertEqual(response.status_code, 503)
        self.assertFalse(MetaBusinessIntegration.objects.exists())

    def test_whatsapp_signup_start_returns_session_state_and_public_app_ids(self):
        response = self.client.post(reverse('shops:whatsapp_signup_start', args=[self.shop_a.pk]))
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data['state'])
        self.assertEqual(data['app_id'], META_SETTINGS['META_APP_ID'])
        self.assertEqual(data['config_id'], META_SETTINGS['WHATSAPP_EMBEDDED_SIGNUP_CONFIG_ID'])
        self.assertNotIn('secret', json.dumps(data).lower())

    @patch('notifications.meta_views.exchange_whatsapp_signup_code')
    def test_whatsapp_completion_verifies_assets_and_stores_encrypted_token(self, exchange):
        start = self.client.post(reverse('shops:whatsapp_signup_start', args=[self.shop_a.pk])).json()
        exchange.return_value = {
            'token': 'whatsapp-private-token',
            'phone_number_id': '555555555555555',
            'business_account_id': '666666666666666',
            'display_phone': '+1 555-0100', 'business_name': 'Shop A WA', 'expires_at': None,
        }
        response = self.client.post(
            reverse('shops:whatsapp_signup_complete'),
            data=json.dumps({
                'state': start['state'], 'code': 'one-time-code',
                'business_account_id': '666666666666666', 'phone_number_id': '555555555555555',
            }), content_type='application/json',
        )
        self.assertEqual(response.status_code, 200)
        integration = MetaBusinessIntegration.objects.get(shop=self.shop_a)
        self.assertEqual(integration.whatsapp_status, MetaBusinessIntegration.ConnectionStatus.CONNECTED)
        self.assertEqual(integration.whatsapp_phone_number_id, '555555555555555')
        self.assertNotEqual(integration.whatsapp_token_ciphertext, 'whatsapp-private-token')
        self.assertEqual(decrypt_access_token(integration.whatsapp_token_ciphertext), 'whatsapp-private-token')
        self.assertFalse(MetaBusinessIntegration.objects.filter(shop=self.shop_b).exists())

    @patch('notifications.meta_views.exchange_whatsapp_signup_code')
    def test_whatsapp_invalid_state_and_wrong_assets_do_not_connect(self, exchange):
        response = self.client.post(
            reverse('shops:whatsapp_signup_complete'),
            data=json.dumps({'state': 'bad', 'code': 'code', 'business_account_id': '123', 'phone_number_id': '456'}),
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 400)
        exchange.assert_not_called()
        start = self.client.post(reverse('shops:whatsapp_signup_start', args=[self.shop_a.pk])).json()
        exchange.side_effect = MetaIntegrationError('WHATSAPP_ASSET_MISMATCH', 'safe')
        response = self.client.post(
            reverse('shops:whatsapp_signup_complete'),
            data=json.dumps({'state': start['state'], 'code': 'code', 'business_account_id': '123', 'phone_number_id': '456'}),
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 400)
        self.assertFalse(MetaBusinessIntegration.objects.exists())

    def test_csrf_is_required_for_shop_connection_actions(self):
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.owner_a)
        response = csrf_client.post(reverse('shops:instagram_connect_start', args=[self.shop_a.pk]))
        self.assertEqual(response.status_code, 403)

    def test_expired_instagram_health_requires_reconnect_without_api_call(self):
        from django.utils import timezone
        from datetime import timedelta
        from .meta_integrations import check_instagram_health
        integration = MetaBusinessIntegration.objects.create(
            shop=self.shop_a,
            instagram_status=MetaBusinessIntegration.ConnectionStatus.CONNECTED,
            instagram_token_ciphertext=encrypt_access_token('expired-ig-token'),
            instagram_token_expires_at=timezone.now() - timedelta(seconds=1),
        )
        with patch('notifications.meta_integrations._request_json') as call:
            healthy, status = check_instagram_health(integration)
        self.assertFalse(healthy)
        self.assertIn('expired', status)
        call.assert_not_called()
        integration.refresh_from_db()
        self.assertEqual(integration.instagram_status, MetaBusinessIntegration.ConnectionStatus.REAUTH_REQUIRED)
