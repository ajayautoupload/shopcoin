"""Auditable bill cancellation and payment/coin reversal coordination."""
from django.core.exceptions import ValidationError
from django.db import transaction

from shops.access import shop_is_owned_by
from .credit_services import reverse_bill_payment, reverse_credit_payment
from .models import Bill, BillPayment, BillPaymentReversal, Credit, CreditPayment, CreditPaymentReversal
from .services import set_bill_status


@transaction.atomic
def cancel_bill_with_reversals(*, bill_id, actor, shop):
    """Cancel a completed bill after auditable payment reversals and coin checks."""
    bill = Bill.objects.select_for_update().select_related('customer').filter(pk=bill_id, shop=shop).first()
    if bill is None or not shop_is_owned_by(actor, bill.shop):
        raise ValidationError('You are not authorized to cancel this bill.')
    if bill.status != Bill.Status.COMPLETED:
        raise ValidationError('Only completed bills can be cancelled.')

    active_bill_payments = BillPayment.objects.filter(bill=bill).exclude(
        pk__in=BillPaymentReversal.objects.values('payment_id')
    ).order_by('-created_at')
    for payment_id in active_bill_payments.values_list('pk', flat=True):
        reverse_bill_payment(actor=actor, shop=shop, payment_id=payment_id)

    credits = Credit.objects.select_for_update().filter(bill=bill)
    for credit in credits:
        active_credit_payments = CreditPayment.objects.filter(credit=credit).exclude(
            pk__in=CreditPaymentReversal.objects.values('payment_id')
        ).order_by('-created_at')
        for payment_id in active_credit_payments.values_list('pk', flat=True):
            reverse_credit_payment(actor=actor, shop=shop, payment_id=payment_id)

    for credit in Credit.objects.select_for_update().filter(bill=bill):
        credit.refresh_from_db()
        if credit.paid_amount != 0:
            raise ValidationError('Bill payments could not be reversed safely; the Udhar balance is still paid.')
        credit.status = Credit.Status.CANCELLED
        credit.save(update_fields=('status', 'updated_at'))

    return set_bill_status(bill_id=bill.pk, status=Bill.Status.CANCELLED)
