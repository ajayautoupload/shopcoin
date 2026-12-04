from django.contrib.auth import get_user_model
from django.contrib.auth.backends import ModelBackend

from .models import CustomerProfile, ShopkeeperProfile, UserProfile


class MobileOrUsernameBackend(ModelBackend):
    """Authenticate customers and shopkeepers by mobile, with username compatibility."""

    def authenticate_customer_mobile(self, mobile, password):
        """Customer-only credential check used by the dedicated customer login."""
        if not mobile or password is None:
            return None
        digits = str(mobile).strip().lstrip('+')
        local = digits[2:] if digits.startswith('91') and len(digits) == 12 else digits
        candidates = {str(mobile).strip(), digits, f'+{digits}', local, f'+91{local}', f'91{local}'}
        customer = CustomerProfile.objects.select_related('user', 'user__profile').filter(
            phone__in=candidates, is_deleted=False, user__is_active=True,
            user__profile__role=UserProfile.Role.CUSTOMER,
            user__profile__is_deleted=False,
        ).first()
        if customer and customer.user.check_password(password) and self.user_can_authenticate(customer.user):
            customer.user.backend = 'accounts.backends.MobileOrUsernameBackend'
            return customer.user
        return None

    def authenticate(self, request, username=None, password=None, **kwargs):
        User = get_user_model()
        identifier = username or kwargs.get(User.USERNAME_FIELD)
        if not identifier or password is None:
            return None
        customer = self.authenticate_customer_mobile(identifier, password)
        if customer:
            return customer
        shopkeeper = ShopkeeperProfile.objects.select_related('user', 'user__profile').filter(
            phone=identifier, user__is_active=True,
            user__profile__role=UserProfile.Role.SHOPKEEPER,
            user__profile__is_deleted=False,
        ).first()
        if shopkeeper and shopkeeper.user.check_password(password) and self.user_can_authenticate(shopkeeper.user):
            shopkeeper.user.backend = 'accounts.backends.MobileOrUsernameBackend'
            return shopkeeper.user
        user = User.objects.filter(**{User.USERNAME_FIELD: identifier}).first()
        if user and user.check_password(password) and self.user_can_authenticate(user):
            profile = getattr(user, 'profile', None)
            if user.is_superuser or (profile and profile.role == UserProfile.Role.SHOPKEEPER and not profile.is_deleted):
                return user
        return None
