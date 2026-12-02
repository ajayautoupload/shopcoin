from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Sum
from django.db.models.functions import Coalesce

from wallet.models import CoinLedger, CoinRedemptionRequest, Wallet
from wallet.services import (
    calculate_coins_for_purchase,
    get_coin_source_summary,
)
from .models import Bill, BillPayment, Credit


def _settle_pending_bill(*, bill, payment_received):
    """Finalize a historical pending bill without applying a coin redemption."""
    wallet, _ = Wallet.objects.get_or_create(customer=bill.customer)
    wallet = Wallet.objects.select_for_update().get(pk=wallet.pk)
    get_coin_source_summary(wallet)
    wallet.refresh_from_db(fields=('balance',))
    balance_before_earning = wallet.balance

    total_amount = bill.total_amount
    payment_received = Decimal(payment_received or 0).quantize(Decimal('0.01'))
    if payment_received < 0 or payment_received > total_amount:
        raise ValidationError('Payment received must be between zero and the final payable amount.')

    rule, coins_earned = calculate_coins_for_purchase(bill.shop, payment_received, balance_before_earning)
    balance_after = balance_before_earning + coins_earned
    outstanding = total_amount - payment_received
    previous_shopping = Bill.objects.filter(
        shop=bill.shop, customer=bill.customer, status=Bill.Status.COMPLETED,
    ).exclude(pk=bill.pk).aggregate(
        total=Coalesce(Sum('total_amount'), Decimal('0.00')),
    )['total']
    bill.paid_amount = payment_received
    bill.payment_status = (
        Bill.PaymentStatus.PAID if outstanding == 0
        else Bill.PaymentStatus.UNPAID if payment_received == 0
        else Bill.PaymentStatus.PARTIAL
    )
    bill.coin_rule = rule
    bill.coins_earned = coins_earned
    bill.coin_value_per_coin = rule.coin_value_per_coin if rule else Decimal('0.00')
    bill.coin_value_amount = (Decimal(coins_earned) * bill.coin_value_per_coin).quantize(Decimal('0.01'))
    bill.wallet_balance_after = balance_after
    bill.cumulative_shopping_after = previous_shopping + total_amount
    bill.status = Bill.Status.COMPLETED
    bill.save(update_fields=(
        'paid_amount', 'payment_status', 'coin_rule',
        'coins_earned', 'coin_value_per_coin', 'coin_value_amount',
        'wallet_balance_after', 'cumulative_shopping_after', 'status',
    ))

    payment = None
    if payment_received > 0:
        payment = BillPayment.objects.create(
            bill=bill, amount=payment_received, received_by=bill.created_by,
            coins_earned=coins_earned,
            coin_value_per_coin=bill.coin_value_per_coin if coins_earned else None,
        )
    if coins_earned:
        wallet.balance = balance_after
        wallet.save(update_fields=('balance', 'updated_at'))
        ledger = CoinLedger.objects.create(
            wallet=wallet, bill=bill, shop=bill.shop,
            entry_type=CoinLedger.EntryType.EARN,
            coin_source=CoinLedger.Source.PURCHASE,
            coin_value_per_coin=bill.coin_value_per_coin,
            transaction_reference=f'BILLPAY-{payment.payment_reference.hex[:32]}',
            coin_delta=coins_earned,
            balance_before=balance_before_earning,
            balance_after=balance_after,
            description=f'Bill {bill.bill_number} · {bill.shop.name}',
        )
        payment.coin_ledger = ledger
        payment.save(update_fields=('coin_ledger',))
    if outstanding > 0:
        Credit.objects.create(
            shop=bill.shop, customer=bill.customer, bill=bill,
            created_by=bill.created_by, original_amount=outstanding,
            description=f'Outstanding from bill {bill.bill_number}',
            reference=bill.bill_number,
        )
    from notifications.services import create_purchase_thank_you_notification
    create_purchase_thank_you_notification(bill=bill)
    return bill


@transaction.atomic
def finalize_legacy_bill_without_redemption(*, request_obj, shopkeeper, shop):
    """Safely settle an old approval-workflow bill without deducting any coins."""
    # Lock only the request row here. ``requested_bill`` is nullable, and
    # PostgreSQL cannot apply FOR UPDATE to the nullable side of a LEFT JOIN.
    # The linked bill is locked separately below before it is read or settled.
    request_obj = CoinRedemptionRequest.objects.select_for_update().get(pk=request_obj.pk)
    if request_obj.requested_bill_id is None:
        raise ValidationError('This is not a bill-linked redemption request.')
    bill = Bill.objects.select_for_update().get(pk=request_obj.requested_bill_id)
    if request_obj.shop_id != shop.pk or bill.shop_id != shop.pk:
        raise ValidationError('This redemption does not belong to the selected shop.')
    if bill.created_by_id != shopkeeper.pk:
        raise ValidationError('Only the shopkeeper who generated this bill may finalize its redemption.')
    if bill.status == Bill.Status.COMPLETED:
        return bill, None
    if request_obj.status not in (
        CoinRedemptionRequest.Status.PENDING_CUSTOMER,
        CoinRedemptionRequest.Status.PENDING_SHOPKEEPER,
        CoinRedemptionRequest.Status.EXPIRED,
        CoinRedemptionRequest.Status.REJECTED,
    ):
        raise ValidationError('This legacy bill has already been resolved.')
    if bill.status != Bill.Status.PENDING_REDEMPTION:
        raise ValidationError('The linked bill is no longer awaiting legacy resolution.')

    bill = _settle_pending_bill(
        bill=bill, payment_received=request_obj.pending_payment_received,
    )
    request_obj.status = CoinRedemptionRequest.Status.CANCELLED
    request_obj.save(update_fields=('status',))
    return bill, None
