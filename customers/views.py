from django.contrib import messages
from django.http import JsonResponse
from django.views.decorators.http import require_POST
from django.contrib.auth import views as auth_views
from django.contrib.auth import logout
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Case, DecimalField, ExpressionWrapper, F, Q, Sum, Value, When
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_http_methods
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.decorators import method_decorator
from accounts.decorators import customer_required
from accounts.forms import CustomerProfileForm, NotificationSettingsForm, PrivacySettingsForm
from offers.models import ShopAd
from shops.models import Product, ProductImage, ProductOrder, ProductVariant, Shop
from accounts.services import deactivate_customer_account
from wallet.models import CoinRedemption, CoinRedemptionRequest, CoinRule, WebsiteEngagement
from wallet.services import begin_website_engagement, get_customer_coin_summary, record_website_engagement_heartbeat
from django.db.models import Count
from django.db.models.functions import Coalesce
from decimal import Decimal
from transactions.models import Bill
from transactions.models import Credit


@customer_required
def dashboard(request):
    profile = request.user.customer_profile
    shop = profile.connected_shop
    products = Product.objects.none()
    offers = []
    ads = []
    if shop and shop.status == Shop.Status.APPROVED:
        products = Product.objects.filter(shop=shop, is_active=True).order_by('-is_new', '-created_at')[:8]
        today = timezone.localdate()
        ads = ShopAd.objects.filter(
            shop=shop, is_active=True, start_date__lte=today, end_date__gte=today,
        ).order_by('display_order', 'start_date', '-created_at')
        offers = shop.offers.filter(is_active=True).filter(
            Q(starts_at__isnull=True) | Q(starts_at__lte=timezone.now()),
            Q(ends_at__isnull=True) | Q(ends_at__gt=timezone.now()),
        )
    coin_summary = get_customer_coin_summary(profile, shop)
    wallet = coin_summary['wallet']
    recent_bills = Bill.objects.filter(customer=profile).select_related('shop').prefetch_related('items')[:5]
    historical = Bill.objects.filter(customer=profile, status=Bill.Status.COMPLETED).aggregate(total_bills=Count('pk'), total_coins_earned=Coalesce(Sum('coins_earned'), 0))
    summary = {**coin_summary, **historical, 'total_spent': coin_summary['total_shopping'], 'total_coins': coin_summary['active_coins']}
    today_engagement = WebsiteEngagement.objects.filter(customer=profile, visit_date=timezone.localdate()).first()
    return render(request, 'customer/dashboard.html', {'profile': profile, 'shop': shop, 'products': products, 'offers': offers, 'ads': ads, 'wallet': wallet, 'current_worth': summary['current_reward_value'], 'recent_bills': recent_bills, 'summary': summary, 'coin_worth': summary['current_reward_value'], 'today_engagement': today_engagement})


@customer_required
def my_credit(request):
    profile = request.user.customer_profile
    credits = Credit.objects.filter(customer=profile).exclude(status=Credit.Status.CANCELLED).select_related('shop', 'bill').prefetch_related('payments__reversal', 'payments__coin_ledger')
    remaining = ExpressionWrapper(F('original_amount') - F('paid_amount'), output_field=DecimalField(max_digits=12, decimal_places=2))
    outstanding = Case(
        When(status__in=(Credit.Status.UNPAID, Credit.Status.PARTIAL), then=remaining),
        default=Value(Decimal('0.00')), output_field=DecimalField(max_digits=12, decimal_places=2),
    )
    totals = credits.aggregate(
        original=Coalesce(Sum('original_amount'), Decimal('0.00'), output_field=DecimalField(max_digits=12, decimal_places=2)),
        paid=Coalesce(Sum('paid_amount'), Decimal('0.00'), output_field=DecimalField(max_digits=12, decimal_places=2)),
        remaining=Coalesce(Sum(outstanding), Decimal('0.00'), output_field=DecimalField(max_digits=12, decimal_places=2)),
    )
    shop_summaries = credits.values('shop_id', 'shop__name').annotate(
        original=Coalesce(Sum('original_amount'), Decimal('0.00'), output_field=DecimalField(max_digits=12, decimal_places=2)),
        paid=Coalesce(Sum('paid_amount'), Decimal('0.00'), output_field=DecimalField(max_digits=12, decimal_places=2)),
        outstanding=Coalesce(Sum(outstanding), Decimal('0.00'), output_field=DecimalField(max_digits=12, decimal_places=2)),
    ).order_by('shop__name')
    return render(request, 'customer/credit.html', {
        'credits': credits, 'shop_summaries': shop_summaries,
        'total_original': totals['original'], 'total_paid': totals['paid'],
        'total_remaining': totals['remaining'],
    })


