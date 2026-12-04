from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction

from shops.access import shop_is_owned_by
from .models import Bill, BillEditHistory, BillItem




def _snapshot(bill, *, reversed_redemption_ids=()):
    credit = bill.credits.order_by('-pk').first()
    from wallet.models import CoinRedemption
    redemptions = CoinRedemption.objects.filter(applied_bill=bill).order_by('pk')
    active_redemptions = redemptions.filter(
        status=CoinRedemption.Status.COMPLETED,
        bill_edit_adjustment__isnull=True,
    ).exclude(pk__in=reversed_redemption_ids)
    active_redemption_discount = sum(
        (redemption.reward_value for redemption in active_redemptions), Decimal('0.00'),
    )
    return {
        'bill_number': bill.bill_number,
        'subtotal': str(bill.subtotal),
        'discount': str(bill.discount),
        'total_amount': str(bill.total_amount),
        'paid_amount': str(bill.paid_amount),
        'payment_status': bill.payment_status,
        'coins_earned': bill.coins_earned,
        'coin_value_per_coin': str(bill.coin_value_per_coin) if bill.coin_value_per_coin is not None else None,
        'coin_value_amount': str(bill.coin_value_amount),
        'remaining_amount': str(bill.remaining_amount),
        'coin_redemption_discount': str(active_redemption_discount),
        'merchant_discount': str(max(Decimal('0.00'), bill.discount - active_redemption_discount)),
        'credit': ({
            'original_amount': str(credit.original_amount),
            'paid_amount': str(credit.paid_amount),
            'remaining_amount': str(Decimal('0.00') if credit.status == 'CANCELLED' else credit.remaining_amount),
            'status': credit.status,
        } if credit else None),
        'items': [
            {
                'product_id': item.product_id,
                'product_name': item.product_name,
                'quantity': item.quantity,
                'unit_price': str(item.unit_price),
                'line_total': str(item.line_total),
            }
            for item in bill.items.order_by('pk')
        ],
        'applied_redemptions': [
            {
                'redemption_id': redemption.pk,
                'coins_redeemed': redemption.coins_redeemed,
                'purchase_coins_redeemed': redemption.purchase_coins_redeemed,
                'website_coins_redeemed': redemption.website_coins_redeemed,
                'reward_value': str(redemption.reward_value),
                'status': redemption.status,
                'reversed_by_bill_edit': redemption.pk in reversed_redemption_ids or hasattr(redemption, 'bill_edit_adjustment'),
            }
            for redemption in redemptions
        ],
    }


