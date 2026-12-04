import uuid
from decimal import Decimal
from django.utils import timezone

from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models


class Bill(models.Model):
    class Status(models.TextChoices):
        COMPLETED = 'COMPLETED', 'Completed'
        PENDING_REDEMPTION = 'PENDING_REDEMPTION', 'Pending coin redemption approval'
        CANCELLED = 'CANCELLED', 'Cancelled'
        REFUNDED = 'REFUNDED', 'Refunded'

    class PaymentStatus(models.TextChoices):
        UNPAID = 'UNPAID', 'Unpaid'
        PARTIAL = 'PARTIAL', 'Partially paid'
        PAID = 'PAID', 'Paid'

    bill_number = models.CharField(max_length=48, unique=True, editable=False)
    idempotency_key = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    shop = models.ForeignKey('shops.Shop', on_delete=models.CASCADE, related_name='bills')
    customer = models.ForeignKey('accounts.CustomerProfile', on_delete=models.CASCADE, related_name='bills')
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='created_bills')
    coin_rule = models.ForeignKey('wallet.CoinRule', on_delete=models.SET_NULL, null=True, blank=True, related_name='bills')
    subtotal = models.DecimalField(max_digits=12, decimal_places=2, validators=[MinValueValidator(0)])
    discount = models.DecimalField(max_digits=12, decimal_places=2, default=0, validators=[MinValueValidator(0)])
    total_amount = models.DecimalField(max_digits=12, decimal_places=2, validators=[MinValueValidator(0)])
    paid_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    payment_status = models.CharField(max_length=12, choices=PaymentStatus.choices, default=PaymentStatus.PAID, db_index=True)
    coins_earned = models.PositiveIntegerField(default=0)
    coin_value_per_coin = models.DecimalField(max_digits=9, decimal_places=2, null=True, blank=True)
    coin_value_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    wallet_balance_before = models.PositiveIntegerField(default=0)
    wallet_balance_after = models.PositiveIntegerField(default=0)
    cumulative_shopping_after = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    status = models.CharField(max_length=24, choices=Status.choices, default=Status.COMPLETED, db_index=True)
    issued_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ('-issued_at', '-pk')
        indexes = [
            models.Index(fields=('shop', '-issued_at')),
            models.Index(fields=('customer', '-issued_at')),
        ]
        constraints = [
            models.CheckConstraint(condition=models.Q(discount__lte=models.F('subtotal')), name='bill_discount_within_subtotal'),
            models.CheckConstraint(condition=models.Q(total_amount__gte=0), name='bill_total_nonnegative'),
            models.CheckConstraint(condition=models.Q(paid_amount__gte=0) & models.Q(paid_amount__lte=models.F('total_amount')), name='bill_paid_within_total'),
        ]

    def __str__(self):
        return self.bill_number

    @property
    def remaining_amount(self):
        return self.total_amount - self.paid_amount

    @property
    def coin_redemption_discount(self):
        return sum((item.reward_value for item in self.applied_redemptions.filter(bill_edit_adjustment__isnull=True)), Decimal('0.00'))

    @property
    def merchant_discount(self):
        return max(Decimal('0.00'), self.discount - self.coin_redemption_discount)

    def save(self, *args, **kwargs):
        if not self.bill_number and self.shop_id:
            self.bill_number = f'SC{self.shop_id}-{timezone.localtime():%Y%m%d%H%M%S}-{uuid.uuid4().hex[:12].upper()}'
        super().save(*args, **kwargs)


class BillItem(models.Model):
    bill = models.ForeignKey(Bill, on_delete=models.CASCADE, related_name='items')
    product = models.ForeignKey('shops.Product', on_delete=models.SET_NULL, null=True, blank=True, related_name='bill_items')
    product_name = models.CharField(max_length=180)
    quantity = models.PositiveIntegerField(validators=[MinValueValidator(1)])
    unit_price = models.DecimalField(max_digits=10, decimal_places=2, validators=[MinValueValidator(0)])
    line_total = models.DecimalField(max_digits=12, decimal_places=2, validators=[MinValueValidator(0)])

    class Meta:
        ordering = ('pk',)
        constraints = [models.CheckConstraint(condition=models.Q(quantity__gte=1), name='bill_item_quantity_positive')]

    def __str__(self):
        return f'{self.product_name} × {self.quantity}'


