from django.contrib import messages
from django.contrib.auth.forms import PasswordChangeForm
from django.contrib.auth import update_session_auth_hash
from django.core import signing
from django.core.paginator import Paginator
from django.core.signing import BadSignature, SignatureExpired
from django.db import IntegrityError, transaction
from django.db.models import Count, DecimalField, ExpressionWrapper, F, Q, Sum, Value
from django.db.models.functions import Coalesce
from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods, require_POST
from accounts.decorators import shopkeeper_required
from accounts.forms import ShopkeeperCustomerEditForm, ShopkeeperCustomerForm, ShopkeeperProfileForm, _phone_variants
from accounts.models import CustomerProfile, UserProfile
from offers.models import ShopAd
from .forms import BillCustomerDetailsForm, ProductForm, ProductVariantForm, ShopAdForm, ShopForm
from .models import Product, ProductImage, ProductOrder, Shop
from accounts.services import create_customer_for_shopkeeper, deactivate_customer_account, resolve_customer_for_billing
from .access import get_current_shopkeeper_shop, is_approved_shop, shop_is_owned_by
from django.utils import timezone
from decimal import Decimal
from urllib.parse import urlencode
from transactions.models import Bill
from uuid import uuid4
from django.core.exceptions import ValidationError
from wallet.models import CoinRedemption, CoinRedemptionRequest, CoinRule
from wallet.services import get_available_bill_redemption, get_customer_coin_summary
from transactions.models import Credit, CreditPayment
from transactions.credit_forms import CreditCreateForm, CreditPaymentForm
from transactions.credit_services import create_credit, receive_credit_payment, reverse_bill_payment, reverse_credit_payment


@shopkeeper_required
def dashboard(request):
    shop = get_current_shopkeeper_shop(request.user)
    products = Product.objects.filter(shop__owner=request.user).order_by('-created_at')[:4]
    ads = ShopAd.objects.filter(shop__owner=request.user).order_by('display_order', 'start_date', '-created_at')[:3]
    today = timezone.localdate()
    today_bills = shop.bills.filter(issued_at__date=today, status=Bill.Status.COMPLETED) if shop else None
    today_totals = today_bills.aggregate(
        amount=Coalesce(Sum('total_amount'), Decimal('0.00'), output_field=DecimalField(max_digits=12, decimal_places=2)),
        coins=Coalesce(Sum('coins_earned'), Value(0)),
    ) if shop else {'amount': Decimal('0.00'), 'coins': 0}
    return render(request, 'shopkeeper/dashboard.html', {
        'shop': shop, 'products': products, 'ads': ads, 'today_sales': today_totals['amount'],
        'coins_issued': today_totals['coins'],
    })


@shopkeeper_required
def business_analytics(request):
    shop = get_current_shopkeeper_shop(request.user)
    if shop is None:
        messages.info(request, 'Create your shop profile to view business analytics.')
        return redirect('shops:dashboard')
    from .analytics import build_shop_analytics
    return render(request, 'shopkeeper/analytics.html', {
        'shop': shop, 'analytics': build_shop_analytics(shop, request),
    })


@shopkeeper_required
def credit_list(request):
    shop = get_current_shopkeeper_shop(request.user)
    if shop is None:
        return render(request, 'shopkeeper/credits.html', {'shop': None, 'credits': Credit.objects.none()})
    query = request.GET.get('q', '').strip()
    status = request.GET.get('status', '')
    credits = Credit.objects.filter(shop=shop).select_related('customer__user', 'bill')
    if query:
        credits = credits.filter(Q(customer__user__first_name__icontains=query) | Q(customer__user__last_name__icontains=query) | Q(customer__phone__icontains=query) | Q(customer__user__username__icontains=query))
    if status in Credit.Status.values:
        credits = credits.filter(status=status)
    remaining = ExpressionWrapper(F('original_amount') - F('paid_amount'), output_field=DecimalField(max_digits=12, decimal_places=2))
    today = timezone.localdate()
    active_credit_filter = Q(status__in=(Credit.Status.UNPAID, Credit.Status.PARTIAL), original_amount__gt=F('paid_amount'))
    issued_credit_filter = ~Q(status=Credit.Status.CANCELLED)
    summary = Credit.objects.filter(shop=shop).aggregate(
        outstanding=Coalesce(Sum(remaining, filter=active_credit_filter), Decimal('0.00'), output_field=DecimalField(max_digits=12, decimal_places=2)),
        customers=Count('customer_id', filter=active_credit_filter, distinct=True),
        today=Coalesce(Sum('original_amount', filter=issued_credit_filter & Q(created_at__date=today)), Decimal('0.00'), output_field=DecimalField(max_digits=12, decimal_places=2)),
        month=Coalesce(Sum('original_amount', filter=issued_credit_filter & Q(created_at__year=today.year, created_at__month=today.month)), Decimal('0.00'), output_field=DecimalField(max_digits=12, decimal_places=2)),
    )
    credit_groups = {}
    for credit in credits:
        group = credit_groups.setdefault(credit.customer_id, {
            'customer': credit.customer, 'remaining': Decimal('0.00'), 'credits': [],
        })
        group['remaining'] += credit.remaining_amount
        group['credits'].append(credit)
    return render(request, 'shopkeeper/credits.html', {
        'shop': shop, 'credits': credits, 'credit_groups': list(credit_groups.values()),
        'summary': summary, 'search_query': query, 'selected_status': status,
        'statuses': Credit.Status.choices,
    })


