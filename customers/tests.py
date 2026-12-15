from io import BytesIO
from datetime import date, timedelta
from decimal import Decimal
from tempfile import gettempdir
from unittest.mock import patch
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, TransactionTestCase, override_settings, skipUnlessDBFeature
from django.utils import timezone
from django.urls import reverse
from accounts.models import CustomerProfile, UserProfile
from wallet.models import CoinLedger, CoinRule, CoinValue, Wallet
from offers.models import ShopAd, ShopOffer
from shops.models import Product, Shop
from transactions.models import Credit
from .services import connect_customer_to_shop
from notifications.models import InAppNotification

User = get_user_model()


class CustomerShopExperienceTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user('buyer', password='StrongPass!482', email='buyer@example.com', first_name='Rahul')
        UserProfile.objects.create(user=self.user, role=UserProfile.Role.CUSTOMER)
        self.profile = CustomerProfile.objects.create(user=self.user, phone='9876543210')
        self.shop = self.make_shop('ABC Fashion', 'abc-fashion')
        self.other_shop = self.make_shop('XYZ Fashion', 'xyz-fashion')
        self.product = Product.objects.create(shop=self.shop, name='Linen Shirt', slug='linen-shirt', price='999.00', discount_price='799.00', category='Shirts', sizes='S, M, L', colors='Blue', stock=4, is_new=True)
        self.other_product = Product.objects.create(shop=self.other_shop, name='Other Shirt', slug='other-shirt', price='1000.00')
        self.client.force_login(self.user)

    def make_shop(self, name, slug):
        owner = User.objects.create_user(f'owner-{slug}', password='StrongPass!482')
        UserProfile.objects.create(user=owner, role=UserProfile.Role.SHOPKEEPER)
        from accounts.models import ShopkeeperProfile
        ShopkeeperProfile.objects.create(user=owner, phone='9111111111')
        return Shop.objects.create(
            owner=owner, name=name, slug=slug, phone='9876543210', address='10 Main Road',
            city='Pune', state='Maharashtra', pincode='411001', status=Shop.Status.APPROVED,
        )

    def test_customer_can_only_be_connected_to_one_shop(self):
        connect_customer_to_shop(self.profile, self.shop)
        with self.assertRaisesMessage(ValidationError, 'You are already connected to ABC Fashion'):
            connect_customer_to_shop(self.profile, self.other_shop)
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.connected_shop, self.shop)

    def test_customer_can_explicitly_opt_in_to_whatsapp_bill_updates(self):
        response = self.client.post(reverse('customers:edit_profile'), {
            'first_name': 'Rahul', 'last_name': 'Buyer', 'email': 'buyer@example.com',
            'phone': self.profile.phone, 'address': '', 'city': '', 'state': '', 'pincode': '',
            'notifications_enabled': 'on', 'whatsapp_consent': 'on',
        })
        self.assertEqual(response.status_code, 302)
        self.profile.refresh_from_db()
        self.assertTrue(self.profile.whatsapp_consent)
        self.assertIsNotNone(self.profile.whatsapp_consent_at)
        self.assertEqual(self.profile.whatsapp_consent_source, 'customer_profile')

    def test_whatsapp_consent_checkbox_is_separate_from_generic_notifications(self):
        self.profile.notifications_enabled = False
        self.profile.save(update_fields=('notifications_enabled',))
        response = self.client.post(reverse('customers:edit_profile'), {
            'first_name': 'Rahul', 'last_name': '', 'email': 'buyer@example.com',
            'phone': self.profile.phone, 'address': '', 'city': '', 'state': '', 'pincode': '',
            'notifications_enabled': 'on',
        })
        self.assertEqual(response.status_code, 302)
        self.profile.refresh_from_db()
        self.assertTrue(self.profile.notifications_enabled)
        self.assertFalse(self.profile.whatsapp_consent)

    def test_shopkeeper_connection_request_cannot_move_customer_to_second_shop(self):
        connect_customer_to_shop(self.profile, self.shop)
        self.client.force_login(self.other_shop.owner)
        response = self.client.post(reverse('shops:customer_create'), {
            'name': 'Copy Customer', 'phone': self.profile.phone, 'password': 'StrongPass!482',
            'confirm_password': 'StrongPass!482',
        })
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'This mobile number is already registered with another shop.')
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.connected_shop, self.shop)

    def test_customer_home_shows_connected_shop_and_only_its_products_and_offers(self):
        connect_customer_to_shop(self.profile, self.shop)
        own_offer = ShopOffer.objects.create(shop=self.shop, title='Winter collection', badge='20% OFF')
        ShopOffer.objects.create(shop=self.other_shop, title='Other shop offer', badge='50% OFF')
        today = timezone.localdate()
        ShopAd.objects.create(shop=self.shop, image='', title='Connected shop ad', description='Sample ad', offer_text='20% OFF', start_date=today, end_date=today + timedelta(days=5), is_active=True)
        ShopAd.objects.create(shop=self.other_shop, image='', title='Other shop ad', description='Not for this customer', start_date=today, end_date=today + timedelta(days=5), is_active=True)
        response = self.client.get(reverse('customers:dashboard'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'ABC Fashion')
        self.assertContains(response, self.product.name)
        self.assertContains(response, own_offer.title)
        self.assertContains(response, 'Connected shop ad')
        self.assertNotContains(response, self.other_product.name)
        self.assertNotContains(response, 'Other shop offer')
        self.assertNotContains(response, 'Other shop ad')
        self.assertNotContains(response, 'Nearby Shops')

    def test_expired_and_inactive_shop_ads_are_not_shown(self):
        connect_customer_to_shop(self.profile, self.shop)
        today = timezone.localdate()
        ShopAd.objects.create(shop=self.shop, image='', title='Expired sale', description='Expired', start_date=today - timedelta(days=6), end_date=today - timedelta(days=1), is_active=True)
        ShopAd.objects.create(shop=self.shop, image='', title='Inactive sale', description='Inactive', start_date=today, end_date=today + timedelta(days=5), is_active=False)
        ShopAd.objects.create(shop=self.shop, image='', title='Current sale', description='Current', start_date=today, end_date=today + timedelta(days=5), is_active=True)
        response = self.client.get(reverse('customers:dashboard'))
        self.assertContains(response, 'Current sale')
        self.assertNotContains(response, 'Expired sale')
        self.assertNotContains(response, 'Inactive sale')

    def test_customer_shop_page_lists_only_connected_shop_products(self):
        connect_customer_to_shop(self.profile, self.shop)
        response = self.client.get(reverse('customers:shop'))
        self.assertContains(response, self.product.name)
        self.assertNotContains(response, self.other_product.name)
        self.assertContains(response, 'ABC Fashion')

    def test_customer_coin_rules_only_show_connected_shop_rules(self):
        connect_customer_to_shop(self.profile, self.shop)
        CoinRule.objects.create(shop=self.shop, purchase_amount='500.00', coins_awarded=5)
        CoinRule.objects.create(shop=self.other_shop, purchase_amount='100.00', coins_awarded=99)
        response = self.client.get(reverse('customers:coin_rules'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Bills below ₹1,000 earn no purchase coins')
        self.assertContains(response, '₹10.00')
        self.assertContains(response, 'Total coin value')
        self.assertEqual([slab['coins_earned'] for slab in response.context['rule_slabs']], [10, 50, 100])
        self.assertEqual([slab['total_value'] for slab in response.context['rule_slabs']], [Decimal('100.00'), Decimal('600.00'), Decimal('1500.00')])
        self.assertContains(response, '₹100.00')
        self.assertContains(response, '₹600.00')
        self.assertNotContains(response, 'Earn 99 coins')

    def test_direct_product_url_cannot_access_another_shops_product(self):
        connect_customer_to_shop(self.profile, self.shop)
        response = self.client.get(reverse('customers:product_detail', args=[self.other_product.slug]))
        self.assertEqual(response.status_code, 404)
        self.assertEqual(self.client.get(reverse('customers:product_detail', args=[self.product.slug])).status_code, 200)

    def test_product_detail_shows_product_information(self):
        connect_customer_to_shop(self.profile, self.shop)
        response = self.client.get(reverse('customers:product_detail', args=[self.product.slug]))
        self.assertContains(response, '₹799.00')
        self.assertContains(response, 'S, M, L')
        self.assertContains(response, 'Blue')
        self.assertContains(response, 'In stock')

    def test_dashboard_wallet_and_shop_pages_load(self):
        connect_customer_to_shop(self.profile, self.shop)
        for name in ('customers:dashboard', 'customers:wallet', 'customers:shop'):
            self.assertEqual(self.client.get(reverse(name)).status_code, 200)

    def test_customer_dashboard_hides_header_messages_button_but_keeps_navigation_chat(self):
        connect_customer_to_shop(self.profile, self.shop)
        response = self.client.get(reverse('customers:dashboard'))
        html = response.content.decode()
        welcome = html.split('<header class="customer-welcome">', 1)[1].split('</header>', 1)[0]
        self.assertNotIn('Messages', welcome)
        self.assertContains(response, '>Chat</span>')
        self.assertContains(response, 'data-navigation-loader')

    def test_customer_profile_links_and_developer_details_are_available(self):
        response = self.client.get(reverse('customers:profile'))
        self.assertContains(response, 'Notification settings')
        self.assertContains(response, 'Privacy settings')
        self.assertContains(response, 'Delete Account')
        self.assertContains(response, 'Developer Details')
        developer = self.client.get(reverse('customers:developer_details'))
        self.assertEqual(developer.status_code, 200)
        self.assertContains(developer, 'No published version is configured')

    def test_customer_information_pages_have_content_not_generic_placeholder(self):
        for route in ('customers:about', 'customers:terms', 'customers:privacy_policy', 'customers:help'):
            response = self.client.get(reverse(route))
            self.assertEqual(response.status_code, 200)
            self.assertNotContains(response, 'coming in a future phase')
        self.assertContains(self.client.get(reverse('customers:terms')), 'Draft for review')
        self.assertContains(self.client.get(reverse('customers:privacy_policy')), 'Draft for review')

    def test_customer_credit_page_summarizes_all_owned_shop_records_and_history(self):
        credit = Credit.objects.create(shop=self.shop, customer=self.profile, original_amount='500.00', paid_amount='125.00', description='School clothes')
        other_shop_credit = Credit.objects.create(shop=self.other_shop, customer=self.profile, original_amount='250.00', paid_amount='0.00')
        Credit.objects.create(shop=self.other_shop, customer=self.profile, original_amount='75.00', paid_amount='75.00', status=Credit.Status.PAID)
        response = self.client.get(reverse('customers:credit'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['total_original'], Decimal('825.00'))
        self.assertEqual(response.context['total_paid'], Decimal('200.00'))
        self.assertEqual(response.context['total_remaining'], Decimal('625.00'))
        self.assertContains(response, self.shop.name)
        self.assertContains(response, self.other_shop.name)
        self.assertContains(response, 'School clothes')
        self.assertEqual(credit.pk, response.context['credits'].get(pk=credit.pk).pk)
        self.assertEqual(other_shop_credit.pk, response.context['credits'].get(pk=other_shop_credit.pk).pk)

    def test_customer_credit_page_explicitly_reports_no_outstanding(self):
        response = self.client.get(reverse('customers:credit'))
        self.assertContains(response, 'No Outstanding Credit')

    def test_bottom_navigation_marks_current_customer_page_active(self):
        response = self.client.get(reverse('customers:wallet'))
        self.assertContains(response, 'Wallet</span></a>')
        self.assertContains(response, 'class="active" href="/customer/wallet/"')
        self.assertContains(response, '>Shop</span>')
        self.assertNotContains(response, '>Rewards</span>')
        self.assertContains(response, 'Coin Rules</span>')

    def test_customer_can_update_notification_preferences(self):
        response = self.client.post(reverse('customers:notifications'), {})
        self.assertRedirects(response, reverse('customers:notifications'))
        self.profile.refresh_from_db()
        self.assertFalse(self.profile.notifications_enabled)
        self.assertContains(self.client.get(reverse('customers:privacy')), 'Show my name to my connected shop')

    @override_settings(MEDIA_ROOT=gettempdir())
    def test_customer_can_upload_profile_photo(self):
        from PIL import Image
        connect_customer_to_shop(self.profile, self.shop)
        image_data = BytesIO()
        Image.new('RGB', (2, 2), color='green').save(image_data, format='PNG')
        upload = SimpleUploadedFile('profile.png', image_data.getvalue(), content_type='image/png')
        response = self.client.post(reverse('customers:edit_profile'), {
            'first_name': 'Rahul', 'last_name': 'Kumar', 'email': 'buyer@example.com',
            'phone': '9876543210', 'address': '10 Main Road', 'city': 'Pune', 'state': 'Maharashtra',
            'pincode': '411001', 'notifications_enabled': 'on', 'image': upload,
        })
        self.assertRedirects(response, reverse('customers:profile'))
        self.profile.refresh_from_db()
        self.assertTrue(self.profile.image.name.endswith('.png'))
        self.assertContains(self.client.get(reverse('customers:profile')), 'ABC Fashion')


class ProductOrderFlowTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user('order-buyer', password='StrongPass!482', first_name='Buyer')
        UserProfile.objects.create(user=self.user, role=UserProfile.Role.CUSTOMER)
        self.profile = CustomerProfile.objects.create(user=self.user, phone='9876543211')
        self.owner = User.objects.create_user('order-owner', password='StrongPass!482')
        UserProfile.objects.create(user=self.owner, role=UserProfile.Role.SHOPKEEPER)
        from accounts.models import ShopkeeperProfile
        ShopkeeperProfile.objects.create(user=self.owner, phone='9111111112')
        self.shop = Shop.objects.create(owner=self.owner, name='Order Shop', slug='order-shop', phone='9876543210', address='10 Main Road', city='Pune', state='Maharashtra', pincode='411001', status=Shop.Status.APPROVED)
        self.product = Product.objects.create(shop=self.shop, name='Order Shirt', slug='order-shirt', price='250.00', stock=5)
        self.profile.connected_shop = self.shop
        self.profile.save(update_fields=('connected_shop',))
        self.client.force_login(self.user)

    def test_order_deducts_stock_and_notifies_only_product_shopkeeper(self):
        from shops.models import ProductOrder
        with patch('notifications.push.send_web_push') as push:
            with self.captureOnCommitCallbacks(execute=True):
                response = self.client.post(reverse('customers:product_detail', args=[self.product.slug]), {'quantity': '2'})
        self.assertEqual(response.status_code, 302)
        self.product.refresh_from_db()
        order = ProductOrder.objects.get()
        self.assertEqual((order.shop, order.customer, order.product, order.quantity, order.unit_price), (self.shop, self.profile, self.product, 2, Decimal('250.00')))
        self.assertEqual(self.product.stock, 3)
        notification = InAppNotification.objects.get()
        self.assertEqual(notification.user, self.owner)
        push.assert_called_once()
        self.assertEqual(push.call_args.kwargs['user_id'], self.owner.pk)

    def test_insufficient_stock_rejects_order_without_changing_stock(self):
        self.client.post(reverse('customers:product_detail', args=[self.product.slug]), {'quantity': '6'})
        self.product.refresh_from_db()
        from shops.models import ProductOrder
        self.assertEqual(self.product.stock, 5)
        self.assertFalse(ProductOrder.objects.exists())
        self.assertFalse(InAppNotification.objects.exists())

    def test_gallery_upload_supports_ten_images(self):
        from io import BytesIO
        from PIL import Image
        from django.core.files.uploadedfile import SimpleUploadedFile
        from shops.models import ProductImage
        files = []
        for index in range(10):
            stream = BytesIO()
            Image.new('RGB', (3, 3), color='green').save(stream, format='PNG')
            files.append(SimpleUploadedFile(f'{index}.png', stream.getvalue(), content_type='image/png'))
        self.client.logout()
        self.client.force_login(self.owner)
        payload = {'name':'Gallery Item','price':'100.00','stock':'4','gallery_images':files}
        with override_settings(MEDIA_ROOT=gettempdir()):
            response = self.client.post(reverse('shops:product_create'), payload)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(ProductImage.objects.filter(product__name='Gallery Item').count(), 10)

    def test_color_variant_link_and_order_use_related_product(self):
        from shops.models import ProductOrder, ProductVariant
        blue = Product.objects.create(shop=self.shop, name='Blue Shirt', slug='blue-shirt', price='300.00', stock=2)
        variant = ProductVariant.objects.create(product=self.product, color_name='Blue', variant_product=blue)
        self.client.force_login(self.user)
        page = self.client.get(reverse('customers:product_detail', args=[blue.slug]))
        self.assertContains(page, f'variant_id={variant.pk}')
        response = self.client.post(reverse('customers:product_detail', args=[blue.slug]), {'quantity': '1', 'variant_id': variant.pk})
        self.assertEqual(response.status_code, 302)
        order = ProductOrder.objects.get()
        blue.refresh_from_db()
        self.assertEqual((order.product, order.variant, blue.stock), (blue, variant, 1))

    def test_shopkeeper_orders_are_isolated_and_gallery_can_reorder_and_delete(self):
        from shops.models import ProductImage, ProductOrder
        other_owner = User.objects.create_user('order-other-owner', password='StrongPass!482')
        UserProfile.objects.create(user=other_owner, role=UserProfile.Role.SHOPKEEPER)
        from accounts.models import ShopkeeperProfile
        ShopkeeperProfile.objects.create(user=other_owner, phone='9111111113')
        other_shop = Shop.objects.create(owner=other_owner, name='Other Orders', slug='other-orders', phone='9876543213', address='10 Main Road', city='Pune', state='Maharashtra', pincode='411001', status=Shop.Status.APPROVED)
        other_product = Product.objects.create(shop=other_shop, name='Private Item', slug='private-item', price='50.00', stock=1)
        ProductOrder.objects.create(shop=other_shop, customer=self.profile, product=other_product, quantity=1, unit_price=other_product.price)
        ProductOrder.objects.create(shop=self.shop, customer=self.profile, product=self.product, quantity=1, unit_price=self.product.price)
        self.client.force_login(self.owner)
        listing = self.client.get(reverse('shops:product_orders'))
        self.assertContains(listing, 'Order Shirt')
        self.assertNotContains(listing, 'Private Item')
        first = ProductImage.objects.create(product=self.product, image='products/gallery/a.png', position=0)
        second = ProductImage.objects.create(product=self.product, image='products/gallery/b.png', position=1)
        self.client.post(reverse('shops:product_image_manage', args=[self.product.pk]), {'action':'reorder', 'image_ids':[second.pk, first.pk]})
        first.refresh_from_db(); second.refresh_from_db()
        self.assertEqual((second.position, first.position), (0, 1))
        self.client.post(reverse('shops:product_image_manage', args=[self.product.pk]), {'action':'delete', 'image_id':first.pk})
        self.assertFalse(ProductImage.objects.filter(pk=first.pk).exists())


@skipUnlessDBFeature('has_select_for_update')
class ConcurrentProductOrderTests(TransactionTestCase):
    reset_sequences = True

    def setUp(self):
        self.owner = User.objects.create_user('concurrent-order-owner', password='StrongPass!482')
        UserProfile.objects.create(user=self.owner, role=UserProfile.Role.SHOPKEEPER)
        from accounts.models import ShopkeeperProfile
        ShopkeeperProfile.objects.create(user=self.owner, phone='9111111188')
        self.shop = Shop.objects.create(owner=self.owner, name='Concurrent Shop', slug='concurrent-shop', phone='9876543218', address='10 Main Road', city='Pune', state='Maharashtra', pincode='411001', status=Shop.Status.APPROVED)
        self.product = Product.objects.create(shop=self.shop, name='Last Item', slug='last-item', price='100.00', stock=1)
        self.clients = []
        for index in range(2):
            user = User.objects.create_user(f'concurrent-buyer-{index}', password='StrongPass!482')
            UserProfile.objects.create(user=user, role=UserProfile.Role.CUSTOMER)
            profile = CustomerProfile.objects.create(user=user, phone=f'98765432{index:02d}', connected_shop=self.shop)
            from django.test import Client
            client = Client()
            client.force_login(user)
            self.clients.append((client, profile))

    def test_two_customers_compete_for_last_unit_without_oversell(self):
        import threading
        from django.db import close_old_connections
        from notifications.models import InAppNotification
        from shops.models import ProductOrder
        barrier = threading.Barrier(2)
        results = []
        errors = []

        def purchase(client):
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                response = client.post(reverse('customers:product_detail', args=[self.product.slug]), {'quantity': '1'})
                results.append(response.status_code)
            except Exception as error:
                errors.append(type(error).__name__)
            finally:
                close_old_connections()

        with patch('notifications.push.send_web_push') as push:
            threads = [threading.Thread(target=purchase, args=(client,)) for client, _ in self.clients]
            for thread in threads: thread.start()
            for thread in threads: thread.join(timeout=30)

        self.assertFalse(any(thread.is_alive() for thread in threads), 'Order request threads did not finish.')
        self.assertEqual(errors, [])
        self.assertEqual(sorted(results), [200, 302])
        self.product.refresh_from_db()
        self.assertEqual(self.product.stock, 0)
        self.assertGreaterEqual(self.product.stock, 0)
        orders = ProductOrder.objects.filter(product=self.product)
        self.assertEqual(orders.count(), 1)
        notifications = InAppNotification.objects.filter(event_key__startswith='product-order:')
        self.assertEqual(notifications.count(), 1)
        self.assertEqual(notifications.get().user, self.owner)
        self.assertEqual(push.call_count, 1)
        self.assertEqual(push.call_args.kwargs['user_id'], self.owner.pk)


class CustomerDeletionAndWalletTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user('wallet-owner', password='StrongPass!482')
        UserProfile.objects.create(user=self.owner, role=UserProfile.Role.SHOPKEEPER)
        from accounts.models import ShopkeeperProfile
        ShopkeeperProfile.objects.create(user=self.owner, phone='9112345678')
        self.shop = Shop.objects.create(owner=self.owner, name='Wallet Shop', slug='wallet-shop', phone='9112345678', address='1 Main', city='Pune', state='Maharashtra', pincode='411001', status=Shop.Status.APPROVED)
        self.user = User.objects.create_user('wallet-customer', password='StrongPass!482', first_name='Mira')
        UserProfile.objects.create(user=self.user, role=UserProfile.Role.CUSTOMER)
        self.profile = CustomerProfile.objects.create(user=self.user, connected_shop=self.shop, phone='9000000001')
        self.wallet = Wallet.objects.create(customer=self.profile, balance=120)
        CoinLedger.objects.create(wallet=self.wallet, entry_type=CoinLedger.EntryType.EARN, coin_delta=120, coin_value_per_coin=10, balance_before=0, balance_after=120)
        self.client.force_login(self.user)

    def test_wallet_uses_saved_coin_values_instead_of_revaluing_existing_coins(self):
        CoinValue.objects.create(shop=self.shop, value_per_coin='10.00')
        response = self.client.get(reverse('customers:wallet'))
        self.assertContains(response, 'Purchase Coins')
        self.assertContains(response, 'Each coin keeps the value it had when earned.')
        self.assertContains(response, '₹10.00')
        self.assertContains(response, '₹1200.00')

    def test_wallet_does_not_display_in_app_notifications(self):
        InAppNotification.objects.create(user=self.user, title='Account update', message='Private notification')
        response = self.client.get(reverse('customers:wallet'))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'Private notification')

    def test_customer_deletion_deactivates_resets_balance_and_preserves_ledger(self):
        self.assertEqual(self.client.get(reverse('customers:delete_account')).status_code, 200)
        response = self.client.post(reverse('customers:delete_account'), {'confirm_delete': 'yes'})
        self.assertRedirects(response, reverse('core:home'))
        self.user.refresh_from_db()
        self.profile.refresh_from_db()
        self.wallet.refresh_from_db()
        self.assertFalse(self.user.is_active)
        self.assertTrue(self.profile.is_deleted)
        self.assertEqual(self.wallet.balance, 0)
        entry = CoinLedger.objects.get(wallet=self.wallet, entry_type=CoinLedger.EntryType.ACCOUNT_DELETION)
        self.assertEqual(entry.entry_type, CoinLedger.EntryType.ACCOUNT_DELETION)
        self.assertEqual(entry.coin_delta, -120)
        self.assertEqual(entry.balance_after, 0)
        self.assertTrue(UserProfile.objects.get(user=self.user).deleted_at)
        self.assertEqual(self.client.post(reverse('accounts:login'), {'username': '9000000001', 'password': 'StrongPass!482'}).status_code, 200)

    def test_phone_is_available_after_soft_deletion_and_new_wallet_is_separate(self):
        from accounts.services import deactivate_customer_account
        deactivate_customer_account(self.user)
        other_owner = User.objects.create_user('other-wallet-owner', password='StrongPass!482')
        UserProfile.objects.create(user=other_owner, role=UserProfile.Role.SHOPKEEPER)
        from accounts.models import ShopkeeperProfile
        ShopkeeperProfile.objects.create(user=other_owner, phone='9112345677')
        other_shop = Shop.objects.create(owner=other_owner, name='Other Wallet Shop', slug='other-wallet-shop', phone='9112345677', address='2 Main', city='Pune', state='Maharashtra', pincode='411001', status=Shop.Status.APPROVED)
        self.client.force_login(other_owner)
        response = self.client.post(reverse('shops:customer_create'), {'name': 'New Mira', 'phone': '9000000001', 'email': '', 'password': 'StrongPass!482', 'confirm_password': 'StrongPass!482'})
        self.assertRedirects(response, reverse('shops:customers'))
        new_profile = CustomerProfile.objects.get(phone='+919000000001', is_deleted=False)
        self.assertNotEqual(new_profile.pk, self.profile.pk)
        self.assertEqual(new_profile.connected_shop, other_shop)
        self.assertEqual(new_profile.wallet.balance, 0)
        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.balance, 0)
