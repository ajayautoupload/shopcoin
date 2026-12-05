from django.contrib.auth import get_user_model
from django.contrib.auth.backends import ModelBackend

from .models import ShopkeeperProfile, UserProfile


class MobileOrUsernameBackend(ModelBackend):
    """Authenticate shopkeepers by mobile and staff by username."""

    def authenticate(self, request, username=None, password=None, **kwargs):
        User = get_user_model()
        identifier = username or kwargs.get(User.USERNAME_FIELD)
        if not identifier or password is None:
            return None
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