@shopkeeper_required
@require_http_methods(['GET', 'POST'])
def credit_create(request):
    shop = get_current_shopkeeper_shop(request.user)
    if shop is None or not is_approved_shop(shop):
        messages.error(request, 'An approved shop is required to create credit.')
        return redirect('shops:dashboard')
    form = CreditCreateForm(request.POST or None, shop=shop)
    if request.method == 'POST' and form.is_valid():
        try:
            credit = create_credit(shopkeeper=request.user, shop=shop, customer_id=form.cleaned_data['customer'].pk, amount=form.cleaned_data['amount'], description=form.cleaned_data['description'], due_date=form.cleaned_data['due_date'], reference=form.cleaned_data['reference'], bill_id=form.cleaned_data['bill'].pk if form.cleaned_data['bill'] else None)
        except ValidationError as error:
            form.add_error(None, '; '.join(error.messages))
        else:
            messages.success(request, 'Credit recorded. No coins were awarded at creation.')
            return redirect('shops:credit_detail', credit_id=credit.pk)
    return render(request, 'shopkeeper/credit_form.html', {'form': form, 'shop': shop, 'page_title': 'Create Udhar / Credit'})


@shopkeeper_required
@require_http_methods(['GET', 'POST'])
def credit_detail(request, credit_id):
    shop = get_current_shopkeeper_shop(request.user)
    credit = get_object_or_404(Credit.objects.select_related('customer__user', 'bill').prefetch_related('payments__coin_ledger'), pk=credit_id, shop=shop)
    form = CreditPaymentForm(request.POST or None, initial={'payment_reference': uuid4()})
    if request.method == 'POST' and form.is_valid():
        try:
            payment, created = receive_credit_payment(shopkeeper=request.user, shop=shop, credit_id=credit.pk, amount=form.cleaned_data['amount'], payment_reference=form.cleaned_data['payment_reference'])
        except ValidationError as error:
            form.add_error(None, '; '.join(error.messages))
        else:
            messages.success(request, f'Payment ₹{payment.amount:.2f} recorded.' if created else 'This payment was already recorded; no duplicate coins were issued.')
            return redirect('shops:credit_detail', credit_id=credit.pk)
    credit.refresh_from_db()
    return render(request, 'shopkeeper/credit_detail.html', {'credit': credit, 'form': form})


@shopkeeper_required
@require_POST
def credit_payment_reverse(request, credit_id, payment_id):
    shop = get_current_shopkeeper_shop(request.user)
    try:
        reverse_credit_payment(actor=request.user, shop=shop, payment_id=payment_id)
    except ValidationError as error:
        for message in error.messages:
            messages.error(request, message)
    else:
        messages.success(request, 'Payment reversed with a retained ledger record.')
    return redirect('shops:credit_detail', credit_id=credit_id)


@shopkeeper_required
@require_POST
def bill_payment_reverse(request, bill_id, payment_id):
    shop = get_current_shopkeeper_shop(request.user)
    try:
        reverse_bill_payment(actor=request.user, shop=shop, payment_id=payment_id)
    except ValidationError as error:
        for message in error.messages:
            messages.error(request, message)
    else:
        messages.success(request, 'Bill payment reversed with an auditable credit and wallet ledger adjustment.')
    return redirect('shops:bill_detail', bill_id=bill_id)


@shopkeeper_required
def my_products(request):
    products = Product.objects.filter(shop__owner=request.user).select_related('shop').order_by('-created_at')
    return render(request, 'shopkeeper/products.html', {'products': products})


@shopkeeper_required
def product_create(request):
    shop = get_current_shopkeeper_shop(request.user)
    if shop is None:
        messages.info(request, 'Create your shop profile before adding products.')
        return redirect('shops:shop_create')
    data = request.POST if request.method == 'POST' else None
    files = request.FILES if request.method == 'POST' else None
    form = ProductForm(data, files)
    if request.method == 'POST' and form.is_valid():
        product = form.save(commit=False)
        product.shop = shop
        product.save()
        images = request.FILES.getlist('gallery_images')
        for position, image in enumerate(images[:20]):
            ProductImage.objects.create(product=product, image=image, position=position)
        messages.success(request, f'{product.name} was added to your products.')
        return redirect('shops:products')
    return render(request, 'shopkeeper/product_form.html', {'form': form, 'page_title': 'Add product'})


@shopkeeper_required
def product_edit(request, pk):
    product = get_object_or_404(Product, pk=pk, shop__owner=request.user)
    data = request.POST if request.method == 'POST' else None
    files = request.FILES if request.method == 'POST' else None
    form = ProductForm(data, files, instance=product)
    if request.method == 'POST' and form.is_valid():
        product = form.save()
        start = product.gallery_images.count()
        for position, image in enumerate(request.FILES.getlist('gallery_images')[:20], start=start):
            ProductImage.objects.create(product=product, image=image, position=position)
        messages.success(request, f'{product.name} was updated.')
        return redirect('shops:products')
    return render(request, 'shopkeeper/product_form.html', {'form': form, 'product': product, 'page_title': 'Edit product'})


@shopkeeper_required
def product_orders(request):
    shop = get_current_shopkeeper_shop(request.user)
    orders = ProductOrder.objects.filter(shop=shop).select_related('customer__user', 'product').order_by('-created_at')
    return render(request, 'shopkeeper/product_orders.html', {'shop': shop, 'orders': orders})


@shopkeeper_required
@require_http_methods(['GET', 'POST'])
def product_variant_manage(request, pk, variant_id=None):
    shop = get_current_shopkeeper_shop(request.user)
    product = get_object_or_404(Product, pk=pk, shop=shop)
    variant = get_object_or_404(ProductVariant, pk=variant_id, product=product) if variant_id else None
    if request.method == 'POST' and request.POST.get('action') == 'delete' and variant:
        variant.delete()
        messages.success(request, 'Color variant removed.')
        return redirect('shops:product_variants', pk=product.pk)
    form = ProductVariantForm(request.POST or None, instance=variant, shop=shop, product=product)
    if request.method == 'POST' and request.POST.get('action') != 'delete' and form.is_valid():
        try:
            form.save()
        except IntegrityError:
            form.add_error('color_name', 'This color already has a related product.')
        else:
            messages.success(request, 'Color variant saved.')
            return redirect('shops:product_variants', pk=product.pk)
    variants = ProductVariant.objects.filter(product=product).select_related('variant_product')
    return render(request, 'shopkeeper/product_variants.html', {'product': product, 'form': form, 'variants': variants, 'editing': bool(variant)})


