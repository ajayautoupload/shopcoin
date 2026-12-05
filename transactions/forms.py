from decimal import Decimal

from django import forms
from django.forms import formset_factory

from shops.models import Product
from wallet.models import CoinRedemption
from notifications.whatsapp import is_valid_whatsapp_phone
from .models import Bill


class BillDetailsForm(forms.Form):
    idempotency_key = forms.UUIDField(widget=forms.HiddenInput)
    request_whatsapp_consent = forms.BooleanField(
        required=False,
        initial=False,
        label='Customer agrees to receive bill updates on WhatsApp',
        help_text='Ask the customer first. This allows ShopCoin to send bill and transaction updates to this number.',
        widget=forms.CheckboxInput(attrs={'class': 'form-check-input'}),
    )
    payment_received = forms.DecimalField(
        label='Payment received (₹)', required=False, initial=Decimal('0.00'), min_value=Decimal('0.00'),
        max_digits=12, decimal_places=2,
        widget=forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01', 'min': '0', 'value': '0.00', 'id': 'id_payment_received'}),
    )
    discount = forms.DecimalField(
        label='Bill discount', required=False, initial=Decimal('0.00'), min_value=Decimal('0.00'),
        max_digits=12, decimal_places=2,
        widget=forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01', 'min': '0', 'value': '0'}),
    )
    redemption_coins = forms.IntegerField(
        required=False, min_value=0, initial=0, label='Apply ShopCoin redemption',
        widget=forms.NumberInput(attrs={'class': 'form-control', 'min': '0', 'step': '1', 'value': '0', 'id': 'id_redemption_coins'}),
    )
    redemption_to_apply = forms.ModelChoiceField(queryset=CoinRedemption.objects.none(), required=False, label='Apply confirmed coins from an earlier bill')

    def __init__(self, *args, shop, customer=None, customer_phone=None, available_redemption_coins=0, allow_redemption_apply=False, allow_whatsapp_consent=True, **kwargs):
        super().__init__(*args, **kwargs)
        self.customer_has_whatsapp_consent = bool(customer and customer.whatsapp_consent)
        self.customer_has_valid_whatsapp_phone = is_valid_whatsapp_phone(
            customer.phone if customer else customer_phone,
        )
        if self.customer_has_whatsapp_consent:
            self.fields.pop('request_whatsapp_consent')
        elif not allow_whatsapp_consent:
            self.fields.pop('request_whatsapp_consent')
        elif not self.customer_has_valid_whatsapp_phone:
            self.fields['request_whatsapp_consent'].disabled = True
        self.can_request_whatsapp_consent = 'request_whatsapp_consent' in self.fields
        if available_redemption_coins:
            self.fields['redemption_coins'].max_value = available_redemption_coins
            self.fields['redemption_coins'].widget.attrs['max'] = available_redemption_coins
        else:
            self.fields.pop('redemption_coins')
        if allow_redemption_apply:
            self.fields['redemption_to_apply'].queryset = CoinRedemption.objects.filter(
                shop=shop, customer=customer, applied_bill__isnull=True,
                source_bill__isnull=False, source_bill__status=Bill.Status.COMPLETED,
                status=CoinRedemption.Status.COMPLETED,
            ).order_by('-redeemed_at')
        else:
            self.fields.pop('redemption_to_apply')


