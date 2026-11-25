"""Auditable bill paid-amount corrections using existing reversal/payment services."""
from decimal import Decimal, InvalidOperation
from uuid import uuid4

from django.core.exceptions import ValidationError
from django.db import transaction

from shops.access import shop_is_owned_by
from .credit_services import receive_credit_payment, reverse_bill_payment, reverse_credit_payment
from .models import Bill, Credit, CreditPayment, CreditPaymentReversal, BillPayment, BillPaymentReversal


@transaction.atomic
def adjust_bill_paid_amount(*, bill_id, actor, shop, paid_amount, rebuild=False):
    """Rebuild the net received amount without overwriting payment history."""
    try:
        target = Decimal(paid_amount).quantize(Decimal('0.01'))
    except (InvalidOperation, TypeError, ValueError):
        raise ValidationError('Enter a valid paid amount.')
    bill = Bill.objects.select_for_update().select_related('customer').filter(pk=bill_id, shop=shop).first()
    if bill is None or not shop_is_owned_by(actor, bill.shop):
        raise ValidationError('You are not authorized to adjust this bill.')
    if bill.status != Bill.Status.COMPLETED:
        raise ValidationError('Only completed bills can have their paid amount adjusted.')
    if target < 0 or target > bill.total_amount:
        raise ValidationError('Paid amount must be between ₹0 and the bill total.')
    if target == bill.paid_amount and not rebuild:
        return bill, False

    # Reverse every still-active receipt first. Each reversal retains its own
    # audit row and reverses the corresponding purchase coin award safely.
    for payment in list(BillPayment.objects.filter(bill=bill).exclude(pk__in=BillPaymentReversal.objects.values('payment_id')).order_by('-created_at')):
        reverse_bill_payment(actor=actor, shop=shop, payment_id=payment.pk)
    for credit in Credit.objects.select_for_update().filter(bill=bill):
        for payment in list(CreditPayment.objects.filter(credit=credit).exclude(pk__in=CreditPaymentReversal.objects.values('payment_id')).order_by('-created_at')):
            reverse_credit_payment(actor=actor, shop=shop, payment_id=payment.pk)

    credit = Credit.objects.select_for_update().filter(bill=bill).first()
    if credit is None and bill.total_amount > 0:
        credit = Credit.objects.create(
            shop=shop, customer=bill.customer, bill=bill, created_by=actor,
            original_amount=bill.total_amount, description=f'Paid amount correction for bill {bill.bill_number}',
            reference=bill.bill_number,
        )
    elif credit and bill.total_amount == 0:
        # Credit requires a positive original amount. Preserve the old credit
        # audit row and close it when an edited bill becomes free.
        credit.paid_amount = 0
        credit.status = Credit.Status.CANCELLED
        credit.save(update_fields=('paid_amount', 'status', 'updated_at'))
    elif credit:
        credit.original_amount = bill.total_amount
        credit.paid_amount = 0
        credit.status = Credit.Status.UNPAID
        credit.save(update_fields=('original_amount', 'paid_amount', 'status', 'updated_at'))
    if credit:
        # Reversals have reconciled the outstanding balance to the bill total.
        credit.refresh_from_db()
        if target:
            receive_credit_payment(
                shopkeeper=actor, shop=shop, credit_id=credit.pk,
                amount=target, payment_reference=uuid4(),
            )
        elif credit.paid_amount:
            raise ValidationError('The bill payment could not be reconciled safely.')
    elif target != bill.total_amount:
        raise ValidationError('The bill balance could not be reconciled safely.')
    bill.refresh_from_db()
    if bill.paid_amount != target:
        raise ValidationError('The corrected payment amount does not reconcile with the bill.')
    return bill, True
