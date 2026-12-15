from django.contrib.auth import get_user_model
from datetime import date, timedelta
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from tempfile import gettempdir
from unittest.mock import Mock, patch
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from accounts.models import CustomerProfile, ShopkeeperProfile, UserProfile
from transactions.models import Bill, Credit
from offers.models import ShopAd
from wallet.models import CoinLedger, CoinRule, CoinValue, Wallet
from .models import Product, Shop

User = get_user_model()


class ShopFlowTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user('owner', password='StrongPass!482', email='owner@example.com')
        UserProfile.objects.create(user=self.owner, role=UserProfile.Role.SHOPKEEPER)
        ShopkeeperProfile.objects.create(user=self.owner, phone='9876543210')
        self.customer = User.objects.create_user('customer', password='StrongPass!482', email='customer@example.com')
        UserProfile.objects.create(user=self.customer, role=UserProfile.Role.CUSTOMER)
        CustomerProfile.objects.create(user=self.customer)
        self.shop_data = {
            'name': 'Mango Market', 'description': 'A neighbourhood shop', 'phone': '9876543210',
            'email': 'shop@example.com', 'address': '12 Main Road', 'city': 'Pune', 'state': 'Maharashtra', 'pincode': '411001',
        }

    def test_shop_creation_defaults_to_pending(self):
        self.client.force_login(self.owner)
        response = self.client.post(reverse('shops:shop_create'), self.shop_data)
        self.assertRedirects(response, reverse('shops:dashboard'))
        shop = Shop.objects.get(name='Mango Market')
        self.assertEqual(shop.status, Shop.Status.PENDING)
        self.assertEqual(shop.owner, self.owner)
        self.assertEqual(shop.slug, 'mango-market')

    def test_shopkeeper_cannot_set_approval_status_in_post(self):
        self.client.force_login(self.owner)
        self.client.post(reverse('shops:shop_create'), {**self.shop_data, 'status': Shop.Status.APPROVED, 'owner': self.customer.pk})
        shop = Shop.objects.get(name='Mango Market')
        self.assertEqual(shop.status, Shop.Status.PENDING)
        self.assertEqual(shop.owner, self.owner)

    def test_shop_form_has_requested_empty_name_placeholder(self):
        self.client.force_login(self.owner)
        response = self.client.get(reverse('shops:shop_create'))
        self.assertContains(response, 'placeholder="Enter Your Shop Name"', html=False)

    def test_shopkeeper_dashboard_starts_with_todays_sales_and_keeps_dashboard_cards(self):
        shop = Shop.objects.create(owner=self.owner, **self.shop_data)
        self.client.force_login(self.owner)
        response = self.client.get(reverse('shops:dashboard'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Today's Sales")
        self.assertContains(response, 'Customers')
        self.assertContains(response, 'Coins issued')
        self.assertContains(response, 'Quick actions')

    def test_customer_list_has_single_dropdown_and_no_add_customer_button(self):
        shop = Shop.objects.create(owner=self.owner, **self.shop_data)
        customer_user = User.objects.create_user('list-customer', password='StrongPass!482', first_name='Riya')
        UserProfile.objects.create(user=customer_user, role=UserProfile.Role.CUSTOMER)
        CustomerProfile.objects.create(user=customer_user, phone='9123456789', connected_shop=shop)
        self.client.force_login(self.owner)
        response = self.client.get(reverse('shops:customers'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Riya')
        self.assertContains(response, 'customer-sticky-search')
        self.assertContains(response, 'fa-chevron-down')
        self.assertNotContains(response, 'Add Customer')

    def test_sales_and_customer_tabs_expose_mobile_layout_hooks(self):
        shop = Shop.objects.create(owner=self.owner, **self.shop_data)
        customer_user = User.objects.create_user('mobile-layout-customer', password='StrongPass!482', first_name='Mina')
        UserProfile.objects.create(user=customer_user, role=UserProfile.Role.CUSTOMER)
        CustomerProfile.objects.create(user=customer_user, phone='9123456700', connected_shop=shop)
        self.client.force_login(self.owner)

        sales = self.client.get(reverse('shops:sales'))
        customers = self.client.get(reverse('shops:customers'))
        self.assertEqual(sales.status_code, 200)
        self.assertEqual(customers.status_code, 200)
        self.assertContains(sales, 'shopkeeper-sales-page')
        self.assertContains(sales, 'id="invoice-search"')
        self.assertContains(customers, 'shopkeeper-customers-page')
        self.assertContains(customers, 'customer-sticky-search')
        self.assertContains(customers, 'customer-actions-disclosure')
        self.assertContains(customers, 'fa-chevron-down')
        self.assertContains(customers, reverse('shops:customer_detail', args=[CustomerProfile.objects.get(user=customer_user).pk]))

        responsive_css = (Path(__file__).resolve().parent.parent / 'static' / 'css' / 'responsive.css').read_text(encoding='utf-8')
        self.assertIn('@media (max-width: 767.98px)', responsive_css)
        self.assertIn('.shopkeeper-sales-page', responsive_css)
        self.assertIn('.shopkeeper-customers-page .customer-list-row', responsive_css)
        self.assertIn('.shopkeeper-profile-nav-link', responsive_css)

    def test_mobile_chat_rules_keep_search_menu_and_conversation_back_navigation(self):
        chat_css = (Path(__file__).resolve().parent.parent / 'static' / 'css' / 'chat.css').read_text(encoding='utf-8')
        self.assertIn('.chat-page-container{position:relative;width:100%;max-width:100%', chat_css)
        self.assertIn('.chat-shell.has-conversation .chat-contacts{display:none}', chat_css)
        self.assertIn('.chat-shell.has-conversation .chat-panel-heading .chat-active-avatar', chat_css)
        self.assertIn('.chat-back{display:inline-flex', chat_css)
        self.assertIn('.chat-shell.has-conversation .chat-compose{position:sticky;bottom:0', chat_css)
        self.assertIn('.broadcast-panel{position:absolute;top:.45rem;right:0', chat_css)
        self.assertIn('.chat-search {\n  position: sticky;', chat_css)
        self.assertIn('overflow-y: auto;\n  overscroll-behavior: contain;', chat_css)
        self.assertIn('.chat-shell.has-conversation .chat-messages { min-height: 0; }', chat_css)

    def test_chat_avatar_falls_back_to_initials_and_composer_uses_available_width(self):
        root = Path(__file__).resolve().parent.parent
        chat_template = (root / 'templates' / 'messaging' / 'chat.html').read_text(encoding='utf-8')
        chat_css = (root / 'static' / 'css' / 'chat.css').read_text(encoding='utf-8')
        self.assertIn('onerror="this.hidden=true;this.nextElementSibling.hidden=false"', chat_template)
        self.assertIn('chat-contact-initials', chat_template)
        self.assertIn('.chat-compose textarea { display: block; flex: 1 1 0%', chat_css)
        self.assertIn('.chat-compose > button { display: inline-flex; flex: 0 0 auto', chat_css)

    def test_global_footer_is_removed_and_shared_design_tokens_are_loaded(self):
        root = Path(__file__).resolve().parent.parent
        base_template = (root / 'templates' / 'base.html').read_text(encoding='utf-8')
        design_css = (root / 'static' / 'css' / 'design-system.css').read_text(encoding='utf-8')
        self.assertNotIn("include 'includes/footer.html'", base_template)
        self.assertIn("css/design-system.css", base_template)
        for token in ('--sc-brand:', '--sc-secondary:', '--sc-accent:', '--sc-bg:', '--sc-surface:', '--sc-ink:', '--sc-border:', '--sc-success:', '--sc-warning:', '--sc-danger:'):
            self.assertIn(token, design_css)
        self.assertIn('--sc-brand: #294c73;', design_css)
        self.assertIn('--sc-secondary: #2a7f82;', design_css)
        self.assertNotIn('--sc-brand: #136c55;', design_css)
        self.assertIn('.container.app-shell {\n  width: 100%;', design_css)

    def test_shopkeeper_profile_updates_user_and_shop_details(self):
        shop = Shop.objects.create(owner=self.owner, **self.shop_data)
        self.client.force_login(self.owner)
        response = self.client.get(reverse('shops:profile'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Policies')
        self.assertContains(response, 'shopkeeper-profile-mobile-menu')
        self.assertContains(response, 'Developer details')
        self.assertContains(response, 'Security')
        self.assertContains(response, 'Trust and business information')
        data = {
            'first_name': 'Asha', 'last_name': 'Sharma', 'email': 'asha@example.com',
            'phone': '9876543210', 'business_name': 'Asha Retail', 'contact_email': 'contact@example.com',
            'shop_name': 'Asha Store', 'shop_description': 'Clothing and accessories',
            'shop_address': '15 Market Road', 'shop_city': 'Jaipur', 'shop_state': 'Rajasthan',
            'shop_pincode': '302001', 'shop_email': 'store@example.com',
        }
        response = self.client.post(reverse('shops:profile'), data)
        self.assertRedirects(response, reverse('shops:profile'))
        self.owner.refresh_from_db()
        shop.refresh_from_db()
        self.assertEqual(self.owner.get_full_name(), 'Asha Sharma')
        self.assertEqual(shop.name, 'Asha Store')
        self.assertEqual(shop.address, '15 Market Road')
        self.assertEqual(shop.city, 'Jaipur')

    def test_credit_tab_uses_live_outstanding_and_new_credit_amounts(self):
        shop = Shop.objects.create(owner=self.owner, **self.shop_data)
        customer = self.customer.customer_profile
        Credit.objects.create(shop=shop, customer=customer, created_by=self.owner, original_amount='500.00', paid_amount='100.00')
        Credit.objects.create(shop=shop, customer=customer, created_by=self.owner, original_amount='250.00', paid_amount='250.00', status=Credit.Status.PAID)
        Credit.objects.create(shop=shop, customer=customer, created_by=self.owner, original_amount='900.00', status=Credit.Status.CANCELLED)
        self.client.force_login(self.owner)
        response = self.client.get(reverse('shops:credits'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['summary']['outstanding'], Decimal('400.00'))
        self.assertEqual(response.context['summary']['customers'], 1)
        self.assertEqual(response.context['summary']['today'], Decimal('750.00'))
        self.assertEqual(response.context['summary']['month'], Decimal('750.00'))
        self.assertContains(response, 'Total outstanding')
        dashboard = self.client.get(reverse('shops:dashboard'))
        self.assertNotContains(dashboard, 'Total Udhar / Total Outstanding Credit')

    def test_admin_can_approve_and_reject(self):
        shop = Shop.objects.create(owner=self.owner, **self.shop_data)
        admin_user = User.objects.create_superuser('admin', 'admin@example.com', 'StrongPass!482')
        self.client.force_login(admin_user)
        response = self.client.post(reverse('admin:shops_shop_changelist'), {'action': 'approve_shops', '_selected_action': [shop.pk]})
        self.assertEqual(response.status_code, 302)
        shop.refresh_from_db()
        self.assertEqual(shop.status, Shop.Status.APPROVED)
        response = self.client.post(reverse('admin:shops_shop_changelist'), {'action': 'reject_shops', '_selected_action': [shop.pk]})
        self.assertEqual(response.status_code, 302)
        shop.refresh_from_db()
        self.assertEqual(shop.status, Shop.Status.REJECTED)

    def test_admin_can_delete_shop_and_shopkeeper_with_dependent_data(self):
        shop = Shop.objects.create(owner=self.owner, **self.shop_data)
        customer_profile = self.customer.customer_profile
        customer_profile.connected_shop = shop
        customer_profile.save(update_fields=('connected_shop',))
        Wallet.objects.create(customer=customer_profile)
        product = Product.objects.create(shop=shop, name='Delete with shop', price='20.00')
        CoinValue.objects.create(shop=shop, value_per_coin='1.00')
        admin_user = User.objects.create_superuser('admin-delete-shop', 'admin-delete@example.com', 'StrongPass!482')
        self.client.force_login(admin_user)
        response = self.client.post(reverse('admin:shops_shop_delete', args=[shop.pk]), {'post': 'yes'})
        self.assertEqual(response.status_code, 302)
        self.assertFalse(Shop.objects.filter(pk=shop.pk).exists())
        self.assertFalse(Product.objects.filter(pk=product.pk).exists())
        customer_profile.refresh_from_db()
        self.assertIsNone(customer_profile.connected_shop)
        self.assertFalse(CoinValue.objects.filter(shop=shop).exists())

        response = self.client.post(reverse('admin:auth_user_delete', args=[self.owner.pk]), {'post': 'yes'})
        self.assertEqual(response.status_code, 302)
        self.assertFalse(User.objects.filter(pk=self.owner.pk).exists())

    def test_admin_can_delete_customer_with_wallet_and_ledger(self):
        admin_user = User.objects.create_superuser('admin-delete-customer', 'admin-customer@example.com', 'StrongPass!482')
        wallet = Wallet.objects.create(customer=self.customer.customer_profile, balance=12)
        CoinLedger.objects.create(wallet=wallet, entry_type=CoinLedger.EntryType.EARN, coin_delta=12, balance_before=0, balance_after=12)
        self.client.force_login(admin_user)
        self.assertTrue(admin_user.is_staff)
        self.assertTrue(admin_user.has_perm('accounts.delete_customerprofile'))
        response = self.client.post(reverse('admin:accounts_customerprofile_delete', args=[self.customer.customer_profile.pk]), {'post': 'yes'})
        self.assertEqual(response.status_code, 302)
        self.assertFalse(CustomerProfile.objects.filter(user=self.customer).exists())
        self.assertFalse(Wallet.objects.filter(pk=wallet.pk).exists())
        self.assertFalse(CoinLedger.objects.filter(wallet=wallet).exists())

    def test_non_admin_cannot_use_admin_approval_action(self):
        shop = Shop.objects.create(owner=self.owner, **self.shop_data)
        self.client.force_login(self.owner)
        response = self.client.post(reverse('admin:shops_shop_changelist'), {'action': 'approve_shops', '_selected_action': [shop.pk]})
        self.assertIn(response.status_code, (302, 403))
        shop.refresh_from_db()
        self.assertEqual(shop.status, Shop.Status.PENDING)

    def test_only_owner_can_view_shop_detail(self):
        shop = Shop.objects.create(owner=self.owner, **self.shop_data)
        self.client.force_login(self.customer)
        self.assertRedirects(self.client.get(reverse('shops:shop_detail', args=[shop.slug])), reverse('customers:dashboard'))

    def test_other_shopkeeper_cannot_edit_shop(self):
        shop = Shop.objects.create(owner=self.owner, **self.shop_data)
        other = User.objects.create_user('other', password='StrongPass!482')
        UserProfile.objects.create(user=other, role=UserProfile.Role.SHOPKEEPER)
        self.client.force_login(other)
        response = self.client.get(reverse('shops:shop_detail', args=[shop.slug]))
        self.assertEqual(response.status_code, 404)
        response = self.client.get(reverse('shops:shop_create'))
        self.assertEqual(response.status_code, 200)


class AccessAndPageTests(TestCase):
    def make_user(self, name, role):
        user = User.objects.create_user(name, password='StrongPass!482')
        UserProfile.objects.create(user=user, role=role)
        if role == UserProfile.Role.CUSTOMER:
            CustomerProfile.objects.create(user=user)
        else:
            from accounts.models import ShopkeeperProfile
            ShopkeeperProfile.objects.create(user=user, phone='9876543210')
        return user

    def test_role_dashboard_access(self):
        customer = self.make_user('cust', UserProfile.Role.CUSTOMER)
        shopkeeper = self.make_user('keeper', UserProfile.Role.SHOPKEEPER)
        self.client.force_login(customer)
        self.assertEqual(self.client.get(reverse('customers:dashboard')).status_code, 200)
        denied = self.client.get(reverse('shops:dashboard'))
        self.assertRedirects(denied, reverse('customers:dashboard'))
        self.client.force_login(shopkeeper)
        self.assertEqual(self.client.get(reverse('shops:dashboard')).status_code, 200)
        denied = self.client.get(reverse('customers:dashboard'))
        self.assertRedirects(denied, reverse('shops:dashboard'))

    def test_unauthenticated_dashboard_redirects_to_login(self):
        response = self.client.get(reverse('customers:dashboard'))
        self.assertRedirects(response, f"{reverse('customers:login')}?next={reverse('customers:dashboard')}")

    def test_landing_login_and_dashboard_pages_load(self):
        self.assertEqual(self.client.get(reverse('core:home')).status_code, 200)
        self.assertEqual(self.client.get(reverse('accounts:login')).status_code, 200)
        customer = self.make_user('cust2', UserProfile.Role.CUSTOMER)
        self.client.force_login(customer)
        self.assertEqual(self.client.get(reverse('customers:dashboard')).status_code, 200)
        shopkeeper = self.make_user('keeper2', UserProfile.Role.SHOPKEEPER)
        self.client.force_login(shopkeeper)
        self.assertEqual(self.client.get(reverse('shops:dashboard')).status_code, 200)


class ShopCustomerManagementTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user('connecting-owner', password='StrongPass!482')
        UserProfile.objects.create(user=self.owner, role=UserProfile.Role.SHOPKEEPER)
        ShopkeeperProfile.objects.create(user=self.owner, phone='9123456789')
        self.shop = Shop.objects.create(owner=self.owner, name='Approved Shop', phone='9123456789', address='10 Main', city='Pune', state='Maharashtra', pincode='411001', status=Shop.Status.APPROVED)
        other = User.objects.create_user('other-owner', password='StrongPass!482')
        UserProfile.objects.create(user=other, role=UserProfile.Role.SHOPKEEPER)
        ShopkeeperProfile.objects.create(user=other, phone='9123456788')
        self.other_shop = Shop.objects.create(owner=other, name='Other Approved Shop', phone='9123456788', address='20 Main', city='Pune', state='Maharashtra', pincode='411001', status=Shop.Status.APPROVED)
        self.client.force_login(self.owner)

    def customer_data(self, **extra):
        return {'name': 'Neha Sharma', 'phone': '9876501234', 'email': 'neha@example.com', 'password': 'StrongPass!482', 'confirm_password': 'StrongPass!482', 'address': '10 Main', **extra}

    def test_shopkeeper_creates_hashed_customer_connected_to_own_shop(self):
        response = self.client.post(reverse('shops:customer_create'), self.customer_data())
        self.assertRedirects(response, reverse('shops:customers'))
        profile = CustomerProfile.objects.get(phone='+919876501234')
        self.assertEqual(profile.connected_shop, self.shop)
        self.assertEqual(profile.phone, '+919876501234')
        self.assertTrue(profile.user.check_password('StrongPass!482'))
        self.assertNotEqual(profile.user.password, 'StrongPass!482')
        self.assertEqual(profile.user.profile.role, UserProfile.Role.CUSTOMER)
        self.assertEqual(profile.wallet.balance, 0)

    def test_customer_created_by_shopkeeper_can_login_from_customer_login_button_flow(self):
        self.client.post(reverse('shops:customer_create'), self.customer_data())
        self.client.logout()
        home = self.client.get(reverse('core:home'))
        self.assertContains(home, f'href="{reverse("customers:login")}"')
        response = self.client.post(reverse('customers:login'), {
            'mobile_number': '9876501234', 'password': 'StrongPass!482',
        })
        self.assertRedirects(response, reverse('customers:shop'))
        shop_page = self.client.get(reverse('customers:shop'))
        self.assertEqual(shop_page.status_code, 200)
        self.assertContains(shop_page, 'Approved Shop')

    def test_duplicate_customer_mobile_is_rejected_for_same_and_other_shop(self):
        self.client.post(reverse('shops:customer_create'), self.customer_data())
        response = self.client.post(reverse('shops:customer_create'), self.customer_data(name='Another Name', email='another@example.com'))
        self.assertContains(response, 'This customer is already registered with your shop.')
        self.client.force_login(self.other_shop.owner)
        response = self.client.post(reverse('shops:customer_create'), self.customer_data(name='Third Name', email='third@example.com'))
        self.assertContains(response, 'This mobile number is already registered with another shop.')
        self.assertEqual(CustomerProfile.objects.filter(phone='+919876501234', is_deleted=False).count(), 1)

    def test_customer_create_requires_exactly_ten_digits_and_renders_immutable_country_prefix(self):
        page = self.client.get(reverse('shops:customer_create'))
        self.assertContains(page, '+91')
        self.assertContains(page, 'Enter 10-digit mobile number')
        self.assertContains(page, 'maxlength="10"')
        for invalid in ('123456789', '12345678901', '12345abcde', '+911234567890'):
            with self.subTest(phone=invalid):
                response = self.client.post(reverse('shops:customer_create'), self.customer_data(phone=invalid, email=f'{invalid}@example.com'))
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, 'Enter exactly 10 digits.')
        self.assertEqual(CustomerProfile.objects.count(), 0)

    def test_customer_list_shows_own_active_and_deleted_without_password(self):
        self.client.post(reverse('shops:customer_create'), self.customer_data())
        profile = CustomerProfile.objects.get(phone='+919876501234')
        self.assertContains(self.client.get(reverse('shops:customers')), 'Neha Sharma')
        profile.is_deleted = True
        profile.save(update_fields=('is_deleted',))
        response = self.client.get(reverse('shops:customers'))
        self.assertContains(response, 'Deleted')
        self.assertNotContains(response, profile.user.password)

    def test_pending_shop_cannot_add_customers(self):
        self.shop.status = Shop.Status.PENDING
        self.shop.save(update_fields=('status', 'updated_at'))
        response = self.client.post(reverse('shops:customer_create'), self.customer_data())
        self.assertRedirects(response, reverse('shops:customers'))
        self.assertFalse(CustomerProfile.objects.exists())

    def test_shopkeeper_cannot_view_other_shop_customers(self):
        self.client.post(reverse('shops:customer_create'), self.customer_data())
        other_customer = User.objects.create_user('private-other-customer', password='StrongPass!482', first_name='Private')
        UserProfile.objects.create(user=other_customer, role=UserProfile.Role.CUSTOMER)
        CustomerProfile.objects.create(user=other_customer, connected_shop=self.other_shop, phone='9876501235')
        self.client.get(reverse('shops:customers'))
        self.client.force_login(self.other_shop.owner)
        response = self.client.get(reverse('shops:customers'))
        self.assertContains(response, 'Private')
        self.client.force_login(self.owner)
        response = self.client.get(reverse('shops:customers'))
        self.assertNotContains(response, 'Private')

    def test_shopkeeper_coin_rules_are_scoped_to_own_shop(self):
        CoinRule.objects.create(shop=self.shop, purchase_amount='300.00', coins_awarded=3)
        CoinRule.objects.create(shop=self.other_shop, purchase_amount='100.00', coins_awarded=50)
        response = self.client.get(reverse('shops:coin_rules'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '₹1,000–₹4,999')
        self.assertContains(response, '₹10.00')
        self.assertContains(response, 'Total coin value')
        self.assertNotContains(response, 'Earn 50 coins')
        self.assertContains(self.client.get(reverse('shops:dashboard')), 'Coin Rules')

    def test_business_analytics_uses_only_shop_sales_and_customer_records(self):
        self.client.post(reverse('shops:customer_create'), self.customer_data(phone='9876501240'))
        customer = CustomerProfile.objects.get(phone='+919876501240')
        today_bill = Bill.objects.create(
            shop=self.shop, customer=customer, created_by=self.owner,
            subtotal='500.00', discount='0.00', total_amount='500.00',
            paid_amount='200.00', payment_status=Bill.PaymentStatus.PARTIAL,
        )
        yesterday_bill = Bill.objects.create(
            shop=self.shop, customer=customer, created_by=self.owner,
            subtotal='1000.00', discount='0.00', total_amount='1000.00',
            paid_amount='0.00', payment_status=Bill.PaymentStatus.UNPAID,
        )
        Bill.objects.filter(pk=yesterday_bill.pk).update(issued_at=timezone.now() - timedelta(days=1))
        foreign_customer = CustomerProfile.objects.create(
            user=User.objects.create_user('other-shop-analytics-customer', password='StrongPass!482'),
            connected_shop=self.other_shop, phone='9876501242',
        )
        Bill.objects.create(
            shop=self.other_shop, customer=foreign_customer, created_by=self.other_shop.owner,
            subtotal='9000.00', discount='0.00', total_amount='9000.00',
            paid_amount='9000.00', payment_status=Bill.PaymentStatus.PAID,
        )
        self.client.force_login(self.owner)
        response = self.client.get(reverse('shops:analytics'))
        self.assertEqual(response.status_code, 200)
        report = response.context['analytics']
        self.assertEqual(report['period_cards']['today']['total'], Decimal('500.00'))
        self.assertEqual(report['period_cards']['yesterday']['total'], Decimal('1000.00'))
        self.assertEqual(report['totals']['bills'], 2)
        self.assertEqual(report['payment_totals']['paid'], Decimal('200.00'))
        self.assertEqual(report['payment_totals']['outstanding'], Decimal('1300.00'))
        self.assertEqual(report['payment_totals']['partial_bills'], 1)
        self.assertEqual(report['payment_totals']['unpaid_bills'], 1)
        self.assertEqual(report['customer_counts']['returning'], 1)
        self.assertEqual(sum(report['chart_data']['daily']['sales']), 1500.0)
        self.assertContains(response, 'Chart type')
        self.assertNotContains(response, 'Customer messages')

    def test_invoice_list_searches_by_bill_number_and_shows_mobile_card_fields(self):
        self.client.post(reverse('shops:customer_create'), self.customer_data())
        customer = CustomerProfile.objects.get(phone='+919876501234')
        bill = Bill.objects.create(
            shop=self.shop, customer=customer, created_by=self.owner,
            subtotal='1250.00', discount='50.00', total_amount='1200.00',
            paid_amount='700.00', payment_status=Bill.PaymentStatus.PARTIAL,
        )
        self.client.force_login(self.owner)
        response = self.client.get(reverse('shops:sales'), {'q': bill.bill_number})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['page_obj'].paginator.count, 1)
        self.assertContains(response, bill.bill_number)
        self.assertContains(response, 'Invoices')
        self.assertContains(response, 'Remaining')
        self.assertNotContains(response, 'Generate Invoice')

    def test_customer_edit_preserves_wallet_and_history_and_validates_duplicate_phone(self):
        self.client.post(reverse('shops:customer_create'), self.customer_data())
        customer = CustomerProfile.objects.get(phone='+919876501234')
        wallet = customer.wallet
        wallet.balance = 7
        wallet.save(update_fields=('balance', 'updated_at'))
        CoinLedger.objects.create(
            wallet=wallet, shop=self.shop, entry_type=CoinLedger.EntryType.ADJUSTMENT,
            coin_delta=7, balance_before=0, balance_after=7, description='Wallet preservation test',
        )
        form_data = {
            'first_name': 'Neha', 'last_name': 'Singh', 'email': '', 'phone': '9876501200',
            'address': '22 New Road', 'city': 'Pune', 'state': 'Maharashtra', 'pincode': '411002',
        }
        response = self.client.post(reverse('shops:customer_edit', args=[customer.pk]), form_data)
        self.assertRedirects(response, reverse('shops:customer_detail', args=[customer.pk]))
        customer.refresh_from_db()
        customer.user.refresh_from_db()
        self.assertEqual((customer.user.get_full_name(), customer.phone, customer.address), ('Neha Singh', '+919876501200', '22 New Road'))
        self.assertEqual(Wallet.objects.get(customer=customer).balance, 7)
        form_data['phone'] = 'invalid'
        response = self.client.post(reverse('shops:customer_edit', args=[customer.pk]), form_data)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Enter exactly 10 digits.')
        CustomerProfile.objects.create(
            user=User.objects.create_user('duplicate-phone-customer', password='StrongPass!482'),
            connected_shop=self.shop, phone='9876501222',
        )
        form_data['phone'] = '9876501222'
        response = self.client.post(reverse('shops:customer_edit', args=[customer.pk]), form_data)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'already used by another active customer')

    def test_customer_edit_rejects_non_ten_digit_values_without_changing_consent_or_history(self):
        self.client.post(reverse('shops:customer_create'), self.customer_data())
        customer = CustomerProfile.objects.get(phone='+919876501234')
        customer.whatsapp_consent = False
        customer.save(update_fields=('whatsapp_consent', 'updated_at'))
        payload = {
            'first_name': 'Neha', 'last_name': 'Sharma', 'email': '', 'phone': '12345678901',
            'address': '10 Main', 'city': '', 'state': '', 'pincode': '',
        }
        response = self.client.post(reverse('shops:customer_edit', args=[customer.pk]), payload)
        self.assertEqual(response.status_code, 200)
        customer.refresh_from_db()
        self.assertEqual(customer.phone, '+919876501234')
        self.assertFalse(customer.whatsapp_consent)
        self.assertEqual(customer.edit_history.count() if hasattr(customer, 'edit_history') else 0, 0)

    def test_edit_preserves_an_existing_valid_international_phone_number(self):
        user = User.objects.create_user('international-customer', password='StrongPass!482')
        UserProfile.objects.create(user=user, role=UserProfile.Role.CUSTOMER)
        customer = CustomerProfile.objects.create(
            user=user, connected_shop=self.shop, phone='+442071838750', address='Old address',
        )
        page = self.client.get(reverse('shops:customer_edit', args=[customer.pk]))
        self.assertContains(page, 'Existing international number')
        response = self.client.post(reverse('shops:customer_edit', args=[customer.pk]), {
            'first_name': 'International', 'last_name': 'Customer', 'email': '', 'phone': '+442071838750',
            'address': 'Updated address', 'city': '', 'state': '', 'pincode': '',
        })
        self.assertRedirects(response, reverse('shops:customer_detail', args=[customer.pk]))
        customer.refresh_from_db()
        self.assertEqual(customer.phone, '+442071838750')
        self.assertEqual(customer.address, 'Updated address')

    def test_customer_list_actions_are_in_one_accessible_disclosure(self):
        self.client.post(reverse('shops:customer_create'), self.customer_data())
        response = self.client.get(reverse('shops:customers'))
        self.assertContains(response, 'customer-actions-disclosure')
        for action in ('View / History', 'Message', 'Edit Customer', 'Delete', 'Create Bill'):
            with self.subTest(action=action):
                self.assertContains(response, action)
        self.assertContains(response, 'fa-chevron-down')

    def test_customer_delete_uses_soft_delete_and_keeps_linked_records(self):
        self.client.post(reverse('shops:customer_create'), self.customer_data())
        customer = CustomerProfile.objects.get(phone='+919876501234')
        bill = Bill.objects.create(
            shop=self.shop, customer=customer, created_by=self.owner,
            subtotal='500.00', discount='0.00', total_amount='500.00',
            paid_amount='0.00', payment_status=Bill.PaymentStatus.UNPAID,
        )
        response = self.client.get(reverse('shops:customer_delete', args=[customer.pk]))
        self.assertEqual(response.status_code, 200)
        response = self.client.post(reverse('shops:customer_delete', args=[customer.pk]))
        self.assertRedirects(response, reverse('shops:customers'))
        customer.refresh_from_db()
        self.assertTrue(customer.is_deleted)
        self.assertFalse(customer.user.is_active)
        self.assertTrue(Bill.objects.filter(pk=bill.pk).exists())

    def test_bill_delete_cancels_unpaid_bill_with_confirmation_but_preserves_record(self):
        self.client.post(reverse('shops:customer_create'), self.customer_data(phone='9876501241'))
        customer = CustomerProfile.objects.get(phone='+919876501241')
        bill = Bill.objects.create(
            shop=self.shop, customer=customer, created_by=self.owner,
            subtotal='500.00', discount='0.00', total_amount='500.00',
            paid_amount='0.00', payment_status=Bill.PaymentStatus.UNPAID,
        )
        credit = Credit.objects.create(shop=self.shop, customer=customer, bill=bill, created_by=self.owner, original_amount='500.00')
        url = reverse('shops:bill_delete', args=[bill.pk])
        self.assertEqual(self.client.get(url).status_code, 200)
        response = self.client.post(url)
        self.assertRedirects(response, reverse('shops:customer_detail', args=[customer.pk]))
        bill.refresh_from_db()
        credit.refresh_from_db()
        self.assertEqual(bill.status, Bill.Status.CANCELLED)
        self.assertEqual(credit.status, Credit.Status.CANCELLED)

    def test_bill_cancellation_is_idempotently_blocked_after_first_cancel(self):
        self.client.post(reverse('shops:customer_create'), self.customer_data(phone='9876501242'))
        customer = CustomerProfile.objects.get(phone='+919876501242')
        bill = Bill.objects.create(shop=self.shop, customer=customer, created_by=self.owner, subtotal='500.00', discount='0.00', total_amount='500.00', paid_amount='0.00', payment_status=Bill.PaymentStatus.UNPAID)
        Credit.objects.create(shop=self.shop, customer=customer, bill=bill, created_by=self.owner, original_amount='500.00')
        url = reverse('shops:bill_delete', args=[bill.pk])
        self.assertEqual(self.client.post(url).status_code, 302)
        second = self.client.post(url)
        self.assertEqual(second.status_code, 200)
        bill.refresh_from_db()
        self.assertEqual(bill.status, Bill.Status.CANCELLED)
        self.assertEqual(bill.payments.count(), 0)
        self.assertEqual(Credit.objects.filter(bill=bill, status=Credit.Status.CANCELLED).count(), 1)

    def test_other_shopkeeper_cannot_cancel_bill(self):
        self.client.post(reverse('shops:customer_create'), self.customer_data(phone='9876501243'))
        customer = CustomerProfile.objects.get(phone='+919876501243')
        bill = Bill.objects.create(shop=self.shop, customer=customer, created_by=self.owner, subtotal='500.00', discount='0.00', total_amount='500.00')
        self.client.force_login(self.other_shop.owner)
        url = reverse('shops:bill_delete', args=[bill.pk])
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(self.client.post(url).status_code, 404)
        bill.refresh_from_db()
        self.assertEqual(bill.status, Bill.Status.COMPLETED)

    def test_customer_and_bill_management_are_shop_scoped(self):
        self.client.post(reverse('shops:customer_create'), self.customer_data())
        customer = CustomerProfile.objects.get(phone='+919876501234')
        self.client.force_login(self.other_shop.owner)
        self.assertEqual(self.client.get(reverse('shops:customer_edit', args=[customer.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse('shops:customer_delete', args=[customer.pk])).status_code, 404)


class WhatsAppBillShareTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user('wa-bill-owner', password='StrongPass!482')
        UserProfile.objects.create(user=self.owner, role=UserProfile.Role.SHOPKEEPER)
        ShopkeeperProfile.objects.create(user=self.owner, phone='9123456789')
        self.shop = Shop.objects.create(owner=self.owner, name='WhatsApp Bill Shop', phone='9123456789', address='10 Main', city='Pune', state='Maharashtra', pincode='411001', status=Shop.Status.APPROVED)
        self.customer_user = User.objects.create_user('wa-bill-customer', password='StrongPass!482', first_name='Riya', last_name='Shah')
        UserProfile.objects.create(user=self.customer_user, role=UserProfile.Role.CUSTOMER)
        self.customer = CustomerProfile.objects.create(user=self.customer_user, phone='+919876501234', connected_shop=self.shop)
        self.bill = Bill.objects.create(shop=self.shop, customer=self.customer, created_by=self.owner, subtotal='250.00', discount='10.00', total_amount='240.00', paid_amount='240.00')
        self.client.force_login(self.owner)

    def test_bill_detail_and_customer_bill_history_show_shopkeeper_link(self):
        from urllib.parse import parse_qs, urlsplit
        detail = self.client.get(reverse('shops:bill_detail', args=[self.bill.pk]))
        history = self.client.get(reverse('shops:customer_detail', args=[self.customer.pk]))
        self.assertContains(detail, 'Edit bill')
        self.assertContains(detail, 'WhatsApp')
        self.assertContains(detail, 'https://wa.me/919876501234?text=')
        self.assertContains(history, 'https://wa.me/919876501234?text=')
        message = parse_qs(urlsplit(detail.context['bill'].whatsapp_wa_url).query)['text'][0]
        self.assertIn('Riya Shah', message)
        self.assertIn(self.shop.name, message)
        self.assertIn(self.bill.bill_number, message)
        self.assertIn('₹240.00', message)
        self.assertIn(f'https://shopcoin.in/customer/store/{self.shop.slug}/', message)
        self.assertIn('https://shopcoin.in/customer/login/', message)
        self.assertNotIn('₹0.00 के ShopCoin मिले', message)

    def test_bill_values_and_message_are_dynamic_and_url_encoded(self):
        from urllib.parse import parse_qs, urlsplit
        from shops.views import _set_bill_wa_me_url
        self.customer_user.first_name = 'Asha & Co'
        self.customer_user.save(update_fields=['first_name'])
        self.bill.bill_number = 'SC-INV-77'
        self.bill.total_amount = Decimal('1234.50')
        self.bill.save(update_fields=['bill_number', 'total_amount'])
        _set_bill_wa_me_url(self.bill)
        parsed = urlsplit(self.bill.whatsapp_wa_url)
        message = parse_qs(parsed.query)['text'][0]
        self.assertEqual(parsed.path, '/919876501234')
        self.assertIn('Asha & Co', message)
        self.assertIn('SC-INV-77', message)
        self.assertIn('₹1234.50', message)
        self.assertIn('%E0%A4%A8', parsed.query)
        self.assertNotIn('250.00', message)

    def test_invalid_or_missing_phone_shows_clear_error_without_wa_link(self):
        self.customer.phone = ''
        self.customer.save(update_fields=['phone'])
        response = self.client.get(reverse('shops:bill_detail', args=[self.bill.pk]))
        self.assertContains(response, 'Valid WhatsApp number unavailable')
        self.assertNotContains(response, 'https://wa.me/')

    def test_other_shopkeeper_cannot_view_bill_or_wa_button(self):
        other = User.objects.create_user('wa-other', password='StrongPass!482')
        UserProfile.objects.create(user=other, role=UserProfile.Role.SHOPKEEPER)
        ShopkeeperProfile.objects.create(user=other, phone='9123456788')
        self.client.force_login(other)
        self.assertEqual(self.client.get(reverse('shops:bill_detail', args=[self.bill.pk])).status_code, 404)

    def test_customer_account_cannot_access_shopkeeper_bill_actions(self):
        self.client.force_login(self.customer_user)
        self.assertNotEqual(self.client.get(reverse('shops:bill_detail', args=[self.bill.pk])).status_code, 200)

    def test_manual_share_has_no_post_route_or_outbox_record(self):
        from notifications.models import WhatsAppMessage
        self.assertFalse(any(getattr(route, 'name', '') == 'bill_whatsapp_send' for route in __import__('shops.urls', fromlist=['urlpatterns']).urlpatterns))
        self.client.get(reverse('shops:bill_detail', args=[self.bill.pk]))
        self.assertFalse(WhatsAppMessage.objects.filter(bill=self.bill, notification_type='BILL_MANUAL_SHARE').exists())

class ShopkeeperCatalogueManagementTests(TestCase):
    def setUp(self):
        self.owner = self.make_shopkeeper('catalog-owner', 'catalog@example.test', '1111111111', 'Catalog Shop')
        self.other_owner = self.make_shopkeeper('other-owner', 'other@example.test', '1111111112', 'Other Shop')
        self.shop = self.make_shop(self.owner, 'Catalog Shop', 'catalog-shop')
        self.other_shop = self.make_shop(self.other_owner, 'Other Shop', 'other-shop')
        self.client.force_login(self.owner)

    def make_shopkeeper(self, username, email, phone, business):
        user = User.objects.create_user(username, email=email, password='StrongPass!482')
        UserProfile.objects.create(user=user, role=UserProfile.Role.SHOPKEEPER)
        ShopkeeperProfile.objects.create(user=user, phone=phone, business_name=business)
        return user

    def make_shop(self, owner, name, slug):
        return Shop.objects.create(owner=owner, name=name, slug=slug, phone='1111111111', address='10 Demo Street', city='Samplepur', state='Demostate', pincode='000000', status=Shop.Status.APPROVED)

    def product_data(self, **extra):
        return {'name': 'Cotton Shirt', 'price': '999.00', 'discount_price': '799.00', 'category': 'Shirts', 'sizes': 'M, L, XL', 'colors': 'Blue', 'stock': '0', 'description': 'Soft cotton shirt.', 'is_new': 'on', 'is_active': 'on', **extra}

    def test_shopkeeper_creates_product_for_own_shop_even_if_shop_field_is_spoofed(self):
        response = self.client.post(reverse('shops:product_create'), self.product_data(shop=self.other_shop.pk))
        self.assertRedirects(response, reverse('shops:products'))
        product = Product.objects.get(name='Cotton Shirt')
        self.assertEqual(product.shop, self.shop)
        self.assertEqual(product.stock, 0)
        self.assertTrue(product.is_active)
        self.assertTrue(product.is_new)

    def test_shopkeeper_edits_own_product(self):
        product = Product.objects.create(shop=self.shop, name='Old Shirt', price='700.00')
        response = self.client.post(reverse('shops:product_edit', args=[product.pk]), self.product_data(name='New Shirt', shop=self.other_shop.pk))
        self.assertRedirects(response, reverse('shops:products'))
        product.refresh_from_db()
        self.assertEqual(product.name, 'New Shirt')
        self.assertEqual(product.shop, self.shop)

    def test_shopkeeper_cannot_view_or_edit_another_shops_product(self):
        product = Product.objects.create(shop=self.other_shop, name='Private Shirt', price='500.00')
        self.assertEqual(self.client.get(reverse('shops:product_edit', args=[product.pk])).status_code, 404)
        self.assertEqual(self.client.post(reverse('shops:product_edit', args=[product.pk]), self.product_data()).status_code, 404)
        self.assertEqual(self.client.get(reverse('shops:product_delete', args=[product.pk])).status_code, 404)

    def test_shopkeeper_deletes_own_product_after_confirmation(self):
        product = Product.objects.create(shop=self.shop, name='Delete Me', price='500.00')
        self.assertEqual(self.client.get(reverse('shops:product_delete', args=[product.pk])).status_code, 200)
        response = self.client.post(reverse('shops:product_delete', args=[product.pk]))
        self.assertRedirects(response, reverse('shops:products'))
        self.assertFalse(Product.objects.filter(pk=product.pk).exists())

    def make_ad_image(self):
        from PIL import Image
        image_data = BytesIO()
        Image.new('RGB', (4, 3), color='green').save(image_data, format='PNG')
        return SimpleUploadedFile('shop-ad.png', image_data.getvalue(), content_type='image/png')

    def ad_data(self, **extra):
        return {'title': 'Winter Sale', 'description': 'New collection is here.', 'offer_text': 'Up to 30% OFF', 'start_date': date.today().isoformat(), 'end_date': (date.today() + timedelta(days=14)).isoformat(), 'is_active': 'on', **extra}

    @override_settings(MEDIA_ROOT=gettempdir())
    def test_shopkeeper_creates_and_edits_own_ad_with_image(self):
        response = self.client.post(reverse('shops:ad_create'), {**self.ad_data(shop=self.other_shop.pk), 'image': self.make_ad_image()})
        self.assertRedirects(response, reverse('shops:ads'))
        ad = ShopAd.objects.get(title='Winter Sale')
        self.assertEqual(ad.shop, self.shop)
        self.assertTrue(ad.image.name.startswith('shop_ads/'))
        response = self.client.post(reverse('shops:ad_edit', args=[ad.pk]), {**self.ad_data(title='Winter Edit'), 'image': self.make_ad_image()})
        self.assertRedirects(response, reverse('shops:ads'))
        ad.refresh_from_db()
        self.assertEqual(ad.title, 'Winter Edit')

    def test_shopkeeper_cannot_manage_another_shops_ad(self):
        ad = ShopAd.objects.create(shop=self.other_shop, image='shop_ads/demo-ad.png', title='Other Ad', description='Private', start_date=date.today(), end_date=date.today() + timedelta(days=1))
        self.assertEqual(self.client.get(reverse('shops:ad_edit', args=[ad.pk])).status_code, 404)
        self.assertEqual(self.client.post(reverse('shops:ad_edit', args=[ad.pk]), self.ad_data()).status_code, 404)
        self.assertEqual(self.client.get(reverse('shops:ad_delete', args=[ad.pk])).status_code, 404)

    def test_shopkeeper_can_toggle_and_delete_own_ad(self):
        ad = ShopAd.objects.create(shop=self.shop, image='shop_ads/demo-ad.png', title='Toggle Ad', description='Toggle', start_date=date.today(), end_date=date.today() + timedelta(days=1))
        response = self.client.post(reverse('shops:ad_toggle', args=[ad.pk]))
        self.assertRedirects(response, reverse('shops:ads'))
        ad.refresh_from_db()
        self.assertFalse(ad.is_active)
        response = self.client.post(reverse('shops:ad_delete', args=[ad.pk]))
        self.assertRedirects(response, reverse('shops:ads'))
        self.assertFalse(ShopAd.objects.filter(pk=ad.pk).exists())

    @override_settings(MEDIA_ROOT=gettempdir())
    def test_shopkeeper_product_image_upload_uses_products_media_path(self):
        from PIL import Image
        image_data = BytesIO()
        Image.new('RGB', (4, 3), color='blue').save(image_data, format='PNG')
        image_file = SimpleUploadedFile('shirt.png', image_data.getvalue(), content_type='image/png')
        response = self.client.post(reverse('shops:product_create'), {**self.product_data(), 'image': image_file})
        self.assertRedirects(response, reverse('shops:products'))
        product = Product.objects.get(name='Cotton Shirt')
        self.assertTrue(product.image.name.startswith('products/'))

    def test_my_products_and_ads_are_scoped_to_shop_owner(self):
        Product.objects.create(shop=self.shop, name='Mine', price='100.00')
        Product.objects.create(shop=self.other_shop, name='Theirs', price='100.00')
        ShopAd.objects.create(shop=self.shop, image='shop_ads/demo-ad.png', title='Mine Ad', description='Own', start_date=date.today(), end_date=date.today())
        ShopAd.objects.create(shop=self.other_shop, image='shop_ads/demo-ad.png', title='Theirs Ad', description='Other', start_date=date.today(), end_date=date.today())
        self.assertContains(self.client.get(reverse('shops:products')), 'Mine')
        self.assertNotContains(self.client.get(reverse('shops:products')), 'Theirs')
        self.assertContains(self.client.get(reverse('shops:ads')), 'Mine Ad')
        self.assertNotContains(self.client.get(reverse('shops:ads')), 'Theirs Ad')