class BillEditForm(forms.Form):
    REASON_SUGGESTIONS = (
        ('Product changed', 'Product changed'), ('Product quantity corrected', 'Product quantity corrected'),
        ('Product price corrected', 'Product price corrected'), ('Discount updated', 'Discount updated'),
        ('Tax/GST corrected', 'Tax/GST corrected'), ('Customer details corrected', 'Customer details corrected'),
        ('Bill amount corrected', 'Bill amount corrected'), ('Product added', 'Product added'),
        ('Product removed', 'Product removed'), ('Payment details updated', 'Payment details updated'),
        ('Billing mistake corrected', 'Billing mistake corrected'), ('Stock entry corrected', 'Stock entry corrected'),
        ('Product returned', 'Product returned'), ('Duplicate item removed', 'Duplicate item removed'),
        ('Other reason', 'Other reason'),
    )
    reason = forms.CharField(
        required=True, max_length=500, label='Edit reason',
        widget=forms.TextInput(attrs={'class': 'form-control', 'list': 'bill-edit-reasons', 'maxlength': '500', 'placeholder': 'Choose a reason or enter a custom reason'}),
    )
    custom_reason = forms.CharField(required=False, max_length=500, label='Custom reason', widget=forms.TextInput(attrs={'class': 'form-control', 'maxlength': '500', 'placeholder': 'Enter the specific reason'}))
    discount_mode = forms.ChoiceField(
        required=False, choices=(('fixed', 'Fixed amount'), ('percent', 'Percentage')),
        initial='fixed', widget=forms.Select(attrs={'class': 'form-select'}),
    )
    discount = forms.DecimalField(
        required=False, initial=Decimal('0.00'), min_value=Decimal('0.00'),
        max_digits=12, decimal_places=2, label='Bill discount (₹)',
        widget=forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01', 'min': '0'}),
    )
    paid_amount = forms.DecimalField(
        required=False, min_value=Decimal('0.00'), max_digits=12, decimal_places=2,
        label='Paid amount (₹)',
        widget=forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01', 'min': '0'}),
    )

    def __init__(self, *args, bill_total=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.bill_total = Decimal(bill_total) if bill_total is not None else None

    def clean_reason(self):
        reason = self.cleaned_data['reason'].strip()
        custom_reason = (self.data.get('custom_reason') or '').strip()
        if reason == 'Other reason':
            if not custom_reason:
                raise forms.ValidationError('Enter a custom reason when choosing Other reason.')
            return custom_reason
        if not reason:
            raise forms.ValidationError('An edit reason is required.')
        return reason

    def clean_paid_amount(self):
        amount = self.cleaned_data.get('paid_amount')
        # The revised total is determined from the item formset in the service.
        if amount is not None and amount < 0:
            raise forms.ValidationError('Paid amount cannot exceed the bill total.')
        return amount


class BillItemForm(forms.Form):
    product = forms.ModelChoiceField(
        queryset=Product.objects.none(), required=False, label='Catalog product',
        widget=forms.Select(attrs={'class': 'form-select bill-product-select'}),
    )
    product_name = forms.CharField(
        max_length=180, required=False, label='Product name',
        widget=forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Product name'}),
    )
    quantity = forms.IntegerField(
        min_value=1, initial=1, label='Qty',
        widget=forms.NumberInput(attrs={'class': 'form-control bill-quantity', 'min': '1', 'step': '1', 'value': '1'}),
    )
    unit_price = forms.DecimalField(
        required=False, min_value=Decimal('0.00'), max_digits=10, decimal_places=2, label='Price',
        widget=forms.NumberInput(attrs={'class': 'form-control bill-price', 'min': '0', 'step': '0.01', 'placeholder': '0.00'}),
    )

    def __init__(self, *args, shop, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['product'].queryset = Product.objects.filter(shop=shop, is_active=True).order_by('name')

    def clean(self):
        cleaned = super().clean()
        product = cleaned.get('product')
        product_name = (cleaned.get('product_name') or '').strip()
        unit_price = cleaned.get('unit_price')
        if product:
            if not product_name:
                cleaned['product_name'] = product.name
            if unit_price is None:
                cleaned['unit_price'] = product.effective_price
        elif not product_name:
            raise forms.ValidationError('Select a catalog product or enter a product name.')
        if cleaned.get('unit_price') is None:
            self.add_error('unit_price', 'Enter a price for this product.')
        return cleaned


BillItemFormSet = formset_factory(BillItemForm, extra=1, min_num=1, validate_min=True, max_num=40, validate_max=True, can_delete=True)
