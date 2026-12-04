from decimal import Decimal, InvalidOperation
from uuid import UUID
import logging

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Sum
from django.db.models.functions import Coalesce
from django.utils import timezone

from accounts.models import CustomerProfile
from shops.access import shop_is_owned_by
from shops.models import Product
from wallet.models import CoinLedger, CoinRedemption, CoinRedemptionRequest, Wallet
from wallet.models import CoinRule
from wallet.services import (
    COINS_PER_HUNDRED, _available_bill_redemption_summary,
    calculate_coins_for_purchase, calculate_redemption_allocation,
    get_coin_source_summary, redeem_customer_coins,
)

from .models import (
    Bill, BillItem, BillPayment, BillPaymentReversal, Credit,
    CreditPaymentReversal,
)


CENT = Decimal('0.01')
logger = logging.getLogger(__name__)


@transaction.atomic
def create_bill(*, shopkeeper, shop, customer_id, idempotency_key, discount, items, payment_received=None, redemption_to_apply=None, redemption_coins=0, grant_whatsapp_consent=False, allow_cross_shop=False):
    try:
        key = UUID(str(idempotency_key))
        discount = Decimal(discount).quantize(CENT)
    except (ValueError, TypeError, InvalidOperation):
        raise ValidationError('The bill form is invalid. Reload it and try again.')
    try:
        redemption_coins = int(redemption_coins or 0)
    except (ValueError, TypeError):
        raise ValidationError('Enter a valid number of ShopCoins to redeem.')
    if redemption_coins < 0:
        raise ValidationError('ShopCoin redemption quantity cannot be negative.')

    existing = Bill.objects.select_for_update().filter(idempotency_key=key).first()
    if existing:
        if existing.shop_id == shop.pk and existing.customer_id == int(customer_id):
            return existing, False
        raise ValidationError('This bill submission has already been used. Reload the form to create a new bill.')

    if not shop_is_owned_by(shopkeeper, shop):
        raise ValidationError('You can only create bills for your own shop.')
    if discount < 0:
        raise ValidationError('Discount cannot be negative.')

    customer = CustomerProfile.objects.select_for_update().filter(
        pk=customer_id,
        is_deleted=False,
        user__is_active=True,
        user__profile__role='CUSTOMER',
        user__profile__is_deleted=False,
    ).first()
    if customer is None:
        raise ValidationError('This customer is not active.')
    is_connected_customer = customer.connected_shop_id == shop.pk
    if not is_connected_customer and (not allow_cross_shop or customer.connected_shop_id is None):
        raise ValidationError('This customer must remain connected to their current shop. Search their mobile number before billing at another shop.')
    if not is_connected_customer:
        if redemption_to_apply or redemption_coins:
            raise ValidationError('ShopCoins cannot be redeemed on a bill from a shop the customer is not connected to.')
        # A cross-shop bill may use existing consent for its bill notification,
        # but this billing interaction cannot grant or change that consent.
        grant_whatsapp_consent = False
    if is_connected_customer:
        active_tiers = set(CoinRule.objects.filter(shop=shop, is_active=True, purchase_amount__in=(Decimal('1000.00'), Decimal('5000.00'), Decimal('10000.00'))).values_list('purchase_amount', flat=True))
        if active_tiers != {Decimal('1000.00'), Decimal('5000.00'), Decimal('10000.00')}:
            raise ValidationError('Coin earning rule is not configured for this shop. Please configure a Coin Rule before creating the bill.')
    if grant_whatsapp_consent:
        from notifications.whatsapp import is_valid_whatsapp_phone
        if not is_valid_whatsapp_phone(customer.phone):
            raise ValidationError('A valid WhatsApp number is required before recording consent.')

    applied_redemption = None
    if redemption_to_apply:
        applied_redemption = CoinRedemption.objects.select_for_update().filter(
            pk=getattr(redemption_to_apply, 'pk', redemption_to_apply), shop=shop,
            customer=customer, applied_bill__isnull=True, status=CoinRedemption.Status.COMPLETED,
            source_bill__isnull=False, source_bill__status=Bill.Status.COMPLETED,
            source_bill__shop=shop, source_bill__customer=customer,
        ).first()
        if applied_redemption is None:
            raise ValidationError('This confirmed redemption is no longer available for this bill.')

    normalized_items = []
    catalog_product_ids = set()
    subtotal = Decimal('0.00')
    for line in items:
        product = line.get('product')
        if product:
            product = Product.objects.filter(pk=product.pk, shop=shop, is_active=True).first()
            if product is None:
                raise ValidationError('A selected product does not belong to your shop.')
        name = (line.get('product_name') or '').strip()
        if not name and product:
            name = product.name
        if not name:
            raise ValidationError('Enter a product name for each bill item.')
        try:
            quantity = int(line.get('quantity'))
            unit_price = Decimal(line.get('unit_price')).quantize(CENT)
        except (ValueError, TypeError, InvalidOperation):
            raise ValidationError('Enter a valid quantity and price for each item.')
        if quantity < 1 or unit_price < 0:
            raise ValidationError('Quantity must be at least 1 and price cannot be negative.')
        if product:
            catalog_product_ids.add(product.pk)
        line_total = (unit_price * quantity).quantize(CENT)
        subtotal += line_total
        normalized_items.append({
            'product': product,
            'product_name': name[:180],
            'quantity': quantity,
            'unit_price': unit_price,
            'line_total': line_total,
        })

    subtotal = subtotal.quantize(CENT)
    if not normalized_items:
        raise ValidationError('Add at least one product to the bill.')
    redemption_allocation = None
    if redemption_coins:
        if applied_redemption:
            raise ValidationError('Choose either an earlier confirmed redemption or ShopCoin redemption for this bill, not both.')
        if not Bill.objects.filter(shop=shop, customer=customer, status=Bill.Status.COMPLETED).exists():
            raise ValidationError('Coin redemption is available after the customer’s first completed bill.')
        redemption_summary = _available_bill_redemption_summary(customer=customer, shop=shop)
        redemption_allocation = calculate_redemption_allocation(redemption_summary, redemption_coins)
        if redemption_allocation['reward_value'] <= 0:
            raise ValidationError('The selected coins have no redeemable saved value.')
        discount += redemption_allocation['reward_value']
    if applied_redemption:
        discount += applied_redemption.reward_value
    if applied_redemption and redemption_coins:
        raise ValidationError('Choose either an earlier confirmed redemption or ShopCoin redemption for this bill, not both.')
    if discount > subtotal:
        raise ValidationError('Discount cannot be greater than the subtotal.')

    # Keep catalog ownership/active checks protected against concurrent edits;
    # inventory counts no longer affect bill acceptance or product records.
    locked_products = set(Product.objects.select_for_update().filter(
        pk__in=catalog_product_ids, shop=shop, is_active=True,
    ).values_list('pk', flat=True))
    if locked_products != catalog_product_ids:
        raise ValidationError('A selected product is no longer available in your shop.')

    total_amount = (subtotal - discount).quantize(CENT)
    if payment_received is None:
        # Preserve the previous service contract for trusted internal callers;
        # the bill form always submits the actual received amount explicitly.
        payment_received = total_amount
    try:
        payment_received = Decimal(payment_received).quantize(CENT)
    except (ValueError, TypeError, InvalidOperation):
        raise ValidationError('Enter a valid payment received amount.')
    if payment_received < 0:
        raise ValidationError('Payment received cannot be negative.')
    if payment_received > total_amount:
        raise ValidationError('Payment received cannot exceed the final bill amount.')
    outstanding = (total_amount - payment_received).quantize(CENT)
    previous_shopping = Bill.objects.filter(shop=shop, customer=customer, status=Bill.Status.COMPLETED).aggregate(
        total=Coalesce(Sum('total_amount'), Decimal('0.00')),
    )['total']
    cumulative_shopping_after = (previous_shopping + total_amount).quantize(CENT)
    wallet, _ = Wallet.objects.get_or_create(customer=customer)
    wallet = Wallet.objects.select_for_update().get(pk=wallet.pk)
    get_coin_source_summary(wallet)
    wallet.refresh_from_db(fields=('balance',))
    balance_before = wallet.balance
    now = timezone.localtime()
    bill_number = f'SC{shop.pk}-{now:%Y%m%d%H%M%S}-{key.hex[:12].upper()}'
    bill = Bill.objects.create(
        bill_number=bill_number,
        idempotency_key=key,
        shop=shop,
        customer=customer,
        created_by=shopkeeper,
        coin_rule=None,
        subtotal=subtotal,
        discount=discount,
        total_amount=total_amount,
        paid_amount=Decimal('0.00'),
        payment_status=Bill.PaymentStatus.UNPAID,
        coins_earned=0,
        coin_value_per_coin=None,
        coin_value_amount=Decimal('0.00'),
        wallet_balance_before=balance_before,
        wallet_balance_after=balance_before,
        cumulative_shopping_after=cumulative_shopping_after,
    )
    BillItem.objects.bulk_create([BillItem(bill=bill, **line) for line in normalized_items])
    if applied_redemption:
        applied_redemption.applied_bill = bill
        applied_redemption.save(update_fields=('applied_bill',))
        CoinLedger.objects.filter(redemption=applied_redemption).update(bill=bill)

    redemption = None
    if redemption_allocation:
        redemption, _ = redeem_customer_coins(
            shopkeeper=shopkeeper, shop=shop, customer_id=customer.pk,
            idempotency_key=key, confirmed=True,
            requested_coins=redemption_coins,
            expected_coins=redemption_coins,
            expected_purchase_coins=redemption_allocation['purchase_coins'],
            expected_website_coins=redemption_allocation['website_coins'],
            expected_reward_value=redemption_allocation['reward_value'],
            reward_description=f'Bill {bill.bill_number}',
        )
        redemption.source_bill = Bill.objects.filter(
            shop=shop, customer=customer, status=Bill.Status.COMPLETED,
        ).exclude(pk=bill.pk).order_by('-issued_at', '-pk').first()
        redemption.applied_bill = bill
        redemption.save(update_fields=('source_bill', 'applied_bill'))
        CoinLedger.objects.filter(redemption=redemption).update(bill=bill)
        from notifications.services import create_direct_bill_redemption_notification
        create_direct_bill_redemption_notification(bill=bill, redemption=redemption)

    # Redemption is deducted before calculating the new purchase reward. The
    # purchase coin rule still sees only the amount actually paid.
    wallet.refresh_from_db(fields=('balance',))
    balance_before_earning = wallet.balance
    if is_connected_customer:
        rule, coins_earned = calculate_coins_for_purchase(shop, payment_received, balance_before_earning)
    else:
        # Cross-shop purchases are billable but do not grant this shop's
        # rewards or create Purchase Coin ledger entries.
        rule, coins_earned = None, 0
    value_per_coin = rule.coin_value_per_coin if rule else Decimal('0.00')
    coin_value_amount = (Decimal(coins_earned) * value_per_coin).quantize(CENT)
    balance_after = balance_before_earning + coins_earned
    bill.coins_earned = coins_earned
    bill.coin_rule = rule
    bill.coin_value_per_coin = value_per_coin
    bill.coin_value_amount = coin_value_amount
    bill.paid_amount = payment_received
    bill.payment_status = (
        Bill.PaymentStatus.PAID if outstanding == 0
        else Bill.PaymentStatus.UNPAID if payment_received == 0
        else Bill.PaymentStatus.PARTIAL
    )
    bill.wallet_balance_after = balance_after
    bill.save(update_fields=(
        'coins_earned', 'coin_rule', 'coin_value_per_coin', 'coin_value_amount',
        'paid_amount', 'payment_status', 'wallet_balance_after',
    ))

    payment = None
    if payment_received > 0:
        payment = BillPayment.objects.create(
            bill=bill, amount=payment_received, received_by=shopkeeper,
            coins_earned=coins_earned, coin_value_per_coin=value_per_coin if coins_earned else None,
        )
    if coins_earned:
        wallet.balance = balance_after
        wallet.save(update_fields=('balance', 'updated_at'))
        ledger = CoinLedger.objects.create(
            wallet=wallet,
            bill=bill,
            shop=shop,
            entry_type=CoinLedger.EntryType.EARN,
            coin_source=CoinLedger.Source.PURCHASE,
            coin_value_per_coin=value_per_coin,
            transaction_reference=f'BILLPAY-{payment.payment_reference.hex[:32]}',
            coin_delta=coins_earned,
            balance_before=balance_before_earning,
            balance_after=balance_after,
            description=f'Bill {bill.bill_number} · {shop.name}',
        )
        payment.coin_ledger = ledger
        payment.save(update_fields=('coin_ledger',))
    if outstanding > 0:
        Credit.objects.create(
            shop=shop, customer=customer, bill=bill, created_by=shopkeeper,
            original_amount=outstanding, description=f'Outstanding from bill {bill.bill_number}',
            reference=bill.bill_number,
        )
    from notifications.services import create_purchase_thank_you_notification
    create_purchase_thank_you_notification(bill=bill)
    if grant_whatsapp_consent and not customer.whatsapp_consent:
        customer.whatsapp_consent = True
        customer.whatsapp_consent_at = timezone.now()
        customer.whatsapp_consent_source = 'shopkeeper_billing_checkbox'
        customer.save(update_fields=(
            'whatsapp_consent', 'whatsapp_consent_at', 'whatsapp_consent_source', 'updated_at',
        ))
    # Outbox persistence is best-effort and isolated by a savepoint. The bill
    # notifier reserves the row here and sends it synchronously after commit.
    try:
        with transaction.atomic():
            from notifications.whatsapp import queue_bill_whatsapp_notification
            queue_bill_whatsapp_notification(bill=bill)
    except Exception:
        logger.error('WhatsApp bill outbox queue failed (bill_id=%s)', bill.pk)
    return bill, True


