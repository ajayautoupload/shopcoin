from django import forms
from django.core.validators import RegexValidator
from django.contrib.auth.password_validation import validate_password
from django.contrib.auth import get_user_model
from django.contrib.auth.forms import AuthenticationForm, UserCreationForm
from django.db import transaction
import re
from uuid import uuid4
from .models import CustomerProfile, ShopkeeperProfile, UserProfile

User = get_user_model()


def _phone_variants(phone):
    digits = ''.join(char for char in str(phone or '') if char.isdigit())
    local = digits[2:] if digits.startswith('91') and len(digits) == 12 else digits
    return {str(phone or '').strip(), digits, f'+{digits}', local, f'+91{local}', f'91{local}'}


def _normalize_edited_phone(value, existing=''):
    value = (value or '').strip()
    if re.fullmatch(r'\d{10}', value):
        return f'+91{value}'
    # Keep a previously valid international number intact when the customer
    # leaves it unchanged. New and changed numbers follow the +91/10-digit UI.
    if value == (existing or '').strip() and re.fullmatch(r'\+[1-9]\d{7,14}', value):
        return value
    raise forms.ValidationError('Enter exactly 10 digits.')


class RegistrationForm(UserCreationForm):
    email = forms.EmailField(required=False)
    first_name = forms.CharField(max_length=150)
    last_name = forms.CharField(max_length=150, required=False)

    class Meta:
        model = User
        fields = ('username', 'first_name', 'last_name', 'email', 'password1', 'password2')

    def clean_email(self):
        email = (self.cleaned_data.get('email') or '').strip().lower()
        if not email:
            return ''
        if User.objects.filter(email__iexact=email).exists():
            raise forms.ValidationError('An account with this email already exists.')
        return email

    @transaction.atomic
    def save(self, role, commit=True):
        if role != UserProfile.Role.SHOPKEEPER:
            raise ValueError('Customer accounts must be created by an approved shopkeeper.')
        user = super().save(commit=False)
        # Django still needs an internal username for authentication, but public
        # shopkeeper registration does not ask the person to choose one.
        if not user.username:
            user.username = f'shopkeeper_{uuid4().hex}'
        user.email = self.cleaned_data['email']
        user.first_name = self.cleaned_data['first_name']
        user.last_name = self.cleaned_data.get('last_name', '')
        if commit:
            user.save()
            UserProfile.objects.create(user=user, role=role)
            ShopkeeperProfile.objects.create(user=user, phone=self.cleaned_data['phone'])
        return user


class ShopkeeperRegistrationForm(RegistrationForm):
    phone = forms.CharField(max_length=16, validators=[ShopkeeperProfile._meta.get_field('phone').validators[0]])
    business_name = forms.CharField(max_length=160, required=False)

    class Meta(RegistrationForm.Meta):
        fields = ('first_name', 'last_name', 'email', 'phone', 'business_name', 'password1', 'password2')

    @transaction.atomic
    def save(self, role=UserProfile.Role.SHOPKEEPER, commit=True):
        user = super().save(role=role, commit=commit)
        if commit:
            ShopkeeperProfile.objects.filter(user=user).update(business_name=self.cleaned_data['business_name'])
        return user


class LoginForm(AuthenticationForm):
    username = forms.CharField(
        label='Mobile number',
        help_text='Use your registered mobile number. Existing accounts can also use their username.',
        widget=forms.TextInput(attrs={'autocomplete': 'username', 'inputmode': 'tel'}),
    )

    def confirm_login_allowed(self, user):
        """Keep customer accounts on the dedicated mobile-only login route."""
        super().confirm_login_allowed(user)
        profile = getattr(user, 'profile', None)
        if profile and profile.role == UserProfile.Role.CUSTOMER:
            raise forms.ValidationError(
                'Customer accounts must sign in with their registered mobile number.',
                code='customer_password_login_disabled',
            )