@customer_required
@require_POST
def website_engagement_start(request):
    profile = request.user.customer_profile
    engagement = begin_website_engagement(customer=profile)
    if engagement is None:
        return JsonResponse({'eligible': False}, status=400)
    return JsonResponse({
        'eligible': True,
        'session_token': str(engagement.session_token),
        'active_seconds': engagement.active_seconds,
        'complete': bool(engagement.rewarded_at),
    })


@customer_required
@require_POST
def website_engagement_heartbeat(request):
    result = record_website_engagement_heartbeat(
        customer=request.user.customer_profile,
        session_token=request.POST.get('session_token'),
    )
    if result.get('reason'):
        return JsonResponse(result, status=400)
    return JsonResponse(result)


@customer_required
def shopping_history(request):
    profile = request.user.customer_profile
    bills = Bill.objects.filter(customer=profile).select_related('shop').prefetch_related('items', 'applied_redemptions')
    summary = bills.filter(status=Bill.Status.COMPLETED).aggregate(total_spent=Coalesce(Sum('total_amount'), Decimal('0.00')), total_bills=Count('pk', distinct=True), total_coins=Coalesce(Sum('coins_earned'), 0), reward_value=Coalesce(Sum('coin_value_amount'), Decimal('0.00')))
    coin_summary = get_customer_coin_summary(profile)
    summary.update(active_coins=coin_summary['active_coins'], current_reward_value=coin_summary['current_reward_value'])
    redemptions = CoinRedemption.objects.filter(customer=profile).select_related('shop').order_by('-redeemed_at')
    return render(request, 'customer/shopping_history.html', {'bills': bills, 'summary': summary, 'redemptions': redemptions})


@customer_required
def bill_detail(request, bill_id):
    bill = get_object_or_404(Bill.objects.select_related('shop', 'coin_rule').prefetch_related('items', 'applied_redemptions', 'edit_history', 'payments__coin_ledger', 'payments__reversal', 'credits__payments__coin_ledger', 'credits__payments__reversal'), pk=bill_id, customer=request.user.customer_profile)
    payment_history = [{'payment': payment, 'is_credit_payment': False} for payment in bill.payments.all()]
    for credit in bill.credits.all():
        payment_history.extend({'payment': payment, 'is_credit_payment': True} for payment in credit.payments.all())
    payment_history.sort(key=lambda item: item['payment'].created_at)
    return render(request, 'customer/bill_detail.html', {
        'bill': bill, 'payment_history': payment_history, 'edit_history': bill.edit_history.all(),
    })


@customer_required
def placeholder(request, title):
    return render(request, 'shared/placeholder.html', {'title': title})


def public_placeholder(request, title):
    page_key = {
        'About Shop Coin': 'about', 'Terms & Conditions': 'terms',
        'Privacy Policy': 'privacy', 'Help & Support': 'help',
    }.get(title, 'about')
    return render(request, 'customer/information.html', {'title': title, 'page_key': page_key})


@customer_required
def developer_details(request):
    return render(request, 'customer/developer_details.html')


