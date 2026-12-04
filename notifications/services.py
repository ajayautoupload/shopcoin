from decimal import Decimal
from datetime import timedelta

from django.urls import reverse
from django.utils import timezone
from django.db.models import F

from .models import InAppNotification


def create_direct_bill_redemption_notification(*, bill, redemption):
    """Tell the bill's customer about a completed shopkeeper-authorized redemption."""
    customer = bill.customer
    if not customer.notifications_enabled:
        return None
    profile = getattr(customer.user, 'profile', None)
    language = profile.preferred_language if profile and profile.preferred_language == 'hi' else 'en'
    if language == 'hi':
        title = 'बिल पर ShopCoin रिडेम्पशन लागू हुआ'
        message = '\n'.join((
            f'दुकान: {bill.shop.name}', f'बिल नंबर: {bill.bill_number}',
            f'रिडीम किए गए कॉइन: {redemption.coins_redeemed}',
            f'कॉइन का सुरक्षित मूल्य: ₹{redemption.reward_value:.2f}',
            f'कॉइन छूट: ₹{redemption.reward_value:.2f}',
            f'अंतिम देय राशि: ₹{bill.total_amount:.2f}',
            f'रिडेम्पशन संदर्भ: {redemption.idempotency_key}',
            'रिडेम्पशन पूरा हुआ; आपकी वॉलेट और लेजर जानकारी अपडेट कर दी गई है।',
        ))
    else:
        title = 'ShopCoin redemption applied to your bill'
        message = '\n'.join((
            f'Shop: {bill.shop.name}', f'Bill number: {bill.bill_number}',
            f'Coins redeemed: {redemption.coins_redeemed}',
            f'Saved coin value: ₹{redemption.reward_value:.2f}',
            f'Coin discount: ₹{redemption.reward_value:.2f}',
            f'Final payable: ₹{bill.total_amount:.2f}',
            f'Redemption reference: {redemption.idempotency_key}',
            'Redemption is complete; your wallet and ledger have been updated.',
        ))
    return InAppNotification.objects.get_or_create(
        event_key=f'bill-redemption-direct:{redemption.pk}',
        defaults={
            'user_id': customer.user_id,
            'title': title,
            'message': message,
            'url': reverse('customers:bill_detail', args=(bill.pk,)),
        },
    )[0]