class CustomerLoginForm(forms.Form):
    mobile_number = forms.CharField(
        label='Mobile Number',
        max_length=16,
        validators=[CustomerProfile._meta.get_field('phone').validators[0]],
        widget=forms.TextInput(attrs={
            'class': 'form-control form-control-lg', 'inputmode': 'tel', 'pattern': r'\+?[0-9]{10,15}',
            'autocomplete': 'tel', 'placeholder': 'Enter your mobile number',
        }),
    )

    def __init__(self, request=None, *args, **kwargs):
        self.request = request
        self.user_cache = None
        super().__init__(*args, **kwargs)

    def clean_mobile_number(self):
        from .models import UserProfile
        mobile = self.cleaned_data['mobile_number'].strip()
        matches = list(
            CustomerProfile.objects.filter(
                phone__in=_phone_variants(mobile),
                is_deleted=False,
                user__is_active=True,
                user__profile__role=UserProfile.Role.CUSTOMER,
                user__profile__is_deleted=False,
                connected_shop__isnull=False,
            ).select_related('user', 'user__profile', 'connected_shop').order_by('pk')[:2]
        )
        # Never guess which record to use when legacy records have variant
        # phone formats that evade the canonical unique-phone constraint.
        if len(matches) != 1:
            raise forms.ValidationError('No active customer account is registered with this mobile number.')
        self.user_cache = matches[0].user
        self.user_cache.backend = 'accounts.backends.MobileOrUsernameBackend'
        return mobile

    def get_user(self):
        return self.user_cache


class ShopkeeperCustomerForm(forms.Form):
    name = forms.CharField(max_length=150, label='Customer name')
    phone = forms.RegexField(regex=r'^\d{10}$', max_length=10, label='Mobile number', error_messages={'invalid': 'Enter exactly 10 digits.'}, widget=forms.TextInput(attrs={'inputmode': 'numeric', 'pattern': '[0-9]{10}', 'maxlength': '10', 'autocomplete': 'tel-national', 'placeholder': 'Enter 10-digit mobile number'}))
    email = forms.EmailField(required=False)
    password = forms.CharField(widget=forms.PasswordInput(attrs={'autocomplete': 'new-password'}), strip=False)
    confirm_password = forms.CharField(label='Confirm password', widget=forms.PasswordInput(attrs={'autocomplete': 'new-password'}), strip=False)
    address = forms.CharField(max_length=255, required=False)
    image = forms.ImageField(required=False, label='Profile photo')

    def __init__(self, *args, shop, **kwargs):
        self.shop = shop
        super().__init__(*args, **kwargs)

    def clean_name(self):
        name = ' '.join(self.cleaned_data['name'].split())
        if not name:
            raise forms.ValidationError('Enter the customer’s name.')
        return name

    def clean_phone(self):
        phone = '+91' + self.cleaned_data['phone']
        existing = CustomerProfile.objects.filter(phone__in=_phone_variants(phone), is_deleted=False).select_related('connected_shop').first()
        if existing:
            if existing.connected_shop_id == self.shop.pk:
                raise forms.ValidationError('This customer is already registered with your shop.')
            raise forms.ValidationError('This mobile number is already registered with another shop.')
        return phone

    def clean(self):
        cleaned = super().clean()
        password = cleaned.get('password')
        confirm = cleaned.get('confirm_password')
        if password and confirm and password != confirm:
            self.add_error('confirm_password', 'Passwords do not match.')
        if password:
            first, _, last = cleaned.get('name', '').partition(' ')
            candidate = User(first_name=first, last_name=last, email=cleaned.get('email', ''))
            try:
                validate_password(password, user=candidate)
            except forms.ValidationError as error:
                self.add_error('password', error)
        return cleaned


class ShopkeeperCustomerEditForm(forms.ModelForm):
    first_name = forms.CharField(max_length=150, label='First name')
    last_name = forms.CharField(max_length=150, required=False, label='Last name')
    email = forms.EmailField(required=False, label='Email')
    phone = forms.CharField(max_length=16, label='Mobile number', widget=forms.TextInput(attrs={'inputmode': 'numeric', 'pattern': '[0-9]{10}', 'maxlength': '10', 'placeholder': 'Enter 10-digit mobile number'}))

    class Meta:
        model = CustomerProfile
        fields = ('phone', 'image', 'address', 'city', 'state', 'pincode')

    def __init__(self, *args, user, shop, **kwargs):
        self.user = user
        self.shop = shop
        super().__init__(*args, **kwargs)
        self.fields['first_name'].initial = user.first_name
        self.fields['last_name'].initial = user.last_name
        self.fields['email'].initial = user.email
        stored_phone = (self.instance.phone or '').strip()
        if stored_phone.startswith('+91') and len(stored_phone) == 13 and stored_phone[3:].isdigit():
            self.initial['phone'] = stored_phone[3:]
        elif len(stored_phone) == 10 and stored_phone.isdigit():
            self.initial['phone'] = stored_phone
        elif re.fullmatch(r'\+[1-9]\d{7,14}', stored_phone):
            self.initial['phone'] = stored_phone
            self.fields['phone'].widget.attrs.update({'inputmode': 'tel', 'pattern': r'\+[1-9]\d{7,14}', 'maxlength': '16', 'placeholder': 'Existing international number'})
        profile = getattr(user, 'profile', None)
        # WhatsApp consent is customer-controlled and intentionally excluded
        # from the shopkeeper edit form. Keep this localization safe if the
        # form's field set changes in the future.
        if 'whatsapp_consent' in self.fields:
            if profile and profile.preferred_language == 'hi':
                self.fields['whatsapp_consent'].label = 'WhatsApp पर बिल अपडेट'
                self.fields['whatsapp_consent'].help_text = 'अपने दर्ज मोबाइल नंबर पर ShopCoin बिल अपडेट पाने के लिए सहमति दें।'
            else:
                self.fields['whatsapp_consent'].label = 'WhatsApp bill updates'
                self.fields['whatsapp_consent'].help_text = 'Opt in to receive ShopCoin bill updates at your registered mobile number.'

    def clean_phone(self):
        phone = _normalize_edited_phone(self.cleaned_data['phone'], self.instance.phone)
        if phone and CustomerProfile.objects.filter(phone__in=_phone_variants(phone), is_deleted=False).exclude(pk=self.instance.pk).exists():
            raise forms.ValidationError('This mobile number is already used by another active customer.')
        return phone

    @transaction.atomic
    def save(self, commit=True):
        customer = super().save(commit=commit)
        if commit:
            self.user.first_name = self.cleaned_data['first_name'].strip()
            self.user.last_name = self.cleaned_data['last_name'].strip()
            self.user.email = (self.cleaned_data.get('email') or '').strip().lower()
            self.user.save(update_fields=('first_name', 'last_name', 'email'))
        return customer