@shopkeeper_required
@require_POST
def product_image_manage(request, pk):
    product = get_object_or_404(Product, pk=pk, shop__owner=request.user)
    image_ids = request.POST.getlist('image_ids')
    action = request.POST.get('action')
    if action == 'delete':
        image = get_object_or_404(ProductImage, pk=request.POST.get('image_id'), product=product)
        image.image.delete(save=False)
        image.delete()
    elif action == 'reorder':
        by_id = {str(item.pk): item for item in ProductImage.objects.filter(product=product, pk__in=image_ids)}
        if len(image_ids) != len(set(image_ids)) or set(by_id) != set(image_ids):
            return HttpResponseBadRequest('Invalid image order.')
        with transaction.atomic():
            for position, image_id in enumerate(image_ids):
                image = by_id[image_id]
                ProductImage.objects.filter(pk=image.pk, product=product).update(position=position)
    else:
        return HttpResponseBadRequest('Invalid image action.')
    return redirect('shops:product_variants', pk=product.pk)


@shopkeeper_required
@require_http_methods(['GET', 'POST'])
def product_delete(request, pk):
    product = get_object_or_404(Product, pk=pk, shop__owner=request.user)
    if request.method == 'POST':
        name = product.name
        product.delete()
        messages.success(request, f'{name} was deleted.')
        return redirect('shops:products')
    return render(request, 'shopkeeper/product_confirm_delete.html', {'product': product})


@shopkeeper_required
def my_ads(request):
    ads = ShopAd.objects.filter(shop__owner=request.user).select_related('shop').order_by('display_order', 'start_date', '-created_at')
    return render(request, 'shopkeeper/ads.html', {'ads': ads})


@shopkeeper_required
def ad_create(request):
    shop = get_current_shopkeeper_shop(request.user)
    if shop is None:
        messages.info(request, 'Create your shop profile before creating an ad.')
        return redirect('shops:shop_create')
    data = request.POST if request.method == 'POST' else None
    files = request.FILES if request.method == 'POST' else None
    form = ShopAdForm(data, files)
    if request.method == 'POST' and form.is_valid():
        ad = form.save(commit=False)
        ad.shop = shop
        ad.save()
        messages.success(request, f'{ad.title} was created.')
        return redirect('shops:ads')
    return render(request, 'shopkeeper/ad_form.html', {'form': form, 'page_title': 'Create shop ad'})


@shopkeeper_required
def ad_edit(request, pk):
    ad = get_object_or_404(ShopAd, pk=pk, shop__owner=request.user)
    data = request.POST if request.method == 'POST' else None
    files = request.FILES if request.method == 'POST' else None
    form = ShopAdForm(data, files, instance=ad)
    if request.method == 'POST' and form.is_valid():
        form.save()
        messages.success(request, f'{ad.title} was updated.')
        return redirect('shops:ads')
    return render(request, 'shopkeeper/ad_form.html', {'form': form, 'ad': ad, 'page_title': 'Edit shop ad'})


@shopkeeper_required
@require_http_methods(['GET', 'POST'])
def ad_delete(request, pk):
    ad = get_object_or_404(ShopAd, pk=pk, shop__owner=request.user)
    if request.method == 'POST':
        title = ad.title
        ad.delete()
        messages.success(request, f'{title} was deleted.')
        return redirect('shops:ads')
    return render(request, 'shopkeeper/ad_confirm_delete.html', {'ad': ad})


@shopkeeper_required
@require_POST
def ad_toggle(request, pk):
    ad = get_object_or_404(ShopAd, pk=pk, shop__owner=request.user)
    ad.is_active = not ad.is_active
    ad.save(update_fields=('is_active', 'updated_at'))
    messages.success(request, f'{ad.title} is now {"active" if ad.is_active else "inactive"}.')
    return redirect('shops:ads')


@shopkeeper_required
def shop_form(request):
    shop = get_current_shopkeeper_shop(request.user)
    form = ShopForm(request.POST or None, request.FILES or None, instance=shop)
    if request.method == 'POST' and form.is_valid():
        shop = form.save(commit=False)
        if shop.pk is None:
            shop.owner = request.user
            shop.status = Shop.Status.PENDING
        shop.save()
        messages.success(request, 'Your shop details have been submitted for review.')
        return redirect('shops:dashboard')
    return render(request, 'shops/shop_form.html', {'form': form, 'shop': shop})


@shopkeeper_required
def shop_detail(request, slug):
    shop = get_object_or_404(Shop, slug=slug, owner=request.user)
    return render(request, 'shops/shop_form.html', {'form': ShopForm(instance=shop), 'shop': shop, 'read_only': True})


@shopkeeper_required
def customers(request):
    shop = get_current_shopkeeper_shop(request.user)
    connected_customers = CustomerProfile.objects.none()
    if shop:
        connected_customers = CustomerProfile.objects.filter(connected_shop=shop).select_related('user', 'user__profile').annotate(
            coin_balance=Coalesce('wallet__balance', Value(0)),
            total_spent=Coalesce(Sum('bills__total_amount', filter=Q(bills__shop=shop, bills__status=Bill.Status.COMPLETED)), Decimal('0.00'), output_field=DecimalField(max_digits=12, decimal_places=2)),
            total_bills=Count('bills', filter=Q(bills__shop=shop, bills__status=Bill.Status.COMPLETED), distinct=True),
            total_coins=Coalesce(Sum('bills__coins_earned', filter=Q(bills__shop=shop, bills__status=Bill.Status.COMPLETED)), Value(0)),
        )
        query = request.GET.get('q', '').strip()
        if query:
            connected_customers = connected_customers.filter(
                Q(user__first_name__icontains=query) | Q(user__last_name__icontains=query) |
                Q(phone__icontains=query) | Q(user__username__icontains=query)
            )
        connected_customers = connected_customers.order_by('is_deleted', 'user__first_name', 'user__last_name')
    return render(request, 'shopkeeper/customers.html', {
        'shop': shop, 'connected_customers': connected_customers,
        'customer_count': shop.connected_customers.count() if shop else 0,
        'search_query': request.GET.get('q', '').strip(),
    })