def create_purchase_thank_you_notification(*, bill):
    """Create a single localized thank-you notice after a completed bill."""
    from django.db.models import Q
    from offers.models import ShopOffer
    from wallet.models import CoinRule
    from wallet.services import get_customer_coin_summary

    if bill.status != 'COMPLETED':
        return None
    customer = bill.customer
    if not customer.notifications_enabled:
        return None

    profile = getattr(customer.user, 'profile', None)
    language = profile.preferred_language if profile and profile.preferred_language == 'hi' else 'en'
    now = timezone.now()
    shopping_at = timezone.localtime(bill.issued_at).strftime('%d-%m-%Y %H:%M')
    customer_name = customer.user.get_full_name().strip()
    summary = get_customer_coin_summary(customer, bill.shop)
    shop_discount = bill.merchant_discount
    coin_discount = bill.coin_redemption_discount
    rules = CoinRule.objects.filter(
        shop=bill.shop, is_active=True,
        purchase_amount__in=(Decimal('1000.00'), Decimal('5000.00'), Decimal('10000.00')),
    ).order_by('purchase_amount')
    offers = ShopOffer.objects.filter(shop=bill.shop, is_active=True).filter(
        Q(starts_at__isnull=True) | Q(starts_at__lte=now),
        Q(ends_at__isnull=True) | Q(ends_at__gt=now),
    ).order_by('starts_at', 'pk')
    items = list(bill.items.all())

    if language == 'hi':
        title = f'{bill.shop.name} की ओर से धन्यवाद!'
        lines = [
            f'नमस्ते {customer_name},' if customer_name else 'नमस्ते,',
            f'{bill.shop.name} से खरीदारी करने के लिए धन्यवाद।',
            f'बिल नंबर: {bill.bill_number}', f'खरीदारी की तारीख और समय: {shopping_at}',
            'आज खरीदे गए उत्पाद:',
        ]
        lines.extend(f'• {item.product_name} × {item.quantity} — ₹{item.line_total:.2f}' for item in items)
        lines.extend((
            f'मूल बिल राशि: ₹{bill.subtotal:.2f}', f'दुकान की छूट: ₹{shop_discount:.2f}',
            f'कॉइन रिडेम्पशन छूट: ₹{coin_discount:.2f}', f'अंतिम देय राशि: ₹{bill.total_amount:.2f}',
            f'वास्तव में प्राप्त भुगतान: ₹{bill.paid_amount:.2f}', f'बाकी उधार: ₹{bill.remaining_amount:.2f}',
            f'इस खरीद पर मिले Purchase Coins: {bill.coins_earned} · सुरक्षित मूल्य ₹{bill.coin_value_amount:.2f}',
            f'आपका वर्तमान confirmed balance: {summary["active_coins"]} कॉइन · वास्तविक इनाम मूल्य ₹{summary["current_reward_value"]:.2f}',
            '', 'अगली खरीदारी पर उपलब्ध लाभ:',
        ))
        if rules:
            lines.append('Purchase Coins केवल वास्तविक भुगतान पर, दुकान के मौजूदा नियमों के अनुसार मिलते हैं:')
            lines.extend(f'• ₹{rule.purchase_amount:.0f}+ योग्य भुगतान · प्रति कॉइन सुरक्षित मूल्य ₹{rule.coin_value_per_coin:.2f}' for rule in rules)
        else:
            lines.append('आगे के Purchase Coins वास्तविक भुगतान और दुकान के उस समय लागू नियमों पर निर्भर होंगे।')
        if offers:
            lines.append('अभी सक्रिय दुकान ऑफ़र:')
            lines.extend(f'• {offer.title}{f" ({offer.badge})" if offer.badge else ""}{f" — {offer.description}" if offer.description else ""}' for offer in offers)
        else:
            lines.append('इस समय दुकान का कोई सक्रिय ऑफ़र सूचीबद्ध नहीं है। अगली बार नए ऑफ़र देख सकते हैं।')
    else:
        title = f'Thank you for shopping at {bill.shop.name}!'
        lines = [
            f'Hi {customer_name},' if customer_name else 'Hello,',
            f'Thank you for shopping at {bill.shop.name}.',
            f'Bill number: {bill.bill_number}', f'Shopping date and time: {shopping_at}',
            'Products purchased today:',
        ]
        lines.extend(f'• {item.product_name} × {item.quantity} — ₹{item.line_total:.2f}' for item in items)
        lines.extend((
            f'Original bill amount: ₹{bill.subtotal:.2f}', f'Shop discount: ₹{shop_discount:.2f}',
            f'Coin redemption discount: ₹{coin_discount:.2f}', f'Final payable: ₹{bill.total_amount:.2f}',
            f'Payment actually received: ₹{bill.paid_amount:.2f}', f'Remaining Udhar: ₹{bill.remaining_amount:.2f}',
            f'Purchase Coins actually earned: {bill.coins_earned} · saved value ₹{bill.coin_value_amount:.2f}',
            f'Your current confirmed balance: {summary["active_coins"]} coins · actual reward value ₹{summary["current_reward_value"]:.2f}',
            '', 'Benefits available on a future visit:',
        ))
        if rules:
            lines.append('Purchase Coins are based on the amount actually paid and the shop’s current rules:')
            lines.extend(f'• ₹{rule.purchase_amount:.0f}+ qualifying payment · saved value ₹{rule.coin_value_per_coin:.2f} per coin' for rule in rules)
        else:
            lines.append('Future Purchase Coins depend on the amount actually paid and the shop’s rules at that time.')
        if offers:
            lines.append('Currently active shop offers:')
            lines.extend(f'• {offer.title}{f" ({offer.badge})" if offer.badge else ""}{f" — {offer.description}" if offer.description else ""}' for offer in offers)
        else:
            lines.append('There are no active offers listed by this shop right now. Check again on a future visit.')

    return InAppNotification.objects.get_or_create(
        event_key=f'bill-purchase-thank-you:{bill.pk}',
        defaults={
            'user_id': customer.user_id,
            'title': title,
            'message': '\n'.join(lines),
            'url': reverse('customers:bill_detail', args=(bill.pk,)),
        },
    )[0]