@customer_required
def wallet(request):
    profile = request.user.customer_profile
    coin_summary = get_customer_coin_summary(profile)
    wallet = coin_summary['wallet']
    rules = CoinRule.objects.filter(shop=profile.connected_shop, is_active=True, purchase_amount__in=(Decimal('1000.00'), Decimal('5000.00'), Decimal('10000.00'))) if profile.connected_shop else CoinRule.objects.none()
    redemptions = CoinRedemption.objects.filter(customer=profile).select_related('shop').order_by('-redeemed_at')
    redemptions = redemptions.select_related('source_bill', 'applied_bill')
    redemption_requests = CoinRedemptionRequest.objects.filter(customer=profile).select_related('shop', 'source_bill', 'redemption__applied_bill').order_by('-created_at')
    return render(request, 'customer/wallet.html', {
        'profile': profile, 'shop': profile.connected_shop, 'wallet': wallet,
        'coin_summary': coin_summary, 'rules': rules, 'redemptions': redemptions,
        'entries': wallet.entries.all()[:10], 'redemption_requests': redemption_requests,
        'redemptions': redemptions,
    })


@customer_required
def shop(request):
    profile = request.user.customer_profile
    connected_shop = profile.connected_shop
    products = Product.objects.none()
    offers = []
    ads = []
    if connected_shop and connected_shop.status == Shop.Status.APPROVED:
        products = Product.objects.filter(shop=connected_shop, is_active=True).order_by('-is_new', '-created_at')
        today = timezone.localdate()
        ads = ShopAd.objects.filter(
            shop=connected_shop, is_active=True, start_date__lte=today, end_date__gte=today,
        ).order_by('display_order', 'start_date', '-created_at')
        offers = connected_shop.offers.filter(is_active=True).filter(
            Q(starts_at__isnull=True) | Q(starts_at__lte=timezone.now()),
            Q(ends_at__isnull=True) | Q(ends_at__gt=timezone.now()),
        )
    categories = products.exclude(category='').values_list('category', flat=True).distinct()
    return render(request, 'customer/shop.html', {'profile': profile, 'shop': connected_shop, 'products': products, 'offers': offers, 'ads': ads, 'categories': categories})


@customer_required
def shop_by_slug(request, shop_slug):
    """Show a bill's shop storefront without changing the customer's connection."""
    profile = request.user.customer_profile
    from shops.models import Shop
    shop = get_object_or_404(Shop, slug=shop_slug, status=Shop.Status.APPROVED)
    products = Product.objects.filter(shop=shop, is_active=True).order_by('-is_new', '-created_at')
    today = timezone.localdate()
    ads = ShopAd.objects.filter(shop=shop, is_active=True, start_date__lte=today, end_date__gte=today).order_by('display_order', 'start_date', '-created_at')
    offers = shop.offers.filter(is_active=True).filter(
        Q(starts_at__isnull=True) | Q(starts_at__lte=timezone.now()),
        Q(ends_at__isnull=True) | Q(ends_at__gt=timezone.now()),
    )
    categories = products.exclude(category='').values_list('category', flat=True).distinct()
    return render(request, 'customer/shop.html', {'profile': profile, 'shop': shop, 'products': products, 'offers': offers, 'ads': ads, 'categories': categories})