@transaction.atomic
def set_bill_status(*, bill_id, status):
    """Cancel/refund a bill without deleting its audit history or retaining its coins."""
    bill = Bill.objects.select_for_update().get(pk=bill_id)
    if status not in (Bill.Status.CANCELLED, Bill.Status.REFUNDED):
        raise ValidationError('Bills can only be moved to cancelled or refunded status here.')
    if bill.status == status:
        return bill, False
    if bill.status == Bill.Status.PENDING_REDEMPTION:
        if status != Bill.Status.CANCELLED:
            raise ValidationError('A pending redemption bill has no payment to refund; cancel it instead.')
        requests = CoinRedemptionRequest.objects.filter(
            requested_bill=bill,
            status__in=(CoinRedemptionRequest.Status.PENDING_CUSTOMER, CoinRedemptionRequest.Status.PENDING_SHOPKEEPER),
        )
        request_obj = requests.select_for_update().first()
        requests.update(status=CoinRedemptionRequest.Status.CANCELLED)
        bill.status = Bill.Status.CANCELLED
        bill.save(update_fields=('status',))
        if request_obj:
            from notifications.services import create_legacy_redemption_cancelled_notification
            create_legacy_redemption_cancelled_notification(redemption_request=request_obj)
        return bill, True
    if bill.status != Bill.Status.COMPLETED:
        raise ValidationError('A cancelled or refunded bill cannot be changed again.')

    if CoinRedemption.objects.filter(
        customer=bill.customer, shop=bill.shop,
        redeemed_at__gte=bill.issued_at, purchase_coins_redeemed__gt=0,
    ).exclude(applied_bill=bill).exists():
        raise ValidationError('Purchase Coins have already been redeemed after this bill. Resolve that redemption before refunding the bill.')

    wallet, _ = Wallet.objects.select_for_update().get_or_create(customer=bill.customer)
    purchase_entries = CoinLedger.objects.select_for_update().filter(
        wallet=wallet, bill=bill, entry_type=CoinLedger.EntryType.EARN,
        coin_source=CoinLedger.Source.PURCHASE, is_reversed=False,
    )
    reversed_bill_entries = BillPaymentReversal.objects.filter(
        payment__bill=bill, payment__coin_ledger__isnull=False,
    ).values('payment__coin_ledger_id')
    reversed_credit_entries = CreditPaymentReversal.objects.filter(
        payment__credit__bill=bill, payment__coin_ledger__isnull=False,
    ).values('payment__coin_ledger_id')
    purchase_entries = purchase_entries.exclude(pk__in=reversed_bill_entries).exclude(pk__in=reversed_credit_entries)
    coins_to_reverse = sum(purchase_entries.values_list('coin_delta', flat=True))
    source_totals = get_coin_source_summary(wallet)
    if coins_to_reverse > source_totals[CoinLedger.Source.PURCHASE]['coins']:
        raise ValidationError('There are not enough active Purchase Coins to reverse this bill safely.')

    # Restore coins used as this bill's own discount. Keep the redemption and
    # ledger rows for audit, but mark the debit entries reversed so source
    # balances reconcile without inventing new coin values.
    bill_redemptions = CoinRedemption.objects.select_for_update().filter(
        applied_bill=bill, status=CoinRedemption.Status.COMPLETED,
    )
    for redemption in bill_redemptions:
        CoinLedger.objects.select_for_update().filter(
            wallet=wallet, redemption=redemption,
            entry_type=CoinLedger.EntryType.REDEEM, is_reversed=False,
        ).update(is_reversed=True)
        redemption.status = CoinRedemption.Status.REVERSED
        redemption.save(update_fields=('status',))
    purchase_entries.update(is_reversed=True)
    get_coin_source_summary(wallet)
    wallet.refresh_from_db(fields=('balance',))
    if status == Bill.Status.CANCELLED:
        Credit.objects.select_for_update().filter(bill=bill, paid_amount=0).update(status=Credit.Status.CANCELLED)
    bill.status = status
    bill.save(update_fields=('status',))
    return bill, True