def create_legacy_redemption_cancelled_notification(*, redemption_request):
    """Notify about cancellation of a historical approval-era bill request."""
    customer = redemption_request.customer
    bill = redemption_request.requested_bill
    if not customer.notifications_enabled or bill is None:
        return None

    profile = getattr(customer.user, 'profile', None)
    hindi = profile and profile.preferred_language == 'hi'
    if hindi:
        title = 'पुराने बिल का कॉइन अनुरोध रद्द हुआ'
        message = '\n'.join((
            f'दुकान: {redemption_request.shop.name}',
            f'बिल नंबर: {bill.bill_number}',
            'पुराने अनुरोध को बिना कॉइन काटे रद्द किया गया।',
        ))
    else:
        title = 'Legacy bill coin request cancelled'
        message = '\n'.join((
            f'Shop: {redemption_request.shop.name}',
            f'Bill number: {bill.bill_number}',
            'The historical request was cancelled without deducting coins.',
        ))

    return InAppNotification.objects.get_or_create(
        event_key=f'bill-redemption-legacy-cancelled:{redemption_request.pk}',
        defaults={
            'user_id': customer.user_id,
            'redemption_request': redemption_request,
            'title': title,
            'message': message,
            'url': reverse('customers:bill_detail', args=(bill.pk,)),
        },
    )[0]

def _format_bill_snapshot(snapshot, language):
    merchant_discount = snapshot.get('merchant_discount', snapshot.get('discount', '0.00'))
    redemption_discount = snapshot.get('coin_redemption_discount', '0.00')
    remaining = snapshot.get('remaining_amount', '0.00')
    payment_status = snapshot.get('payment_status', '')
    coins_earned = snapshot.get('coins_earned', 0)
    coin_value_amount = snapshot.get('coin_value_amount', '0.00')
    if language == 'hi':
        lines = [
            f"उप-योग: ₹{snapshot['subtotal']}",
            f"दुकान की छूट: ₹{merchant_discount}",
            f"कॉइन छूट: ₹{redemption_discount}",
            f"अंतिम कुल: ₹{snapshot['total_amount']}",
            f"भुगतान: ₹{snapshot['paid_amount']}",
            f"बाकी: ₹{remaining} · स्थिति: {payment_status}",
            f"Purchase Coins: {coins_earned} · सुरक्षित मूल्य ₹{coin_value_amount}",
            'सामान:',
        ]
        lines.extend(
            f"• {item['product_name']} × {item['quantity']} — ₹{item['line_total']}"
            for item in snapshot['items']
        )
        for redemption in snapshot.get('applied_redemptions', ()):
            if redemption.get('reversed_by_bill_edit'):
                lines.append(
                    f"बिल संपादन पर {redemption['coins_redeemed']} कॉइन (₹{redemption['reward_value']}) ग्राहक के वॉलेट में वापस किए गए।"
                )
    else:
        lines = [
            f"Subtotal: ₹{snapshot['subtotal']}",
            f"Shop discount: ₹{merchant_discount}",
            f"Coin redemption discount: ₹{redemption_discount}",
            f"Final total: ₹{snapshot['total_amount']}",
            f"Paid: ₹{snapshot['paid_amount']}",
            f"Remaining: ₹{remaining} · status: {payment_status}",
            f"Purchase Coins: {coins_earned} · saved value ₹{coin_value_amount}",
            'Items:',
        ]
        lines.extend(
            f"• {item['product_name']} × {item['quantity']} — ₹{item['line_total']}"
            for item in snapshot['items']
        )
        for redemption in snapshot.get('applied_redemptions', ()):
            if redemption.get('reversed_by_bill_edit'):
                lines.append(
                    f"{redemption['coins_redeemed']} redeemed coins (₹{redemption['reward_value']}) were returned to the customer’s wallet after this bill edit."
                )
    return '\n'.join(lines)


