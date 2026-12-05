from uuid import uuid4
from decimal import Decimal

from django.core.exceptions import PermissionDenied
from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.utils import timezone

from .models import CustomerProfile, UserProfile
from shops.access import is_approved_shop, shop_is_owned_by

User = get_user_model()


@transaction.atomic
def resolve_customer_for_billing(shopkeeper, shop, *, name, phone):
    """Find a phone match or create/connect one inside the bill transaction.

    A customer's existing connection is never transferred. A soft-deleted or
    ambiguous phone match is rejected instead of creating another account.
    """
    if not shop_is_owned_by(shopkeeper, shop) or not is_approved_shop(shop):
        raise PermissionDenied('Only the owner of an approved shop can bill customers.')

    from django.core.exceptions import ValidationError
    from .forms import _phone_variants

    phone = (phone or '').strip()
    digits = ''.join(character for character in phone if character.isdigit())
    if len(digits) == 10:
        digits = '91' + digits
        phone = '+91' + digits
    if not phone.startswith('+91') or len(digits) != 12 or not digits.startswith('91'):
        raise ValidationError('Enter a valid 10-digit Indian mobile number.')
    normalized_name = ' '.join((name or '').split())[:150]
    if not normalized_name:
        raise ValidationError('Enter the customer’s name.')

    matches = list(
        CustomerProfile.objects.select_for_update().filter(phone__in=_phone_variants(phone))
        .select_related('user', 'connected_shop', 'user__profile').order_by('pk')[:2]
    )
    if len(matches) > 1:
        raise ValidationError('More than one account matches this mobile number. Ask an administrator to resolve the duplicate records.')
    if matches:
        customer = matches[0]
        profile = customer.user.profile
        if customer.is_deleted or profile.is_deleted or not customer.user.is_active:
            raise ValidationError('This mobile number belongs to an inactive or deleted customer account.')
        if profile.role != UserProfile.Role.CUSTOMER:
            raise ValidationError('This mobile number belongs to an account that cannot be billed as a customer.')
        if customer.connected_shop_id is None:
            customer.connected_shop = shop
            customer.save(update_fields=('connected_shop', 'updated_at'))
            if not (customer.user.first_name or customer.user.last_name):
                first_name, _, last_name = normalized_name.partition(' ')
                customer.user.first_name = first_name
                customer.user.last_name = last_name
                customer.user.save(update_fields=('first_name', 'last_name'))
            from wallet.models import Wallet
            Wallet.objects.get_or_create(customer=customer)
        return customer

    first_name, _, last_name = normalized_name.partition(' ')
    # Savepoint allows a concurrent request's unique-phone winner to be read
    # safely after the losing insert rolls back.
    try:
        with transaction.atomic():
            user = User(username=f'customer_{uuid4().hex}', first_name=first_name, last_name=last_name)
            user.set_unusable_password()
            user.save(force_insert=True)
            UserProfile.objects.create(user=user, role=UserProfile.Role.CUSTOMER)
            customer = CustomerProfile.objects.create(user=user, connected_shop=shop, phone=phone)
            from wallet.models import Wallet
            Wallet.objects.create(customer=customer)
        return customer
    except IntegrityError:
        concurrent_matches = list(
            CustomerProfile.objects.select_for_update().filter(phone__in=_phone_variants(phone))
            .select_related('user', 'connected_shop', 'user__profile').order_by('pk')[:2]
        )
        if len(concurrent_matches) == 1:
            customer = concurrent_matches[0]
            if customer.is_deleted or not customer.user.is_active or customer.user.profile.role != UserProfile.Role.CUSTOMER:
                raise ValidationError('This mobile number belongs to an inactive or deleted account.')
            if customer.connected_shop_id is None:
                customer.connected_shop = shop
                customer.save(update_fields=('connected_shop', 'updated_at'))
                from wallet.models import Wallet
                Wallet.objects.get_or_create(customer=customer)
            return customer
        if len(concurrent_matches) > 1:
            raise ValidationError('More than one account matches this mobile number. Ask an administrator to resolve the duplicate records.')
        raise


@transaction.atomic
def create_customer_for_shopkeeper(shopkeeper, shop, data):
    if not shop_is_owned_by(shopkeeper, shop) or not is_approved_shop(shop):
        raise PermissionDenied('Only the owner of an approved shop can create its customers.')

    first_name, _, last_name = data['name'].partition(' ')
    user = User.objects.create_user(
        username=f'customer_{uuid4().hex}',
        first_name=first_name,
        last_name=last_name,
        email=data.get('email') or '',
        password=data['password'],
    )
    UserProfile.objects.create(user=user, role=UserProfile.Role.CUSTOMER)
    customer = CustomerProfile.objects.create(
        user=user,
        connected_shop=shop,
        phone=data['phone'],
        address=data.get('address') or '',
        image=data.get('image'),
    )
    from wallet.models import Wallet
    Wallet.objects.create(customer=customer)
    return customer


@transaction.atomic
def deactivate_customer_account(user):
    user = User.objects.select_for_update().get(pk=user.pk)
    customer = CustomerProfile.objects.select_for_update().get(user=user)
    if customer.is_deleted:
        return customer
    from wallet.models import CoinLedger, Wallet
    from wallet.services import get_coin_source_summary
    wallet, _ = Wallet.objects.select_for_update().get_or_create(customer=customer)
    before = wallet.balance
    balance = before
    for source, data in get_coin_source_summary(wallet).items():
        coins = data['coins']
        if not coins:
            continue
        unit_value = (data['value'] / coins).quantize(Decimal('0.01'))
        next_balance = max(0, balance - coins)
        CoinLedger.objects.create(
            wallet=wallet, shop=customer.connected_shop,
            entry_type=CoinLedger.EntryType.ACCOUNT_DELETION,
            coin_source=source, coin_value_per_coin=unit_value,
            coin_delta=-coins, balance_before=balance, balance_after=next_balance,
            description='Balance reset when customer account was deleted.',
        )
        balance = next_balance
    wallet.balance = 0
    wallet.save(update_fields=('balance', 'updated_at'))
    customer.is_deleted = True
    customer.save(update_fields=('is_deleted', 'updated_at'))
    profile = user.profile
    profile.is_deleted = True
    profile.deleted_at = timezone.now()
    profile.deleted_by = user
    profile.save(update_fields=('is_deleted', 'deleted_at', 'deleted_by', 'updated_at'))
    user.is_active = False
    user.save(update_fields=('is_active',))
    return customer