class CustomerProfileForm(forms.ModelForm):
    first_name = forms.CharField(max_length=150)
    last_name = forms.CharField(max_length=150, required=False)
    email = forms.EmailField()
    phone = forms.CharField(max_length=16, label='Mobile number', widget=forms.TextInput(attrs={'inputmode': 'numeric', 'pattern': '[0-9]{10}', 'maxlength': '10', 'placeholder': 'Enter 10-digit mobile number'}))

    class Meta:
        model = CustomerProfile
        fields = ('phone', 'image', 'address', 'city', 'state', 'pincode', 'notifications_enabled', 'whatsapp_consent', 'privacy_show_name')

    def __init__(self, *args, user, **kwargs):
        self.user = user
        super().__init__(*args, **kwargs)
        self.initial_whatsapp_consent = bool(self.instance.whatsapp_consent)
        self.fields['first_name'].initial = user.first_name
        self.fields['last_name'].initial = user.last_name
        self.fields['email'].initial = user.email
        stored_phone = (self.instance.phone or '').strip()
        self.initial['phone'] = stored_phone[3:] if stored_phone.startswith('+91') and len(stored_phone) == 13 and stored_phone[3:].isdigit() else stored_phone
        if re.fullmatch(r'\+[1-9]\d{7,14}', stored_phone) and not stored_phone.startswith('+91'):
            self.fields['phone'].widget.attrs.update({'inputmode': 'tel', 'pattern': r'\+[1-9]\d{7,14}', 'maxlength': '16', 'placeholder': 'Existing international number'})

    def clean_email(self):
        email = self.cleaned_data['email'].strip().lower()
        if User.objects.filter(email__iexact=email).exclude(pk=self.user.pk).exists():
            raise forms.ValidationError('An account with this email already exists.')
        return email

    def clean_phone(self):
        phone = _normalize_edited_phone(self.cleaned_data['phone'], self.instance.phone)
        if phone and CustomerProfile.objects.filter(phone__in=_phone_variants(phone), is_deleted=False).exclude(user=self.user).exists():
            raise forms.ValidationError('An account with this mobile number already exists.')
        return phone

    @transaction.atomic
    def save(self, commit=True):
        profile = super().save(commit=commit)
        if commit:
            if self.cleaned_data.get('whatsapp_consent') and not self.initial_whatsapp_consent:
                from django.utils import timezone
                profile.whatsapp_consent_at = timezone.now()
                profile.whatsapp_consent_source = 'customer_profile'
                profile.save(update_fields=('whatsapp_consent_at', 'whatsapp_consent_source', 'updated_at'))
            self.user.first_name = self.cleaned_data['first_name']
            self.user.last_name = self.cleaned_data['last_name']
            self.user.email = self.cleaned_data['email']
            self.user.save(update_fields=('first_name', 'last_name', 'email'))
        return profile