def create_bill_edit_notification(*, bill, history):
    """Create one localized in-app notice for the edited bill's customer.

    Call from the bill edit transaction so the audit row and notification commit
    or roll back together. The existing customer notification preference is
    honored; skipped events are not recorded as sent.
    """
    customer = bill.customer
    if not customer.notifications_enabled:
        return None

    profile = getattr(customer.user, 'profile', None)
    language = profile.preferred_language if profile and profile.preferred_language == 'hi' else 'en'
    edited_at = timezone.localtime(history.edited_at).strftime('%d-%m-%Y %H:%M')
    before = history.before_snapshot
    after = history.after_snapshot
    if language == 'hi':
        title = 'आपका बिल अपडेट किया गया'
        message = '\n'.join((
            f'दुकान: {bill.shop.name}',
            f'बिल नंबर: {bill.bill_number}',
            f'संपादन की तारीख और समय: {edited_at}',
            f'कारण: {history.reason}',
            '', 'पहले की जानकारी:', _format_bill_snapshot(before, language),
            '', 'नई जानकारी:', _format_bill_snapshot(after, language),
        ))
    else:
        title = 'Your bill was updated'
        message = '\n'.join((
            f'Shop: {bill.shop.name}',
            f'Bill number: {bill.bill_number}',
            f'Edited on: {edited_at}',
            f'Reason: {history.reason}',
            '', 'Previous details:', _format_bill_snapshot(before, language),
            '', 'Updated details:', _format_bill_snapshot(after, language),
        ))

    return InAppNotification.objects.get_or_create(
        event_key=f'bill-edit-history:{history.pk}',
        defaults={
            'user_id': customer.user_id,
            'title': title,
            'message': message,
            'url': reverse('customers:bill_detail', args=(bill.pk,)),
        },
    )[0]


def send_due_shopcoin_reminders(*, now=None):
    """Create idempotent one-month shopping and weekly outstanding-Udhar notices.

    Invoke from a daily scheduler. Notifications are scoped to each recipient
    and honor the customer's notification preference.
    """
    from transactions.models import Bill, Credit

    now = now or timezone.now()
    month_cutoff = now - timedelta(days=30)
    created = 0
    bills = Bill.objects.filter(
        status=Bill.Status.COMPLETED, issued_at__lte=month_cutoff,
        customer__notifications_enabled=True,
    ).select_related('customer__user', 'shop')
    for bill in bills.iterator():
        profile = getattr(bill.customer.user, 'profile', None)
        hindi = bool(profile and profile.preferred_language == 'hi')
        if hindi:
            title = f'{bill.shop.name} से फिर खरीदारी करें'
            message = (f'{bill.shop.name} से आपकी खरीदारी को एक महीना हो गया है। '
                       f'आपका बिल {bill.bill_number} था। दुकान पर उपलब्ध वास्तविक ShopCoin लाभ और ऑफ़र देखें।')
        else:
            title = f'Time to visit {bill.shop.name} again'
            message = (f'It has been a month since your purchase at {bill.shop.name}. '
                       f'Your bill was {bill.bill_number}. Check the shop for currently available ShopCoin benefits and offers.')
        _, was_created = InAppNotification.objects.get_or_create(
            event_key=f'shop-reengagement:{bill.pk}',
            defaults={'user_id': bill.customer.user_id, 'title': title, 'message': message,
                      'url': reverse('customers:bill_detail', args=(bill.pk,))},
        )
        created += int(was_created)

    week_key = now.isocalendar()
    week = f'{week_key.year}-{week_key.week:02d}'
    credits = Credit.objects.filter(
        status__in=(Credit.Status.UNPAID, Credit.Status.PARTIAL),
        original_amount__gt=F('paid_amount'), customer__notifications_enabled=True,
    ).select_related('customer__user', 'shop', 'bill')
    for credit in credits.iterator():
        if credit.remaining_amount <= 0:
            continue
        profile = getattr(credit.customer.user, 'profile', None)
        hindi = bool(profile and profile.preferred_language == 'hi')
        bill_number = credit.bill.bill_number if credit.bill_id else (credit.reference or str(credit.pk))
        if hindi:
            title = f'{credit.shop.name} का उधार बाकी है'
            message = (f'बिल/संदर्भ {bill_number} पर ₹{credit.remaining_amount:.2f} उधार बाकी है। '
                       f'भुगतान या जानकारी के लिए {credit.shop.name} से संपर्क करें।')
        else:
            title = f'Outstanding balance at {credit.shop.name}'
            message = (f'₹{credit.remaining_amount:.2f} remains due for bill/reference {bill_number}. '
                       f'Please contact {credit.shop.name} to arrange or discuss payment.')
        _, was_created = InAppNotification.objects.get_or_create(
            event_key=f'udhar-reminder:{credit.pk}:{week}',
            defaults={'user_id': credit.customer.user_id, 'title': title, 'message': message,
                      'url': reverse('customers:bill_detail', args=(credit.bill_id,)) if credit.bill_id else reverse('customers:history')},
        )
        created += int(was_created)
    return created