@shopkeeper_required
def sales(request):
    shop = get_current_shopkeeper_shop(request.user)
    bills = Bill.objects.filter(shop=shop).select_related('customer__user') if shop else Bill.objects.none()
    query = request.GET.get('q', '').strip()[:80]
    if query:
        bills = bills.filter(Q(bill_number__icontains=query) | Q(customer__user__first_name__icontains=query) | Q(customer__user__last_name__icontains=query) | Q(customer__phone__icontains=query))
    payment_status = request.GET.get('status', '')
    if payment_status in Bill.PaymentStatus.values:
        bills = bills.filter(payment_status=payment_status)
    page_obj = Paginator(bills, 25).get_page(request.GET.get('page'))
    return render(request, 'shopkeeper/sales.html', {'shop': shop, 'bills': page_obj, 'page_obj': page_obj, 'query': query, 'selected_status': payment_status, 'payment_statuses': Bill.PaymentStatus.choices})


@shopkeeper_required
@require_http_methods(['GET', 'POST'])
def bills(request):
    shop = get_current_shopkeeper_shop(request.user)
    if shop is None:
        messages.info(request, 'Create your shop profile before generating bills.')
        return redirect('shops:shop_create')
    query = request.GET.get('q', '').strip()
    direct_form = BillCustomerDetailsForm(request.POST or None)
    if request.method == 'POST' and direct_form.is_valid():
        name = direct_form.cleaned_data['name']
        phone = direct_form.cleaned_data['phone']
        matches = list(
            CustomerProfile.objects.filter(phone__in=_phone_variants(phone))
            .select_related('user', 'connected_shop', 'user__profile').order_by('pk')[:2]
        )
        if len(matches) > 1:
            direct_form.add_error('phone', 'More than one account matches this mobile number. Ask an administrator to resolve the duplicate records.')
        elif matches and (matches[0].is_deleted or not matches[0].user.is_active or matches[0].user.profile.is_deleted):
            direct_form.add_error('phone', 'This mobile number belongs to an inactive or deleted account.')
        elif matches and matches[0].user.profile.role != UserProfile.Role.CUSTOMER:
            direct_form.add_error('phone', 'This mobile number belongs to an account that cannot be billed as a customer.')
        elif matches and matches[0].connected_shop_id == shop.pk:
            return redirect('shops:create_bill_for_customer', customer_id=matches[0].pk)
        elif matches and matches[0].connected_shop_id and matches[0].connected_shop_id != shop.pk:
            external_token = signing.dumps(
                {'shop_id': shop.pk, 'customer_id': matches[0].pk},
                salt='shops.cross_shop_bill_lookup', compress=True,
            )
            return redirect(f"{reverse('shops:create_bill_for_customer', args=[matches[0].pk])}?lookup={external_token}")
        else:
            direct_token = signing.dumps(
                {'shop_id': shop.pk, 'name': name, 'phone': phone},
                salt='shops.direct_bill_customer', compress=True,
            )
            return redirect(f"{reverse('shops:create_bill_from_details')}?customer={direct_token}")
    customers = CustomerProfile.objects.filter(
        connected_shop=shop, is_deleted=False, user__is_active=True,
        user__profile__role='CUSTOMER', user__profile__is_deleted=False,
    ).select_related('user').order_by('user__first_name', 'user__last_name')
    if query:
        customers = customers.filter(
            Q(user__first_name__icontains=query) | Q(user__last_name__icontains=query) |
            Q(phone__icontains=query) | Q(user__username__icontains=query)
        )
    external_customer = None
    external_lookup_token = ''
    ambiguous_phone_match = False
    unconnected_customer_match = False
    unconnected_lookup_token = ''
    digits = ''.join(character for character in query if character.isdigit())
    if len(digits) >= 10:
        phone_matches = list(CustomerProfile.objects.filter(
            phone__in=_phone_variants(query), is_deleted=False, user__is_active=True,
            user__profile__role='CUSTOMER', user__profile__is_deleted=False,
        ).select_related('user', 'connected_shop').order_by('pk')[:2])
        if len(phone_matches) > 1:
            ambiguous_phone_match = True
        elif phone_matches:
            matched = phone_matches[0]
            if matched.connected_shop_id is None:
                unconnected_customer_match = True
                unconnected_lookup_token = signing.dumps(
                    {
                        'shop_id': shop.pk,
                        'name': matched.user.get_full_name().strip() or matched.user.username,
                        'phone': matched.phone,
                    }, salt='shops.direct_bill_customer', compress=True,
                )
            elif matched.connected_shop_id != shop.pk:
                external_customer = matched
                external_lookup_token = signing.dumps(
                    {'shop_id': shop.pk, 'customer_id': matched.pk},
                    salt='shops.cross_shop_bill_lookup', compress=True,
                )
    page_obj = Paginator(customers, 30).get_page(request.GET.get('page'))
    return render(request, 'shopkeeper/bills.html', {
        'shop': shop, 'customers': page_obj, 'page_obj': page_obj, 'search_query': query,
        'external_customer': external_customer, 'external_lookup_token': external_lookup_token,
        'ambiguous_phone_match': ambiguous_phone_match,
        'unconnected_customer_match': unconnected_customer_match,
        'unconnected_lookup_token': unconnected_lookup_token, 'direct_form': direct_form,
    })


@shopkeeper_required
@transaction.atomic
@require_http_methods(['GET', 'POST'])
def create_bill_for_customer(request, customer_id):
    return _create_bill_form(request, customer_id=customer_id)