class ShopkeeperProfileForm(forms.ModelForm):
    first_name = forms.CharField(max_length=150)
    last_name = forms.CharField(max_length=150, required=False)
    email = forms.EmailField()
    shop_name = forms.CharField(max_length=180, label='Shop name', required=False)
    shop_description = forms.CharField(label='Shop description', required=False, widget=forms.Textarea(attrs={'rows': 3}))
    shop_logo = forms.ImageField(label='Shop logo', required=False)
    shop_address = forms.CharField(max_length=255, label='Shop address', required=False)
    shop_city = forms.CharField(max_length=100, label='City', required=False)
    shop_state = forms.CharField(max_length=100, label='State', required=False)
    shop_pincode = forms.CharField(
        max_length=10, label='PIN code', required=False,
        validators=[RegexValidator(r'^[0-9A-Za-z -]{4,10}$', 'Enter a valid postal code.')],
    )
    shop_email = forms.EmailField(label='Shop email', required=False)

    class Meta:
        model = ShopkeeperProfile
        fields = ('phone', 'business_name', 'contact_email')

    def __init__(self, *args, user, shop=None, **kwargs):
        self.user = user
        self.shop = shop
        super().__init__(*args, **kwargs)
        self.fields['first_name'].initial = user.first_name
        self.fields['last_name'].initial = user.last_name
        self.fields['email'].initial = user.email
        if shop:
            self.fields['shop_name'].initial = shop.name
            self.fields['shop_description'].initial = shop.description
            self.fields['shop_address'].initial = shop.address
            self.fields['shop_city'].initial = shop.city
            self.fields['shop_state'].initial = shop.state
            self.fields['shop_pincode'].initial = shop.pincode
            self.fields['shop_email'].initial = shop.email
            for field_name in ('shop_name', 'shop_address', 'shop_city', 'shop_state', 'shop_pincode'):
                self.fields[field_name].required = True
        text_placeholders = {
            'first_name': ('अपना पहला नाम लिखें', 'Enter your first name'),
            'last_name': ('अपना अंतिम नाम लिखें', 'Enter your last name'),
            'email': ('अपना ईमेल पता दर्ज करें', 'Enter your email address'),
            'phone': ('मोबाइल नंबर दर्ज करें', 'Enter your mobile number'),
            'business_name': ('व्यवसाय का नाम लिखें', 'Enter your business name'),
            'contact_email': ('संपर्क ईमेल दर्ज करें', 'Enter a contact email'),
            'shop_name': ('दुकान का नाम लिखें', 'Enter your shop name'),
            'shop_description': ('दुकान का संक्षिप्त परिचय लिखें', 'Describe your shop'),
            'shop_address': ('दुकान का पूरा पता लिखें', 'Enter the full shop address'),
            'shop_city': ('शहर का नाम लिखें', 'Enter the city'),
            'shop_state': ('राज्य का नाम लिखें', 'Enter the state'),
            'shop_pincode': ('पिन कोड दर्ज करें', 'Enter the PIN code'),
            'shop_email': ('दुकान का ईमेल दर्ज करें', 'Enter the shop email'),
        }
        for name, (hi, en) in text_placeholders.items():
            self.fields[name].widget.attrs['placeholder'] = f'{hi} / {en}'
        self.fields['shop_logo'].widget.attrs['accept'] = 'image/*'

    def clean_email(self):
        email = self.cleaned_data['email'].strip().lower()
        if User.objects.filter(email__iexact=email).exclude(pk=self.user.pk).exists():
            raise forms.ValidationError('An account with this email already exists.')
        return email

    @transaction.atomic
    def save(self, commit=True):
        profile = super().save(commit=commit)
        if commit:
            self.user.first_name = self.cleaned_data['first_name']
            self.user.last_name = self.cleaned_data['last_name']
            self.user.email = self.cleaned_data['email']
            self.user.save(update_fields=('first_name', 'last_name', 'email'))
            if self.shop:
                shop = self.shop
                shop.name = self.cleaned_data['shop_name']
                shop.description = self.cleaned_data['shop_description']
                shop.address = self.cleaned_data['shop_address']
                shop.city = self.cleaned_data['shop_city']
                shop.state = self.cleaned_data['shop_state']
                shop.pincode = self.cleaned_data['shop_pincode']
                shop.email = self.cleaned_data['shop_email']
                shop.phone = self.cleaned_data['phone']
                if self.cleaned_data.get('shop_logo'):
                    shop.logo = self.cleaned_data['shop_logo']
                shop.save()
        return profile


class NotificationSettingsForm(forms.ModelForm):
    class Meta:
        model = CustomerProfile
        fields = ('notifications_enabled',)


class PrivacySettingsForm(forms.ModelForm):
    class Meta:
        model = CustomerProfile
        fields = ('privacy_show_name',)