@customer_required
def coin_rules(request):
    profile = request.user.customer_profile
    shop = profile.connected_shop
    rules = CoinRule.objects.filter(shop=shop, is_active=True, purchase_amount__in=(Decimal('1000.00'), Decimal('5000.00'), Decimal('10000.00'))) if shop else CoinRule.objects.none()
    ranges = {Decimal('1000.00'): '₹1,000–₹4,999', Decimal('5000.00'): '₹5,000–₹9,999', Decimal('10000.00'): '₹10,000+'}
    rule_slabs = [{
        'rule': rule,
        'range': ranges[rule.purchase_amount],
        'example_amount': rule.purchase_amount,
        'coins_earned': int(rule.purchase_amount // Decimal('100')) if rule.purchase_amount >= Decimal('1000.00') else 0,
        'total_value': (Decimal(int(rule.purchase_amount // Decimal('100'))) * rule.coin_value_per_coin).quantize(Decimal('0.01')),
    } for rule in rules if rule.purchase_amount in ranges]
    return render(request, 'shared/coin_rules.html', {
        'shop': shop, 'rules': rules,
        'rule_slabs': rule_slabs,
        'audience': 'customer',
    })


@customer_required
def product_detail(request, slug):
    profile = request.user.customer_profile
    if not profile.connected_shop_id:
        get_object_or_404(Product, pk=-1)
    product = get_object_or_404(
        Product.objects.select_related('shop').prefetch_related('gallery_images'),
        slug=slug,
        shop_id=profile.connected_shop_id,
        shop__status=Shop.Status.APPROVED,
        is_active=True,
    )
    if request.method == 'POST':
        try:
            quantity = int(request.POST.get('quantity', '1'))
            if quantity < 1:
                raise ValueError
            variant_id = request.POST.get('variant_id') or None
            with transaction.atomic():
                item = Product.objects.select_for_update().select_related('shop').get(
                    pk=product.pk, shop_id=profile.connected_shop_id, is_active=True,
                )
                if variant_id:
                    allowed_variant = ProductVariant.objects.filter(
                        pk=variant_id, variant_product=item, product__shop=item.shop,
                        variant_product__is_active=True,
                    ).select_related('variant_product').first()
                    if not allowed_variant:
                        raise ValidationError('Choose an available color option.')
                    item = Product.objects.select_for_update().select_related('shop').get(pk=allowed_variant.variant_product_id)
                    variant = allowed_variant
                else:
                    variant = None
                if item.stock < quantity:
                    raise ValidationError('The requested quantity is not available.')
                item.stock -= quantity
                item.save(update_fields=('stock', 'updated_at'))
                order = ProductOrder.objects.create(
                    shop=item.shop, customer=profile, product=item, variant=variant,
                    quantity=quantity, unit_price=item.effective_price,
                )
                from notifications.models import InAppNotification
                InAppNotification.objects.create(
                    user=item.shop.owner, event_key=f'product-order:{order.reference}',
                    title='New product order',
                    message=f'{request.user.get_full_name() or request.user.get_username()} ordered {quantity} × {item.name}.',
                    url='/shopkeeper/orders/',
                )
                transaction.on_commit(lambda owner=item.shop.owner_id, oid=order.pk: _push_product_order(owner, oid))
        except (ValueError, TypeError):
            messages.error(request, 'Enter a valid quantity.')
        except ValidationError as error:
            messages.error(request, error.messages[0])
        else:
            messages.success(request, 'Your order has been placed.')
            return redirect('customers:product_detail', slug=product.slug)
    images = list(product.gallery_images.all())
    if product.image:
        images.insert(0, product.image)
    variants = ProductVariant.objects.filter(
        Q(product=product) | Q(variant_product=product),
        product__shop=product.shop, variant_product__shop=product.shop,
        variant_product__is_active=True,
    ).select_related('product', 'variant_product')
    return render(request, 'customer/product_detail.html', {'product': product, 'shop': profile.connected_shop, 'gallery_images': images, 'color_variants': variants})


def _push_product_order(owner_id, order_id):
    from notifications.push import send_web_push
    order = ProductOrder.objects.select_related('customer__user', 'product').get(pk=order_id)
    send_web_push(user_id=owner_id, title='New product order', body=f'{order.customer.user.get_full_name() or order.customer.phone} ordered {order.quantity} × {order.product.name}.', url='/shopkeeper/orders/', tag=f'product-order-{order.reference}')


@customer_required
def profile(request):
    profile = request.user.customer_profile
    summary = get_customer_coin_summary(profile)
    wallet = summary['wallet']
    return render(request, 'accounts/profile_overview.html', {
        'profile': profile, 'shop': profile.connected_shop, 'wallet': wallet,
        'summary': {**summary, 'total_spent': summary['total_shopping'], 'total_coins': summary['active_coins']},
    })


@customer_required
@require_http_methods(['GET', 'POST'])
def delete_account(request):
    if request.method == 'POST':
        if request.POST.get('confirm_delete') != 'yes':
            return render(request, 'customer/delete_account.html', {'confirmation_error': 'Please confirm account deletion.'})
        deactivate_customer_account(request.user)
        logout(request)
        messages.success(request, 'Your account has been deactivated.')
        return redirect('core:home')
    return render(request, 'customer/delete_account.html')


@customer_required
def edit_profile(request):
    instance = request.user.customer_profile
    data = request.POST if request.method == 'POST' else None
    files = request.FILES if request.method == 'POST' else None
    form = CustomerProfileForm(data, files, instance=instance, user=request.user)
    if request.method == 'POST' and form.is_valid():
        form.save()
        messages.success(request, 'Your profile has been updated.')
        return redirect('customers:profile')
    return render(request, 'accounts/profile.html', {'form': form, 'profile_title': 'Edit profile', 'profile': instance})


@customer_required
def notification_settings(request):
    profile = request.user.customer_profile
    data = request.POST if request.method == 'POST' else None
    form = NotificationSettingsForm(data, instance=profile)
    if request.method == 'POST' and form.is_valid():
        form.save()
        messages.success(request, 'Notification settings saved.')
        return redirect('customers:notifications')
    return render(request, 'accounts/preferences.html', {
        'form': form, 'settings_title': 'Notification settings',
        'settings_description': 'Choose whether Shop Coin can send account and rewards updates.',
    })


@customer_required
def notification_inbox(request):
    from notifications.models import InAppNotification
    notifications = InAppNotification.objects.filter(user=request.user).exclude(
        event_key__startswith='bill-redemption:',
    ).exclude(url__startswith='/customer/redemptions/').order_by('-created_at', '-pk')
    return render(request, 'customer/notifications.html', {'notifications': notifications})


@customer_required
@require_POST
def mark_all_notifications_read(request):
    from notifications.models import InAppNotification
    notifications = InAppNotification.objects.filter(user=request.user, read_at__isnull=True).exclude(
        event_key__startswith='bill-redemption:',
    ).exclude(url__startswith='/customer/redemptions/')
    notifications.update(read_at=timezone.now())
    return redirect('customers:notification_inbox')


@customer_required
@require_POST
def open_notification(request, notification_id):
    from notifications.models import InAppNotification
    notification = get_object_or_404(InAppNotification, pk=notification_id, user=request.user)
    if notification.read_at is None:
        notification.read_at = timezone.now()
        notification.save(update_fields=('read_at',))
    target = notification.url
    if target and url_has_allowed_host_and_scheme(target, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
        return redirect(target)
    return redirect('customers:notification_inbox')


@customer_required
def privacy_settings(request):
    profile = request.user.customer_profile
    data = request.POST if request.method == 'POST' else None
    form = PrivacySettingsForm(data, instance=profile)
    if request.method == 'POST' and form.is_valid():
        form.save()
        messages.success(request, 'Privacy settings saved.')
        return redirect('customers:privacy')
    return render(request, 'accounts/preferences.html', {
        'form': form, 'settings_title': 'Privacy settings',
        'settings_description': 'Manage how your profile information is used in Shop Coin.',
    })


@method_decorator(customer_required, name='dispatch')
class CustomerPasswordChangeView(auth_views.PasswordChangeView):
    template_name = 'accounts/password_change.html'
    success_url = '/customer/profile/'


@method_decorator(customer_required, name='dispatch')
class CustomerPasswordChangeDoneView(auth_views.PasswordChangeDoneView):
    template_name = 'accounts/password_change_done.html'