@shopkeeper_required
@transaction.atomic
@require_http_methods(['GET', 'POST'])
def create_bill_from_details(request):
    shop = get_current_shopkeeper_shop(request.user)
    if shop is None or not is_approved_shop(shop):
        messages.info(request, 'An approved shop is required to generate a bill.')
        return redirect('shops:dashboard')
    try:
        details = signing.loads(
            request.GET.get('customer', ''), salt='shops.direct_bill_customer', max_age=30 * 60,
        )
    except (BadSignature, SignatureExpired):
        raise Http404
    if details.get('shop_id') != shop.pk:
        raise Http404
    name = ' '.join(str(details.get('name', '')).split())[:150]
    phone = str(details.get('phone', '')).strip()
    if not name or not phone:
        raise Http404
    return _create_bill_form(request, direct_customer={'name': name, 'phone': phone})


def _create_bill_form(request, *, customer_id=None, direct_customer=None):
    from uuid import uuid4
    from django.core.exceptions import ValidationError
    from transactions.forms import BillDetailsForm, BillItemFormSet
    from transactions.models import Bill
    from transactions.services import create_bill

    shop = get_current_shopkeeper_shop(request.user)
    if shop is None or not is_approved_shop(shop):
        messages.info(request, 'An approved shop is required to generate a bill.')
        return redirect('shops:dashboard')
    customer = None
    if direct_customer is None:
        customer = get_object_or_404(
            CustomerProfile.objects.select_related('user', 'connected_shop'),
            pk=customer_id, is_deleted=False,
            user__is_active=True, user__profile__role='CUSTOMER', user__profile__is_deleted=False,
        )
    is_connected_customer = customer is None or customer.connected_shop_id == shop.pk
    if direct_customer is not None:
        possible_matches = list(CustomerProfile.objects.filter(
            phone__in=_phone_variants(direct_customer['phone']),
        ).select_related('user', 'connected_shop', 'user__profile').order_by('pk')[:2])
        if len(possible_matches) > 1:
            raise Http404
        if possible_matches:
            matched = possible_matches[0]
            if matched.is_deleted or matched.user.profile.is_deleted or not matched.user.is_active:
                raise Http404
            if matched.connected_shop_id == shop.pk:
                return redirect('shops:create_bill_for_customer', customer_id=matched.pk)
            if matched.connected_shop_id and matched.connected_shop_id != shop.pk:
                token = signing.dumps(
                    {'shop_id': shop.pk, 'customer_id': matched.pk},
                    salt='shops.cross_shop_bill_lookup', compress=True,
                )
                url = reverse('shops:create_bill_for_customer', args=[matched.pk])
                return redirect(f'{url}?{urlencode({"lookup": token})}')
            direct_customer['name'] = matched.user.get_full_name().strip() or direct_customer['name']
            direct_customer['phone'] = matched.phone
    elif not is_connected_customer:
        try:
            lookup = signing.loads(
                request.GET.get('lookup', ''),
                salt='shops.cross_shop_bill_lookup', max_age=15 * 60,
            )
        except (BadSignature, SignatureExpired):
            raise Http404
        if (
            customer.connected_shop_id is None
            or lookup.get('shop_id') != shop.pk
            or lookup.get('customer_id') != customer.pk
        ):
            raise Http404
    active_tiers = set(CoinRule.objects.filter(shop=shop, is_active=True, purchase_amount__in=(Decimal('1000.00'), Decimal('5000.00'), Decimal('10000.00'))).values_list('purchase_amount', flat=True))
    has_active_coin_rule = (
        not is_connected_customer
        or active_tiers == {Decimal('1000.00'), Decimal('5000.00'), Decimal('10000.00')}
    )
    has_previous_bill = Bill.objects.filter(shop=shop, customer=customer, status=Bill.Status.COMPLETED).exists()
    coin_summary = get_available_bill_redemption(customer=customer, shop=shop) if has_previous_bill else None
    available_redemption_coins = coin_summary['redeemable_coins'] if coin_summary else 0
    can_apply_redemption = bool(has_previous_bill and CoinRedemption.objects.filter(
        shop=shop, customer=customer, status=CoinRedemption.Status.COMPLETED,
        applied_bill__isnull=True, source_bill__isnull=False,
        source_bill__status=Bill.Status.COMPLETED,
    ).exists())
    form_redemption_options = {
        'available_redemption_coins': available_redemption_coins,
        'allow_redemption_apply': can_apply_redemption,
    }

    if request.method == 'POST':
        form = BillDetailsForm(
            request.POST, shop=shop, customer=customer,
            customer_phone=direct_customer['phone'] if direct_customer else None,
            allow_whatsapp_consent=is_connected_customer, **form_redemption_options,
        )
        item_formset = BillItemFormSet(request.POST, prefix='items', form_kwargs={'shop': shop})
        if form.is_valid() and item_formset.is_valid():
            active_forms = [line for line in item_formset.forms if line.cleaned_data and not line.cleaned_data.get('DELETE')]
            subtotal = sum((line.cleaned_data['unit_price'] * line.cleaned_data['quantity'] for line in active_forms), Decimal('0.00'))
            discount = form.cleaned_data.get('discount') or Decimal('0.00')
            if discount > subtotal:
                form.add_error('discount', 'Discount cannot be greater than the subtotal.')
            else:
                bill = None
                bill_customer = customer
                try:
                    with transaction.atomic():
                        actual_customer = customer
                        if actual_customer is None:
                            actual_customer = resolve_customer_for_billing(
                                request.user, shop, name=direct_customer['name'], phone=direct_customer['phone'],
                            )
                        bill_customer = actual_customer
                        actual_is_connected = actual_customer.connected_shop_id == shop.pk
                        bill, created = create_bill(
                            shopkeeper=request.user, shop=shop, customer_id=actual_customer.pk,
                            idempotency_key=form.cleaned_data['idempotency_key'],
                            discount=discount, items=[line.cleaned_data for line in active_forms],
                            payment_received=form.cleaned_data.get('payment_received'),
                            redemption_to_apply=form.cleaned_data.get('redemption_to_apply'),
                            redemption_coins=form.cleaned_data.get('redemption_coins') or 0,
                            grant_whatsapp_consent=form.cleaned_data.get('request_whatsapp_consent') is True,
                            allow_cross_shop=not actual_is_connected,
                        )
                except IntegrityError:
                    bill_query = Bill.objects.filter(
                        idempotency_key=form.cleaned_data['idempotency_key'], shop=shop,
                    )
                    if bill_customer is not None:
                        bill_query = bill_query.filter(customer=bill_customer)
                    bill = bill_query.first()
                    if bill is None:
                        raise
                    created = False
                except ValidationError as error:
                    for message in error.messages:
                        form.add_error(None, message)
                else:
                    messages.success(request, f'Bill {bill.bill_number} was generated successfully.')
                    return redirect('shops:bill_detail', bill_id=bill.pk)
                if bill is not None:
                    messages.info(request, 'This bill was already submitted. No additional coins were added.')
                    return redirect('shops:bill_detail', bill_id=bill.pk)
    else:
        form = BillDetailsForm(
            initial={'idempotency_key': uuid4(), 'discount': Decimal('0.00')},
            shop=shop, customer=customer,
            customer_phone=direct_customer['phone'] if direct_customer else None,
            allow_whatsapp_consent=is_connected_customer, **form_redemption_options,
        )
        item_formset = BillItemFormSet(prefix='items', form_kwargs={'shop': shop})
    return render(request, 'shopkeeper/bill_form.html', {
        'shop': shop, 'customer': customer,
        'customer_display_name': customer.user.get_full_name().strip() if customer else direct_customer['name'],
        'customer_phone': customer.phone if customer else direct_customer['phone'],
        'customer_email': customer.user.email if customer else '',
        'customer_avatar_initial': (customer.user.first_name if customer else direct_customer['name'])[:1].upper(),
        'form': form, 'item_formset': item_formset,
        'has_active_coin_rule': has_active_coin_rule, 'has_previous_bill': has_previous_bill,
        'coin_summary': coin_summary, 'available_redemption_coins': available_redemption_coins,
        'can_apply_redemption': can_apply_redemption,
        'customer_has_whatsapp_consent': form.customer_has_whatsapp_consent,
        'customer_has_valid_whatsapp_phone': form.customer_has_valid_whatsapp_phone,
        'can_request_whatsapp_consent': form.can_request_whatsapp_consent,
        'is_connected_customer': is_connected_customer,
    })