class BillEditHistory(models.Model):
    """Append-only snapshots of bill changes made through the shopkeeper UI."""
    bill = models.ForeignKey(Bill, on_delete=models.SET_NULL, null=True, blank=True, related_name='edit_history')
    bill_number = models.CharField(max_length=48, db_index=True)
    edited_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='bill_edits')
    reason = models.TextField()
    before_snapshot = models.JSONField()
    after_snapshot = models.JSONField()
    edited_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ('-edited_at', '-pk')

    def __str__(self):
        return f'{self.bill_number} edited at {self.edited_at}'

    def save(self, *args, **kwargs):
        if self.pk:
            raise ValueError('Bill edit history records are immutable.')
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError('Bill edit history records are immutable.')


class BillPayment(models.Model):
    bill = models.ForeignKey(Bill, on_delete=models.PROTECT, related_name='payments')
    amount = models.DecimalField(max_digits=12, decimal_places=2, validators=[MinValueValidator(Decimal('0.01'))])
    payment_reference = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    received_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name='received_bill_payments')
    coins_earned = models.PositiveIntegerField(default=0)
    coin_value_per_coin = models.DecimalField(max_digits=9, decimal_places=2, null=True, blank=True)
    coin_ledger = models.OneToOneField('wallet.CoinLedger', on_delete=models.SET_NULL, null=True, blank=True, related_name='bill_payment')
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ('created_at', 'pk')
        constraints = [models.CheckConstraint(condition=models.Q(amount__gt=0), name='bill_payment_amount_positive')]


class BillPaymentReversal(models.Model):
    payment = models.OneToOneField(BillPayment, on_delete=models.PROTECT, related_name='reversal')
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    reference = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    reversed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name='reversed_bill_payments')
    coin_ledger = models.OneToOneField('wallet.CoinLedger', on_delete=models.SET_NULL, null=True, blank=True, related_name='bill_payment_reversal')
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)


class Credit(models.Model):
    class Status(models.TextChoices):
        UNPAID = 'UNPAID', 'Unpaid'
        PARTIAL = 'PARTIAL', 'Partially paid'
        PAID = 'PAID', 'Paid'
        CANCELLED = 'CANCELLED', 'Cancelled'

    shop = models.ForeignKey('shops.Shop', on_delete=models.CASCADE, related_name='credits')
    customer = models.ForeignKey('accounts.CustomerProfile', on_delete=models.CASCADE, related_name='credits')
    bill = models.ForeignKey(Bill, on_delete=models.SET_NULL, null=True, blank=True, related_name='credits')
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name='created_credits')
    original_amount = models.DecimalField(max_digits=12, decimal_places=2, validators=[MinValueValidator(Decimal('0.01'))])
    paid_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    description = models.CharField(max_length=500, blank=True)
    reference = models.CharField(max_length=100, blank=True)
    due_date = models.DateField(null=True, blank=True)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.UNPAID, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ('-created_at', '-pk')
        constraints = [
            models.CheckConstraint(condition=models.Q(original_amount__gt=0), name='credit_original_positive'),
            models.CheckConstraint(condition=models.Q(paid_amount__gte=0) & models.Q(paid_amount__lte=models.F('original_amount')), name='credit_paid_within_original'),
            models.UniqueConstraint(fields=('bill',), condition=models.Q(bill__isnull=False), name='unique_credit_per_bill'),
        ]

    @property
    def remaining_amount(self):
        return self.original_amount - self.paid_amount


class CreditPayment(models.Model):
    credit = models.ForeignKey(Credit, on_delete=models.PROTECT, related_name='payments')
    amount = models.DecimalField(max_digits=12, decimal_places=2, validators=[MinValueValidator(Decimal('0.01'))])
    balance_after = models.DecimalField(max_digits=12, decimal_places=2)
    payment_reference = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    received_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name='received_credit_payments')
    coin_ledger = models.OneToOneField('wallet.CoinLedger', on_delete=models.SET_NULL, null=True, blank=True, related_name='credit_payment')
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ('created_at', 'pk')
        constraints = [models.CheckConstraint(condition=models.Q(amount__gt=0), name='credit_payment_amount_positive')]


class CreditPaymentReversal(models.Model):
    payment = models.OneToOneField(CreditPayment, on_delete=models.PROTECT, related_name='reversal')
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    reference = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    reversed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name='reversed_credit_payments')
    coin_ledger = models.OneToOneField('wallet.CoinLedger', on_delete=models.SET_NULL, null=True, blank=True, related_name='credit_payment_reversal')
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
