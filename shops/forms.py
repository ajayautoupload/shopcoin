from django import forms
from accounts.models import phone_validator
from offers.models import ShopAd
from .models import Product, Shop


class ShopForm(forms.ModelForm):
    name = forms.CharField(
        max_length=180,
        widget=forms.TextInput(attrs={'placeholder': 'Enter Your Shop Name'}),
    )

    class Meta:
        model = Shop
        fields = ('name', 'description', 'logo', 'phone', 'email', 'address', 'city', 'state', 'pincode')
        widgets = {'description': forms.Textarea(attrs={'rows': 3})}

    def clean_name(self):
        name = self.cleaned_data['name'].strip()
        if not name:
            raise forms.ValidationError('Enter your shop name.')
        return name


class CustomerLookupForm(forms.Form):
    phone = forms.CharField(max_length=16, validators=[phone_validator], label='Customer mobile number')


class BillCustomerDetailsForm(forms.Form):
    name = forms.CharField(
        max_length=150, label='Customer name',
        widget=forms.TextInput(attrs={'class': 'form-control', 'autocomplete': 'name', 'placeholder': 'Customer name'}),
    )
    phone = forms.RegexField(
        regex=r'^\d{10}$', max_length=10, label='Mobile number',
        error_messages={'invalid': 'Enter exactly 10 digits.'},
        widget=forms.TextInput(attrs={
            'class': 'form-control', 'inputmode': 'numeric', 'pattern': '[0-9]{10}',
            'maxlength': '10', 'autocomplete': 'tel-national', 'placeholder': 'Enter 10-digit mobile number',
        }),
    )

    def clean_name(self):
        name = ' '.join(self.cleaned_data['name'].split())
        if not name:
            raise forms.ValidationError('Enter the customer’s name.')
        return name

    def clean_phone(self):
        return '+91' + self.cleaned_data['phone']


class ProductForm(forms.ModelForm):
    class Meta:
        model = Product
        fields = ('name', 'image', 'price', 'discount_price', 'category', 'sizes', 'colors', 'description', 'is_new', 'is_active')
        widgets = {'description': forms.Textarea(attrs={'rows': 4}), 'price': forms.NumberInput(attrs={'step': '0.01', 'min': '0'}), 'discount_price': forms.NumberInput(attrs={'step': '0.01', 'min': '0'})}


class ShopAdForm(forms.ModelForm):
    class Meta:
        model = ShopAd
        fields = ('image', 'title', 'description', 'offer_text', 'cta_text', 'cta_url', 'display_order', 'start_date', 'end_date', 'is_active')
        widgets = {
            'description': forms.Textarea(attrs={'rows': 3}),
            'cta_url': forms.URLInput(attrs={'placeholder': 'https://example.com/shop'}),
            'display_order': forms.NumberInput(attrs={'min': '0', 'step': '1'}),
            'start_date': forms.DateInput(attrs={'type': 'date'}),
            'end_date': forms.DateInput(attrs={'type': 'date'}),
        }
        help_texts = {
            'image': 'Wide images around 16:6 or 3:1 work best.',
            'display_order': 'Lower numbers are shown first.',
            'cta_text': 'Optional button label. A button appears only when a destination link is provided.',
            'cta_url': 'Optional destination for the banner button.',
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['display_order'].required = False
        self.fields['display_order'].initial = 0

    def clean(self):
        cleaned = super().clean()
        if cleaned.get('display_order') is None:
            cleaned['display_order'] = 0
        return cleaned