@shopkeeper_required
def bill_detail(request, bill_id):
    shop = get_current_shopkeeper_shop(request.user)
    bill = get_object_or_404(Bill.objects.select_related('shop', 'customer__user', 'coin_rule').prefetch_related('items', 'applied_redemptions', 'edit_history', 'payments__coin_ledger', 'payments__reversal', 'credits__payments__coin_ledger', 'credits__payments__reversal'), pk=bill_id, shop=shop)
    payment_history = [{'payment': payment, 'is_credit_payment': False} for payment in bill.payments.all()]
    for credit in bill.credits.all():
        payment_history.extend({'payment': payment, 'is_credit_payment': True} for payment in credit.payments.all())
    payment_history.sort(key=lambda item: item['payment'].created_at)
    redemption_request = CoinRedemptionRequest.objects.filter(requested_bill=bill).first()
    edit_deadline = None
    can_edit_bill = bill.created_by_id == request.user.pk and bill.status == Bill.Status.COMPLETED
    legacy_redemption_pending = bool(
        redemption_request
        and bill.status == Bill.Status.PENDING_REDEMPTION
        and redemption_request.status in (
            CoinRedemptionRequest.Status.PENDING_CUSTOMER,
            CoinRedemptionRequest.Status.PENDING_SHOPKEEPER,
            CoinRedemptionRequest.Status.EXPIRED,
            CoinRedemptionRequest.Status.REJECTED,
        )
    )
    _set_bill_wa_me_url(bill)
    return render(request, 'shopkeeper/bill_detail.html', {'bill': bill, 'audience': 'shopkeeper', 'payment_history': payment_history, 'can_edit_bill': can_edit_bill, 'edit_deadline': edit_deadline, 'redemption_request': redemption_request, 'legacy_redemption_pending': legacy_redemption_pending, 'edit_history': bill.edit_history.all()})


def _set_bill_wa_me_url(bill):
    from urllib.parse import quote
    from django.urls import reverse
    from notifications.whatsapp import _normalize_phone
    try:
        phone = _normalize_phone(bill.customer.phone)
    except ValueError:
        bill.whatsapp_phone_valid = False
        bill.whatsapp_wa_url = ''
        return
    bill.whatsapp_phone_valid = True
    customer_name = bill.customer.user.get_full_name().strip() or bill.customer.user.get_username()
    bill.shop_url = f'https://shopcoin.in{reverse("customers:shop_by_slug", args=[bill.shop.slug])}'
    bill.login_url = 'https://shopcoin.in/customer/login/'
    message = (
        f'नमस्ते {customer_name} जी! 🙏\n\n'
        f'आपने हमारी दुकान {bill.shop.name} से ₹{bill.total_amount:.2f} की खरीदारी की है।\n'
        f'Bill Number: {bill.bill_number}\n\n'
        'हमारी दुकान से खरीदारी करने के लिए आपका बहुत-बहुत धन्यवाद! ❤️\n\n'
        '🛍️ हमारी दुकान के सभी Products देखने और अगली खरीदारी करने के लिए यहाँ क्लिक करें:\n\n'
        f'👉 {bill.shop.name} के Products और Coins देखें: '
        f'{bill.shop_url}\n\n'
        f'👉 OPEN {bill.login_url}\n\n'
        'अपने मोबाइल नंबर से लॉगिन करें।\n\n'
        'आपका दिन शुभ हो! 😊🎉'
    )
    earned_value = bill.coin_value_amount or Decimal('0.00')
    if earned_value > 0:
        reward_text = (
            f'🎉 इस खरीदारी पर आपको ₹{earned_value:.2f} के ShopCoin मिले हैं!\n\n'
            f'💰 इन ₹{earned_value:.2f} ShopCoin का इस्तेमाल आप हमारी दुकान से अगली खरीदारी पर डिस्काउंट पाने के लिए कर सकते हैं।\n\n'
        )
        marker = 'हमारी दुकान से खरीदारी करने के लिए आपका बहुत-बहुत धन्यवाद! ❤️\n\n'
        message = message.replace(marker, marker + reward_text)
    bill.whatsapp_wa_url = f'https://wa.me/{phone}?text={quote(message, safe="")}'


