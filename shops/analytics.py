from datetime import date, timedelta
from decimal import Decimal

from django.db.models import Count, DecimalField, Q, Sum, Value
from django.db.models.functions import Coalesce, TruncDate, TruncMonth, TruncYear
from django.utils import timezone

from accounts.models import CustomerProfile
from transactions.models import Bill


ZERO_MONEY = Decimal('0.00')
MONEY_FIELD = DecimalField(max_digits=14, decimal_places=2)


def _sales(shop, start, end):
    return Bill.objects.filter(shop=shop, status=Bill.Status.COMPLETED, issued_at__date__gte=start, issued_at__date__lte=end)


def _totals(queryset):
    return queryset.aggregate(
        total=Coalesce(Sum('total_amount'), ZERO_MONEY, output_field=MONEY_FIELD),
        paid=Coalesce(Sum('paid_amount'), ZERO_MONEY, output_field=MONEY_FIELD),
        bills=Count('pk'),
    )


def _chart_series(shop, start, end, truncator, date_field, filter_field):
    sales_qs = _sales(shop, start, end)
    sales_rows = sales_qs.annotate(period=truncator('issued_at')).values('period').annotate(
        amount=Coalesce(Sum('total_amount'), ZERO_MONEY, output_field=MONEY_FIELD),
        paid=Coalesce(Sum('paid_amount'), ZERO_MONEY, output_field=MONEY_FIELD),
        bills=Count('pk'),
    ).order_by('period')
    customers_qs = CustomerProfile.objects.filter(
        connected_shop=shop, is_deleted=False,
        user__is_active=True, user__profile__is_deleted=False,
        **{f'{filter_field}__date__gte': start, f'{filter_field}__date__lte': end},
    )
    customer_rows = customers_qs.annotate(period=truncator(date_field)).values('period').annotate(customers=Count('pk')).order_by('period')
    sales_map = {row['period'].isoformat(): row for row in sales_rows}
    customers_map = {row['period'].isoformat(): row['customers'] for row in customer_rows}
    labels = sorted(set(sales_map) | set(customers_map))
    return {
        'labels': labels,
        'sales': [float(sales_map.get(label, {}).get('amount', ZERO_MONEY)) for label in labels],
        'paid': [float(sales_map.get(label, {}).get('paid', ZERO_MONEY)) for label in labels],
        'customers': [customers_map.get(label, 0) for label in labels],
        'bills': [sales_map.get(label, {}).get('bills', 0) for label in labels],
    }


def _parse_range(request, today):
    preset = request.GET.get('range', 'last_30_days')
    if preset == 'today':
        return preset, today, today
    if preset == 'yesterday':
        yesterday = today - timedelta(days=1)
        return preset, yesterday, yesterday
    if preset == 'last_7_days':
        return preset, today - timedelta(days=6), today
    if preset == 'last_30_days':
        return preset, today - timedelta(days=29), today
    if preset == 'this_month':
        return preset, today.replace(day=1), today
    if preset == 'last_month':
        first_this_month = today.replace(day=1)
        last_month_end = first_this_month - timedelta(days=1)
        return preset, last_month_end.replace(day=1), last_month_end
    if preset == 'this_year':
        return preset, today.replace(month=1, day=1), today
    if preset == 'custom':
        try:
            start = date.fromisoformat(request.GET.get('start', ''))
            end = date.fromisoformat(request.GET.get('end', ''))
            if start <= end and (end - start).days <= 3660:
                return preset, start, end
        except (TypeError, ValueError):
            pass
    return 'last_30_days', today - timedelta(days=29), today


def build_shop_analytics(shop, request):
    today = timezone.localdate()
    yesterday = today - timedelta(days=1)
    first_month = today.replace(day=1)
    last_month_end = first_month - timedelta(days=1)
    first_last_month = last_month_end.replace(day=1)
    first_week = today - timedelta(days=today.weekday())
    periods = {
        'today': (today, today), 'yesterday': (yesterday, yesterday),
        'this_week': (first_week, today), 'this_month': (first_month, today),
        'last_month': (first_last_month, last_month_end),
    }
    period_cards = {name: _totals(_sales(shop, start, end)) for name, (start, end) in periods.items()}
    selected, start, end = _parse_range(request, today)
    range_bills = _sales(shop, start, end)
    totals = _totals(range_bills)
    payment_totals = range_bills.aggregate(
        paid=Coalesce(Sum('paid_amount'), ZERO_MONEY, output_field=MONEY_FIELD),
        outstanding=Coalesce(Sum('total_amount') - Sum('paid_amount'), ZERO_MONEY, output_field=MONEY_FIELD),
        paid_bills=Count('pk', filter=Q(payment_status=Bill.PaymentStatus.PAID)),
        partial_bills=Count('pk', filter=Q(payment_status=Bill.PaymentStatus.PARTIAL)),
        unpaid_bills=Count('pk', filter=Q(payment_status=Bill.PaymentStatus.UNPAID)),
    )
    customers = CustomerProfile.objects.filter(connected_shop=shop, is_deleted=False, user__is_active=True, user__profile__is_deleted=False)
    customer_counts = {'total': customers.count()}
    # Returning means a customer has completed at least two bills; derive it
    # from a grouped query rather than counting joined bill rows.
    returning = customers.annotate(
        completed_count=Count('bills', filter=Q(bills__shop=shop, bills__status=Bill.Status.COMPLETED))
    ).filter(completed_count__gt=1).count()
    customer_counts['returning'] = returning
    customer_counts['new'] = max(0, customer_counts['total'] - returning)
    new_today = customers.filter(date_joined__date=today).count()
    new_this_month = customers.filter(date_joined__date__gte=first_month, date_joined__date__lte=today).count()
    new_last_month = customers.filter(date_joined__date__gte=first_last_month, date_joined__date__lte=last_month_end).count()

    data = {
        'daily': _chart_series(shop, start, end, TruncDate, 'date_joined', 'date_joined'),
        'monthly': _chart_series(shop, start, end, TruncMonth, 'date_joined', 'date_joined'),
        'yearly': _chart_series(shop, start, end, TruncYear, 'date_joined', 'date_joined'),
    }
    return {
        'period_cards': period_cards, 'totals': totals, 'payment_totals': payment_totals,
        'customer_counts': customer_counts, 'new_today': new_today,
        'new_this_month': new_this_month, 'new_last_month': new_last_month,
        'selected_range': selected, 'start_date': start.isoformat(), 'end_date': end.isoformat(),
        'chart_data': data,
    }