def _reverse_applied_redemptions(*, bill, actor, reason):
    """Restore exact source counts as positive ledger entries, once per redemption."""
    from wallet.models import CoinLedger, CoinRedemption, Wallet

    redemptions = list(
        CoinRedemption.objects.select_for_update().filter(
            applied_bill=bill,
            status=CoinRedemption.Status.COMPLETED,
            bill_edit_adjustment__isnull=True,
        ).order_by('pk')
    )
    if not redemptions:
        return []

    wallet, _ = Wallet.objects.get_or_create(customer=bill.customer)
    wallet = Wallet.objects.select_for_update().get(pk=wallet.pk)
    # Use the authoritative active summary, including expiry treatment and
    # wallet reconciliation, before writing any reversal entries.
    from wallet.services import get_coin_source_summary
    summary = get_coin_source_summary(wallet)
    adjustment_details = []

    for redemption in redemptions:
        debits = list(
            CoinLedger.objects.select_for_update().filter(
                wallet=wallet, redemption=redemption,
                entry_type=CoinLedger.EntryType.REDEEM,
                is_reversed=False,
            ).order_by('pk')
        )
        counts = {source: 0 for source, _ in CoinLedger.Source.choices}
        values = {source: Decimal('0.00') for source, _ in CoinLedger.Source.choices}
        for debit in debits:
            if debit.coin_delta >= 0:
                raise ValidationError('The linked redemption ledger is inconsistent; this bill cannot be edited safely.')
            counts[debit.coin_source] += -debit.coin_delta
            values[debit.coin_source] += Decimal(-debit.coin_delta) * debit.coin_value_per_coin

        expected = {
            CoinLedger.Source.PURCHASE: redemption.purchase_coins_redeemed,
            CoinLedger.Source.WEBSITE_ENGAGEMENT: redemption.website_coins_redeemed,
        }
        if (not debits or sum(counts.values()) != redemption.coins_redeemed
                or any(counts[source] != expected.get(source, 0) for source in counts)
                or (values[CoinLedger.Source.PURCHASE] + values[CoinLedger.Source.WEBSITE_ENGAGEMENT]).quantize(Decimal('0.01')) != redemption.reward_value.quantize(Decimal('0.01'))
                or values[CoinLedger.Source.PURCHASE].quantize(Decimal('0.01')) != redemption.purchase_reward_value.quantize(Decimal('0.01'))
                or values[CoinLedger.Source.WEBSITE_ENGAGEMENT].quantize(Decimal('0.01')) != redemption.website_reward_value.quantize(Decimal('0.01'))):
            raise ValidationError('The linked redemption ledger does not match its saved coin/value snapshot; this bill cannot be edited safely.')

        adjustment_details.append((redemption, counts))
        for source in (CoinLedger.Source.PURCHASE, CoinLedger.Source.WEBSITE_ENGAGEMENT):
            count = counts[source]
            if not count:
                continue
            unit_value = (values[source] / count).quantize(Decimal('0.01'))
            before_total = sum(bucket['coins'] for bucket in summary.values())
            summary[source]['coins'] += count
            summary[source]['value'] += values[source]
            after_total = sum(bucket['coins'] for bucket in summary.values())
            CoinLedger.objects.create(
                wallet=wallet, bill=bill, redemption=redemption, shop=redemption.shop,
                coin_source=source, coin_value_per_coin=unit_value,
                transaction_reference=f'BILL-EDIT-R-{bill.pk}-{redemption.pk}-{source[:3]}',
                entry_type=CoinLedger.EntryType.ADJUSTMENT, coin_delta=count,
                balance_before=before_total, balance_after=after_total,
                description=f'Restored {count} coins after editing bill {bill.bill_number}',
            )
        current_total = sum(bucket['coins'] for bucket in summary.values())
        wallet.balance = current_total
        wallet.save(update_fields=('balance', 'updated_at'))
    return adjustment_details