@shopkeeper_required
@require_http_methods(['GET', 'POST'])
def bill_edit(request, bill_id):
    from transactions.forms import BillEditForm, BillItemFormSet
    from transactions.services_bill_edit import edit_bill

    bill = get_object_or_404(
        Bill.objects.select_related('shop', 'customer__user').prefetch_related('items', 'edit_history'),
        pk=bill_id, shop__owner=request.user,
    )
    if not shop_is_owned_by(request.user, bill.shop) or bill.created_by_id != request.user.pk:
        from django.http import Http404
        raise Http404
    deadline = None
    if bill.status != Bill.Status.COMPLETED:
        messages.error(request, 'Only completed bills can be edited.')
        return redirect('shops:bill_detail', bill_id=bill.pk)

    initial_items = [
        {'product': item.product_id, 'product_name': item.product_name, 'quantity': item.quantity, 'unit_price': item.unit_price}
        for item in bill.items.all()
    ]
    if request.method == 'POST':
        form = BillEditForm(request.POST, bill_total=bill.total_amount)
        item_formset = BillItemFormSet(request.POST, prefix='items', form_kwargs={'shop': bill.shop})
        if form.is_valid() and item_formset.is_valid():
            active_items = [item.cleaned_data for item in item_formset.forms if item.cleaned_data and not item.cleaned_data.get('DELETE')]
            if not active_items:
                item_formset.forms[0].add_error(None, 'At least one product is required.')
            else:
                try:
                    edit_bill(
                        bill_id=bill.pk, actor=request.user, shop=bill.shop,
                        reason=form.cleaned_data['reason'], discount=form.cleaned_data.get('discount') or Decimal('0.00'),
                        discount_mode=form.cleaned_data.get('discount_mode') or 'fixed',
                        items=active_items,
                        paid_amount=form.cleaned_data.get('paid_amount'),
                    )
                except ValidationError as error:
                    form.add_error(None, '; '.join(error.messages))
                else:
                    messages.success(request, f'Bill {bill.bill_number} was updated.')
                    return redirect('shops:sales')
    else:
        form = BillEditForm(initial={'discount': bill.merchant_discount, 'discount_mode': 'fixed', 'paid_amount': bill.paid_amount}, bill_total=bill.total_amount)
        item_formset = BillItemFormSet(prefix='items', initial=initial_items, form_kwargs={'shop': bill.shop})
    catalog_products = [
        {'id': product.pk, 'name': product.name, 'price': str(product.effective_price)}
        for product in Product.objects.filter(shop=bill.shop, is_active=True).only('id', 'name', 'price', 'discount_price').order_by('name')
    ]
    return render(request, 'shopkeeper/bill_edit.html', {
        'bill': bill, 'form': form, 'item_formset': item_formset, 'edit_deadline': deadline,
        'catalog_products': catalog_products,
    })


@shopkeeper_required
@require_http_methods(['GET', 'POST'])
def bill_delete(request, bill_id):
    shop = get_current_shopkeeper_shop(request.user)
    bill = get_object_or_404(Bill.objects.select_related('customer'), pk=bill_id, shop=shop)
    if request.method == 'POST':
        from transactions.bill_management import cancel_bill_with_reversals
        try:
            cancel_bill_with_reversals(bill_id=bill.pk, actor=request.user, shop=shop)
        except ValidationError as error:
            for message in error.messages:
                messages.error(request, message)
        else:
            messages.success(request, f'Bill {bill.bill_number} was cancelled. Payment and coin reversals were recorded in the audit history.')
            return redirect('shops:customer_detail', customer_id=bill.customer_id)
    bill.refresh_from_db()
    can_delete = bill.status == Bill.Status.COMPLETED
    return render(request, 'shopkeeper/bill_confirm_delete.html', {'bill': bill, 'can_delete': can_delete})


@shopkeeper_required
def customer_detail(request, customer_id):
    shop = get_current_shopkeeper_shop(request.user)
    customer = get_object_or_404(
        CustomerProfile.objects.select_related('user'), pk=customer_id,
        connected_shop=shop, is_deleted=False, user__is_active=True,
        user__profile__role='CUSTOMER', user__profile__is_deleted=False,
    )
    bills = list(Bill.objects.filter(shop=shop, customer=customer).prefetch_related('items', 'edit_history'))
    for bill in bills:
        bill.can_shopkeeper_edit = (
            bill.created_by_id == request.user.pk and bill.status == Bill.Status.COMPLETED
        )
    for bill in bills:
        _set_bill_wa_me_url(bill)
    coin_summary = get_customer_coin_summary(customer, shop)
    wallet = coin_summary['wallet']
    summary = {
        **coin_summary,
        'total_spent': coin_summary['total_shopping'],
        'total_bills': coin_summary['total_bills'],
        'total_coins': coin_summary['active_coins'],
        'current_coin_value': coin_summary['current_coin_value'],
        'current_reward_value': coin_summary['current_reward_value'],
    }
    redemptions = CoinRedemption.objects.filter(customer=customer, shop=shop).select_related('redeemed_by', 'source_bill', 'applied_bill').order_by('-redeemed_at')
    redemption_requests = CoinRedemptionRequest.objects.filter(customer=customer, shop=shop).select_related('source_bill', 'redemption').order_by('-created_at')
    return render(request, 'shopkeeper/customer_detail.html', {
        'shop': shop, 'customer': customer, 'bills': bills, 'summary': summary, 'wallet': wallet,
        'redemptions': redemptions, 'redemption_requests': redemption_requests,
    })


@shopkeeper_required
@require_http_methods(['GET', 'POST'])
def customer_edit(request, customer_id):
    shop = get_current_shopkeeper_shop(request.user)
    customer = get_object_or_404(
        CustomerProfile.objects.select_related('user'), pk=customer_id,
        connected_shop=shop, is_deleted=False, user__is_active=True,
        user__profile__role='CUSTOMER', user__profile__is_deleted=False,
    )
    form = ShopkeeperCustomerEditForm(request.POST or None, request.FILES or None, instance=customer, user=customer.user, shop=shop)
    if request.method == 'POST' and form.is_valid():
        form.save()
        messages.success(request, 'Customer details were updated. Purchase history and coin balance were preserved.')
        return redirect('shops:customer_detail', customer_id=customer.pk)
    return render(request, 'shopkeeper/customer_edit.html', {'shop': shop, 'customer': customer, 'form': form})


@shopkeeper_required
@require_http_methods(['GET', 'POST'])
def customer_delete(request, customer_id):
    shop = get_current_shopkeeper_shop(request.user)
    customer = get_object_or_404(
        CustomerProfile.objects.select_related('user'), pk=customer_id,
        connected_shop=shop, is_deleted=False, user__is_active=True,
        user__profile__role='CUSTOMER', user__profile__is_deleted=False,
    )
    if request.method == 'POST':
        deactivate_customer_account(customer.user)
        messages.success(request, 'Customer account deactivated. Bills and transaction history have been retained.')
        return redirect('shops:customers')
    return render(request, 'shopkeeper/customer_confirm_delete.html', {'shop': shop, 'customer': customer})


@shopkeeper_required
@require_POST
def resolve_legacy_bill_redemption(request, request_id):
    shop = get_current_shopkeeper_shop(request.user)
    redemption_request = get_object_or_404(CoinRedemptionRequest, pk=request_id, shop=shop)
    if redemption_request.requested_bill_id is None:
        from django.http import Http404
        raise Http404
    from transactions.redemption_services import finalize_legacy_bill_without_redemption
    try:
        bill, _ = finalize_legacy_bill_without_redemption(
            request_obj=redemption_request, shopkeeper=request.user, shop=shop,
        )
    except ValidationError as error:
        for message in error.messages:
            messages.error(request, message)
    else:
        messages.info(request, 'The legacy bill was finalized without coin redemption. No coins were deducted.')
        if bill:
            return redirect('shops:bill_detail', bill_id=bill.pk)
    return redirect('shops:bill_detail', bill_id=redemption_request.requested_bill_id)


@shopkeeper_required
def coin_rules(request):
    shop = get_current_shopkeeper_shop(request.user)
    rules = CoinRule.objects.filter(shop=shop, is_active=True, purchase_amount__in=(Decimal('1000.00'), Decimal('5000.00'), Decimal('10000.00'))) if shop else CoinRule.objects.none()
    ranges = {Decimal('1000.00'): '₹1,000–₹4,999', Decimal('5000.00'): '₹5,000–₹9,999', Decimal('10000.00'): '₹10,000+'}
    rule_slabs = [{
        'rule': rule, 'range': ranges[rule.purchase_amount],
        'example_amount': rule.purchase_amount,
        'coins_earned': int(rule.purchase_amount // Decimal('100')) if rule.purchase_amount >= Decimal('1000.00') else 0,
        'total_value': (Decimal(int(rule.purchase_amount // Decimal('100'))) * rule.coin_value_per_coin).quantize(Decimal('0.01')),
    } for rule in rules if rule.purchase_amount in ranges]
    return render(request, 'shared/coin_rules.html', {
        'shop': shop, 'rules': rules,
        'rule_slabs': rule_slabs,
        'audience': 'shopkeeper',
    })


@shopkeeper_required
@require_http_methods(['GET', 'POST'])
def customer_create(request):
    shop = get_current_shopkeeper_shop(request.user)
    if shop is None:
        messages.info(request, 'Create your shop profile before adding customers.')
        return redirect('shops:shop_create')
    if not is_approved_shop(shop):
        messages.info(request, 'Your shop must be approved before you can add customers.')
        return redirect('shops:customers')
    form = ShopkeeperCustomerForm(request.POST or None, request.FILES or None, shop=shop)
    if request.method == 'POST' and form.is_valid():
        try:
            customer = create_customer_for_shopkeeper(request.user, shop, form.cleaned_data)
        except IntegrityError:
            existing = CustomerProfile.objects.filter(phone=form.cleaned_data['phone'], is_deleted=False).select_related('connected_shop').first()
            if existing and existing.connected_shop_id == shop.pk:
                form.add_error('phone', 'This customer is already registered with your shop.')
            else:
                form.add_error('phone', 'This mobile number is already registered with another shop.')
        else:
            messages.success(request, f'{customer.user.get_full_name()} was added to {shop.name}.')
            return redirect('shops:customers')
    return render(request, 'shopkeeper/customer_form.html', {'form': form, 'shop': shop})


@shopkeeper_required
def placeholder(request, title):
    return render(request, 'shared/placeholder.html', {'title': title})


@shopkeeper_required
def profile(request):
    instance = request.user.shopkeeper_profile
    shop = Shop.objects.filter(owner=request.user).first()
    form = ShopkeeperProfileForm(
        request.POST or None, request.FILES or None, instance=instance,
        user=request.user, shop=shop,
    )
    if request.method == 'POST' and form.is_valid():
        form.save()
        messages.success(request, 'Your profile has been updated.')
        return redirect('shops:profile')
    return render(request, 'accounts/profile.html', {
        'form': form, 'profile_title': 'Your profile', 'shop': shop,
        'customer_count': shop.connected_customers.count() if shop else 0,
    })


@shopkeeper_required
@require_http_methods(['GET', 'POST'])
def password_change(request):
    form = PasswordChangeForm(request.user, request.POST or None)
    if request.method == 'POST' and form.is_valid():
        user = form.save()
        update_session_auth_hash(request, user)
        messages.success(request, 'Your password has been changed.')
        return redirect('shops:profile')
    return render(request, 'accounts/password_change.html', {'form': form, 'profile_title': 'Change password'})