@transaction.atomic
def edit_bill(*, bill_id, actor, shop, reason, discount, items, paid_amount=None, discount_mode='fixed'):
    """Edit bill contents and reconcile receipts/coin awards with auditable reversals."""
    bill = Bill.objects.select_for_update().select_related('shop').get(pk=bill_id)
    if not shop_is_owned_by(actor, bill.shop) or bill.shop_id != shop.pk:
        raise ValidationError('You are not authorized to edit this shop bill.')
    if bill.created_by_id != actor.pk:
        raise ValidationError('Only the shopkeeper who created this bill may edit it.')
    if bill.status != Bill.Status.COMPLETED:
        raise ValidationError('Only completed bills can be edited.')
    # A bill can be either a redemption source or a redemption application.
    # The existing redemption service has no edit/re-rate operation for a
    # completed redemption, so changing its bill would corrupt the immutable
    # coin/value snapshot or downstream eligibility. Block before any reversal.
    from wallet.models import CoinRedemption
    source_redemptions = CoinRedemption.objects.select_for_update().filter(
        status=CoinRedemption.Status.COMPLETED,
        source_bill=bill,
    ).exclude(applied_bill=bill)
    if source_redemptions.exists():
        raise ValidationError('This bill is the source of a completed redemption applied to another bill. Edit is blocked to preserve that other bill’s coin discount and source history.')
    reason = (reason or '').strip()
    if not reason:
        raise ValidationError('An edit reason is required.')

    normalized_items = []
    subtotal = Decimal('0.00')
    for item in items:
        product = item.get('product')
        if product and not product.__class__.objects.filter(pk=product.pk, shop=bill.shop, is_active=True).exists():
            raise ValidationError('A selected product is no longer available in this shop.')
        name = (item.get('product_name') or '').strip()
        if not name and product:
            name = product.name
        if not name:
            raise ValidationError('Enter a product name for each bill item.')
        quantity = int(item['quantity'])
        unit_price = Decimal(item['unit_price']).quantize(Decimal('0.01'))
        if quantity < 1 or unit_price < 0:
            raise ValidationError('Quantity must be at least 1 and price cannot be negative.')
        line_total = (unit_price * quantity).quantize(Decimal('0.01'))
        subtotal += line_total
        normalized_items.append({'product': product, 'product_name': name[:180], 'quantity': quantity,
                                 'unit_price': unit_price, 'line_total': line_total})
    subtotal = subtotal.quantize(Decimal('0.01'))
    applied_redemptions = list(
        CoinRedemption.objects.select_for_update().filter(
            applied_bill=bill, status=CoinRedemption.Status.COMPLETED,
            bill_edit_adjustment__isnull=True,
        )
    )
    redemption_discount = Decimal('0.00') if applied_redemptions else bill.coin_redemption_discount
    discount = Decimal(discount or 0).quantize(Decimal('0.01'))
    if discount_mode == 'percent':
        if discount > 100:
            raise ValidationError('Percentage discount cannot exceed 100%.')
        merchant_discount = (subtotal * discount / Decimal('100')).quantize(Decimal('0.01'))
    elif discount_mode == 'fixed':
        merchant_discount = discount
    else:
        raise ValidationError('Choose a valid discount type.')
    if merchant_discount < 0 or merchant_discount + redemption_discount > subtotal:
        raise ValidationError('Discount cannot be greater than the subtotal.')
    final_discount = merchant_discount + redemption_discount
    total = subtotal - final_discount
    target_paid = bill.paid_amount if paid_amount is None else Decimal(paid_amount).quantize(Decimal('0.01'))
    if target_paid < 0 or target_paid > total:
        raise ValidationError('Paid amount must be between ₹0 and the updated bill total.')

    before = _snapshot(bill)
    redemption_adjustments = _reverse_applied_redemptions(bill=bill, actor=actor, reason=reason) if applied_redemptions else []
    from .payment_adjustment import adjust_bill_paid_amount
    # Reverse every prior receipt and its Purchase Coin award while the old
    # total is still valid. This also preserves receipt/reversal audit rows.
    adjust_bill_paid_amount(bill_id=bill.pk, actor=actor, shop=shop, paid_amount=Decimal('0.00'), rebuild=True)
    bill.refresh_from_db()
    from wallet.models import Wallet
    wallet_balance = Wallet.objects.filter(customer=bill.customer).values_list('balance', flat=True).first() or 0
    bill.coins_earned = 0
    bill.coin_rule = None
    bill.coin_value_per_coin = None
    bill.coin_value_amount = Decimal('0.00')
    bill.wallet_balance_after = wallet_balance
    bill.subtotal = subtotal
    bill.discount = final_discount
    bill.total_amount = total
    bill.payment_status = Bill.PaymentStatus.UNPAID
    bill.save(update_fields=('subtotal', 'discount', 'total_amount', 'paid_amount', 'payment_status', 'coins_earned', 'coin_rule', 'coin_value_per_coin', 'coin_value_amount', 'wallet_balance_after'))
    bill.items.all().delete()
    BillItem.objects.bulk_create([BillItem(bill=bill, **item) for item in normalized_items])
    # Rebuild payments/coin awards from the revised total and actual paid input.
    adjust_bill_paid_amount(bill_id=bill.pk, actor=actor, shop=shop, paid_amount=target_paid, rebuild=True)
    bill.refresh_from_db()
    after = _snapshot(bill, reversed_redemption_ids={redemption.pk for redemption, _counts in redemption_adjustments})
    history = BillEditHistory.objects.create(
        bill=bill, bill_number=bill.bill_number, edited_by=actor,
        reason=reason, before_snapshot=before, after_snapshot=after,
    )
    from wallet.models import CoinRedemptionAdjustment
    for redemption, _counts in redemption_adjustments:
        CoinRedemptionAdjustment.objects.create(
            redemption=redemption, bill=bill, edited_by=actor, edit_history=history,
            reason=reason, coins_restored=redemption.coins_redeemed,
            reward_value_restored=redemption.reward_value,
        )
    from notifications.services import create_bill_edit_notification
    create_bill_edit_notification(bill=bill, history=history)
    return bill
