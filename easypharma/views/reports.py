import logging
import json as json_module
import uuid
from django.core.cache import cache
from django.db.models import Prefetch
from django.views import View
from django.shortcuts import render
from django.http import JsonResponse
from decimal import Decimal
from django.contrib.auth.mixins import LoginRequiredMixin
from django.utils.decorators import method_decorator
from easypharma.models.stock import StockBatch
from easypharma.models.Items import Products, ProductSchedule
from easypharma.models.purchase_invoice import PurchaseInvoice, PurchaseItem
from easypharma.models.sales import SaleInvoice, SaleItem, SalesReturn
from easypharma.models.doctor import DoctorModel
from django.db.models import Sum, F, DecimalField, ExpressionWrapper, Q, Count, Avg, Max, Min
from django.utils.timezone import now
from datetime import datetime, timedelta,date
from tenants.models import Tenant
from easypharma.permissions import module_required

logger = logging.getLogger('easypharma.reports')

import os
import csv
from io import BytesIO
from django.conf import settings
from django.template.loader import get_template
from django.http import HttpResponse, HttpResponseBadRequest


def link_callback(uri, rel):
    if uri.startswith(settings.STATIC_URL):
        path = os.path.join(settings.STATIC_ROOT, uri.replace(settings.STATIC_URL, ""))
        if not os.path.exists(path):
            for static_dir in getattr(settings, 'STATICFILES_DIRS', []):
                p = os.path.join(static_dir, uri.replace(settings.STATIC_URL, ""))
                if os.path.exists(p):
                    path = p
                    break
        return path
    elif uri.startswith(settings.MEDIA_URL):
        path = os.path.join(settings.MEDIA_ROOT, uri.replace(settings.MEDIA_URL, ""))
        return path
    return uri


def render_to_pdf(request, template_src, context_dict={}, filename="report.pdf"):
    context_dict = dict(context_dict)
    context_dict['is_pdf'] = True
    template = get_template(template_src)
    html_string = template.render(context_dict)

    try:
        from weasyprint import HTML
        html = HTML(string=html_string, base_url=request.build_absolute_uri('/'))
        pdf_data = html.write_pdf()
        response = HttpResponse(pdf_data, content_type='application/pdf')
        response['Content-Disposition'] = f'attachment; filename="{filename}"'
        return response
    except Exception as err:
        logger.warning('WeasyPrint import or generation failed: %s', err)
        # Fallback to browser print if WeasyPrint/GTK is missing
        fallback_html = html_string + f"<script>window.onload = function() {{ document.title = '{filename.replace('.pdf', '')}'; window.print(); }}</script>"
        return HttpResponse(fallback_html, content_type='text/html')


def export_sales_csv(request, sales, filename='sales_report.csv'):
    response = HttpResponse(content_type='text/csv')
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    writer = csv.writer(response)

    writer.writerow([
        'Invoice Number', 'Date', 'Customer/Patient', 'Sale Type',
        'Product', 'Schedule', 'Quantity', 'Unit Price', 'Tax Amount',
        'Item Total', 'Subtotal', 'Discount', 'Total', 'Payment Mode', 'Time'
    ])

    items = SaleItem.objects.filter(
        tenant=request.tenant,
        sale_invoice__in=sales
    ).select_related('sale_invoice', 'product', 'product__product_schedule').order_by('sale_invoice__created_at')

    for item in items:
        invoice = item.sale_invoice
        customer_name = invoice.patient_name or (invoice.customer.name if invoice.customer else 'N/A')
        writer.writerow([
            invoice.invoice_number,
            invoice.created_at.strftime('%Y-%m-%d'),
            customer_name,
            invoice.sale_type,
            item.product.product_name,
            item.product.product_schedule.schedule_name if item.product.product_schedule else '',
            item.quantity,
            float(item.sale_price),
            float(item.tax_amount or 0),
            float(item.total_amount),
            float(invoice.sub_total or 0),
            float(invoice.discount_amount or 0),
            float(invoice.total_amount or 0),
            invoice.payment_mode,
            invoice.created_at.strftime('%H:%M:%S'),
        ])

    return response


class StockReportView(LoginRequiredMixin,View):
    template_name = 'reports/stock_report.html'

    def get(self, request):
        is_pdf = request.GET.get('pdf') == '1'
        schedule_filter = request.GET.get('schedule_filter', '')
        filter_param = request.GET.get('filter', '')
        search_query = request.GET.get('search', '')
        batch_filter = request.GET.get('batch', '').strip()
        product_filter = request.GET.get('product_id', '').strip()
        if product_filter and not product_filter.isdecimal():
            return HttpResponseBadRequest('Invalid product filter.')
        product_filter = int(product_filter) if product_filter else None
        page_number = request.GET.get('page', 1)
        
        base_cache_key = _stock_report_cache_key(request.tenant.id)
        use_report_cache = _stock_report_cache_enabled()
        cache_version = cache.get(_stock_report_cache_version_key(request.tenant.id), '0') if use_report_cache else 'uncached'
        cache_key = f"{base_cache_key}:{cache_version}:{schedule_filter}:{filter_param}:{search_query}:{batch_filter}:{product_filter}:{page_number}"

        # ── Try cache first (skip for PDF to always get fresh data) ──
        if not is_pdf and use_report_cache:
            cached_ctx = cache.get(cache_key)
            if cached_ctx is not None:
                logger.debug('StockReportView cache HIT tenant=%s filter=%s search=%s', request.tenant.id, schedule_filter, search_query)
                return render(request, self.template_name, cached_ctx)

        logger.debug('StockReportView cache MISS tenant=%s filter=%s search=%s', request.tenant.id, schedule_filter, search_query)
        
        # Aggregate stock by product
        if filter_param == 'zero_stock':
            stocks = StockBatch.objects.filter(tenant=request.tenant, current_quantity=0).select_related('product', 'product__product_schedule')
        elif filter_param == 'all' or search_query:
            stocks = StockBatch.objects.filter(tenant=request.tenant).select_related('product', 'product__product_schedule')
        else:
            stocks = StockBatch.objects.filter(tenant=request.tenant, current_quantity__gt=0).select_related('product', 'product__product_schedule')
        
        if filter_param == 'near_expiry':
            expiry_limit = date.today() + timedelta(days=90)
            stocks = stocks.filter(
                expiry_date__lte=expiry_limit,
                expiry_date__gte=date.today().replace(day=1)
            ).order_by('expiry_date')
        elif schedule_filter == 'H1':
            stocks = stocks.filter(product__product_schedule__schedule_name__iexact='Schedule H1')

        if search_query:
            stocks = stocks.filter(Q(product__product_name__icontains=search_query) | Q(batch_number__icontains=search_query))
        if batch_filter:
            stocks = stocks.filter(batch_number=batch_filter)
        if product_filter:
            stocks = stocks.filter(product_id=product_filter)
            
        stocks = stocks.order_by('product__product_name', 'expiry_date')
            
        # Also group by product for a summary
        from django.db.models import ExpressionWrapper, DecimalField
        product_summary = StockBatch.objects.filter(tenant=request.tenant, current_quantity__gt=0).select_related('product', 'product__product_schedule')
        
        if schedule_filter == 'H1':
            product_summary = product_summary.filter(product__product_schedule__schedule_name__iexact='Schedule H1')
        if search_query:
            product_summary = product_summary.filter(Q(product__product_name__icontains=search_query) | Q(batch_number__icontains=search_query))
        if batch_filter:
            product_summary = product_summary.filter(batch_number=batch_filter)
        if product_filter:
            product_summary = product_summary.filter(product_id=product_filter)

        product_summary = product_summary.values(
            'product__product_name', 'product__product_packing', 'product__conversion_factor'
        ).annotate(
            total_stock=Sum('current_quantity'),
            total_value=Sum(
                ExpressionWrapper(
                    F('current_quantity') * (F('purchase_price') / F('product__conversion_factor')),
                    output_field=DecimalField(max_digits=12, decimal_places=2)
                )
            ),
            total_mrp_value=Sum(
                ExpressionWrapper(
                    F('current_quantity') * (F('mrp') / F('product__conversion_factor')),
                    output_field=DecimalField(max_digits=12, decimal_places=2)
                )
            )
        ).order_by('product__product_name')

        # Force evaluation before caching (QuerySets are lazy)
        summary_list = list(product_summary)
        
        # Add pagination
        from django.core.paginator import Paginator
        paginator = Paginator(stocks, 50)
        page_obj = paginator.get_page(page_number)
        
        stocks_list = list(page_obj.object_list)
        
        # Calculate stock value for each batch
        for s in stocks_list:
            cf = s.product.conversion_factor or 1
            s.purchase_rate_per_unit = float(s.purchase_price or 0) / cf
            s.mrp_rate_per_unit = float(s.mrp or 0) / cf
            s.stock_value = s.current_quantity * s.purchase_rate_per_unit
            s.mrp_stock_value = s.current_quantity * s.mrp_rate_per_unit

        total_value = sum(item['total_value'] or 0 for item in summary_list)
        total_mrp_value = sum(item['total_mrp_value'] or 0 for item in summary_list)
        
        is_csv = request.GET.get('csv') == '1'

        all_stocks = list(stocks)
        for stock in all_stocks:
            cf = stock.product.conversion_factor or 1
            stock.purchase_rate_per_unit = float(stock.purchase_price or 0) / cf
            stock.mrp_rate_per_unit = float(stock.mrp or 0) / cf
            
        if is_csv:
            response = HttpResponse(content_type='text/csv')
            response['Content-Disposition'] = 'attachment; filename="stock_report.csv"'
            writer = csv.writer(response)
            
            writer.writerow([
                'Medicine Name', 'Packing', 'Batch No.', 'Expiry', 
                'Current Stock (Units)', 'Purchase Rate (Unit)', 'MRP Rate (Unit)',
                'Status'
            ])
            
            # Export all matching stocks, not just the paginated page
            for stock in all_stocks:
                if stock.is_expired:
                    status = 'Expired - Not saleable in POS'
                else:
                    status = 'Low Stock' if stock.current_quantity <= stock.product.conversion_factor else 'Available'
                exp = stock.expiry_date.strftime('%m/%Y') if stock.expiry_date else ''
                
                writer.writerow([
                    stock.product.product_name,
                    stock.product.product_packing,
                    stock.batch_number,
                    exp,
                    stock.current_quantity,
                    f"{stock.purchase_rate_per_unit:.2f}",
                    f"{stock.mrp_rate_per_unit:.2f}",
                    status
                ])
                
            return response

        context = {
            'stocks': stocks_list if not is_pdf else all_stocks, # Render all in PDF with calculated values
            'page_obj': page_obj,
            'summary_count': len(summary_list),
            'total_value': total_value,
            'total_mrp_value': total_mrp_value,
            'schedule_filter': schedule_filter,
            'filter_param': filter_param,
            'search_query': search_query,
            'batch_filter': batch_filter,
            'product_filter': product_filter,
        }

        if not is_pdf and use_report_cache:
            cache.set(cache_key, context, STOCK_REPORT_CACHE_TIMEOUT)
        
        if is_pdf:
            return render_to_pdf(request, self.template_name, context, filename="stock_report.pdf")

        return render(request, self.template_name, context)


# ========== NEW REPORTS ==========

class DailySaleReportView(LoginRequiredMixin,View):
    """Daily Sale Report - Show sales data for a specific date"""
    template_name = 'reports/daily_sale_report.html'

    def get_report_context(self, request, date_obj, selected_schedule, selected_user_id='all'):
        sales = SaleInvoice.objects.filter(
            tenant=request.tenant,
            created_at__date=date_obj
        ).select_related('customer', 'user')

        if selected_schedule and selected_schedule.lower() != 'all':
            sales = sales.filter(items__product__product_schedule__schedule_name=selected_schedule).distinct()

        if selected_user_id and selected_user_id.lower() != 'all':
            sales = sales.filter(user_id=selected_user_id)

        sales_returns = SalesReturn.objects.filter(
            tenant=request.tenant,
            return_at__date=date_obj,
        )
        if selected_schedule and selected_schedule.lower() != 'all':
            sales_returns = sales_returns.filter(
                return_items__sale_item__product__product_schedule__schedule_name=selected_schedule
            ).distinct()

        if selected_user_id and selected_user_id.lower() != 'all':
            sales_returns = sales_returns.filter(sale_invoice__user_id=selected_user_id)

        daily_stats = sales.aggregate(
            total_sales=Count('id'),
            gross_total_amount=Sum('total_amount'),
            total_tax=Sum('tax_amount'),
            total_discount=Sum('discount_amount'),
            subtotal=Sum('sub_total')
        )
        total_return_amount = sales_returns.aggregate(total_return_amount=Sum('return_amount'))['total_return_amount'] or Decimal('0')
        daily_stats['gross_total_amount'] = daily_stats.get('gross_total_amount') or Decimal('0')
        daily_stats['total_return_amount'] = total_return_amount
        daily_stats['total_amount'] = daily_stats['gross_total_amount'] - total_return_amount

        counter_stats = sales.filter(sale_type='Counter').aggregate(
            count=Count('id'),
            amount=Sum('total_amount')
        )
        prescription_stats = sales.filter(sale_type='Prescription').aggregate(
            count=Count('id'),
            amount=Sum('total_amount')
        )

        payment_breakdown = sales.values('payment_mode').annotate(
            count=Count('id'),
            amount=Sum('total_amount')
        )

        top_products = SaleItem.objects.filter(
            tenant=request.tenant,
            sale_invoice__created_at__date=date_obj
        )
        if selected_schedule and selected_schedule.lower() != 'all':
            top_products = top_products.filter(product__product_schedule__schedule_name=selected_schedule)

        top_products = top_products.values('product__product_name').annotate(
            qty_sold=Sum('quantity'),
            total_revenue=Sum('total_amount')
        ).order_by('-total_revenue')[:10]

        report_schedules = ProductSchedule.objects.filter(Q(tenant=request.tenant) | Q(tenant__isnull=True)).order_by('schedule_name')

        doctor_commissions = {
            doctor['name'].casefold(): Decimal(str(doctor['doctor_commission'])) if doctor['doctor_commission'] else Decimal('0.00')
            for doctor in DoctorModel.objects.filter(tenant=request.tenant).values('name', 'doctor_commission')
        }

        bill_profit_data = {}
        sales_with_items = sales.prefetch_related(
            Prefetch('items', queryset=SaleItem.objects.select_related('product'))
        )
        for invoice in sales_with_items:
            bill_cost = Decimal('0')
            for item in invoice.items.all():
                batch_cost = Decimal('0')
                if item.batch_number:
                    batch = StockBatch.objects.filter(
                        tenant=request.tenant,
                        product=item.product,
                        batch_number=item.batch_number
                    ).first()
                    if batch and batch.purchase_price:
                        conv = Decimal(str(item.product.conversion_factor or 1))
                        unit_cost = Decimal(str(batch.purchase_price)) / conv
                        batch_cost = unit_cost * Decimal(str(item.quantity))
                bill_cost += batch_cost
            revenue = invoice.total_amount or Decimal('0')
            
            # Deduct doctor commission
            doc_name = (invoice.doctor_name or '').strip().casefold()
            pct = doctor_commissions.get(doc_name, Decimal('0.00'))
            comm = revenue * pct / Decimal('100')
            bill_cost += comm
            
            profit = revenue - bill_cost
            margin = round(float(profit / revenue * 100), 1) if revenue > 0 else 0.0
            bill_profit_data[invoice.pk] = {
                'cost': bill_cost,
                'profit': profit,
                'margin': margin,
            }

        total_daily_profit = sum(v['profit'] for v in bill_profit_data.values())
        total_daily_cost = sum(v['cost'] for v in bill_profit_data.values())
        total_daily_revenue = daily_stats.get('total_amount') or Decimal('0')
        total_daily_margin = round(
            float(total_daily_profit / total_daily_revenue * 100), 1
        ) if total_daily_revenue > 0 else 0.0

        sales_list = list(sales)
        payment_breakdown_list = list(payment_breakdown)
        top_products_list = list(top_products)
        report_schedules_list = list(report_schedules)

        from django.contrib.auth import get_user_model
        User = get_user_model()
        tenant_users = list(User.objects.filter(tenant=request.tenant, is_active=True).order_by('username'))

        user_sales_summary = []
        if selected_user_id == 'all':
            for u in tenant_users:
                u_sales = sales.filter(user=u)
                u_sales_stats = u_sales.aggregate(
                    count=Count('id'),
                    gross_sales=Sum('total_amount')
                )
                u_returns = sales_returns.filter(sale_invoice__user=u)
                u_returns_amount = u_returns.aggregate(total=Sum('return_amount'))['total'] or Decimal('0')
                
                gross_sales = u_sales_stats['gross_sales'] or Decimal('0')
                net_sales = gross_sales - u_returns_amount
                
                # Aggregate payment mode details
                u_payments = u_sales.values('payment_mode').annotate(amount=Sum('total_amount'))
                pay_modes = []
                for p in u_payments:
                    pay_modes.append(f"{p['payment_mode']}: ₹{float(p['amount'] or 0):.2f}")
                payment_summary = ", ".join(pay_modes) if pay_modes else "—"
                
                if u_sales_stats['count'] > 0 or u_returns_amount > 0:
                    user_sales_summary.append({
                        'username': u.username,
                        'role': u.get_user_type_display(),
                        'invoices_count': u_sales_stats['count'],
                        'gross_sales': gross_sales,
                        'returns_amount': u_returns_amount,
                        'net_sales': net_sales,
                        'payment_summary': payment_summary
                    })

        return {
            'date': date_obj,
            'sales': sales_list,
            'daily_stats': daily_stats,
            'counter_stats': counter_stats,
            'prescription_stats': prescription_stats,
            'payment_breakdown': payment_breakdown_list,
            'top_products': top_products_list,
            'report_schedules': report_schedules_list,
            'selected_schedule': selected_schedule,
            'bill_profit_data': bill_profit_data,
            'total_daily_profit': total_daily_profit,
            'total_daily_cost': total_daily_cost,
            'total_daily_margin': total_daily_margin,
            'users': tenant_users,
            'selected_user_id': selected_user_id,
            'user_sales_summary': user_sales_summary,
        }

    def get(self, request):
        selected_schedule = request.GET.get('schedule', 'all')
        selected_user_id = request.GET.get('user_id', 'all')
        date_str = request.GET.get('date', now().date())
        if isinstance(date_str, str):
            try:
                date_obj = datetime.strptime(date_str, '%Y-%m-%d').date()
            except ValueError:
                date_obj = now().date()
        else:
            date_obj = date_str

        is_csv = request.GET.get('csv') == '1'
        is_pdf = request.GET.get('pdf') == '1'
        cache_key = _daily_sale_cache_key(request.tenant.id, str(date_obj), selected_schedule, selected_user_id)

        if not is_csv and not is_pdf:
            cached_ctx = cache.get(cache_key)
            if cached_ctx is not None:
                logger.debug('DailySaleReportView cache HIT tenant=%s date=%s', request.tenant.id, date_obj)
                return render(request, self.template_name, cached_ctx)

        logger.debug('DailySaleReportView.get date=%s schedule=%s tenant=%s user=%s', date_obj, selected_schedule, request.tenant, request.user)
        context = self.get_report_context(request, date_obj, selected_schedule, selected_user_id)

        if is_csv:
            filename = f"daily_sale_report_{date_obj}.csv"
            return export_sales_csv(request, context['sales'], filename=filename)

        if is_pdf:
            return render_to_pdf(request, self.template_name, context, filename=f"daily_sale_report_{date_obj}.pdf")

        cache.set(cache_key, context, DAILY_SALE_CACHE_TIMEOUT)
        return render(request, self.template_name, context)


class HalfYearlySaleReportView(LoginRequiredMixin,View):
    """H1/H2 Sale Report - Show sales data for a half year (6 months)"""
    template_name = 'reports/half_yearly_report.html'

    def get(self, request):
        selected_schedule = request.GET.get('schedule', 'all')
        # Determine whether a custom date range is requested
        start_date_str = request.GET.get('start_date')
        end_date_str = request.GET.get('end_date')
        date_range_label = None

        start_date = None
        end_date = None
        if start_date_str and end_date_str:
            try:
                start_date = datetime.strptime(start_date_str, '%Y-%m-%d').date()
                end_date = datetime.strptime(end_date_str, '%Y-%m-%d').date()
                if start_date > end_date:
                    start_date, end_date = end_date, start_date
                date_range_label = f"{start_date.strftime('%d %b %Y')} - {end_date.strftime('%d %b %Y')}"
            except ValueError:
                start_date = None
                end_date = None

        half = request.GET.get('half', 'current')
        year = int(request.GET.get('year', now().year))

        today = now().date()
        current_month = today.month
        
        if start_date is None or end_date is None:
            if half == 'H1' or (half == 'current' and current_month <= 6):
                start_month = 1
                end_month = 6
                half_label = f"H1 {year} (Jan - Jun)"
            else:
                start_month = 7
                end_month = 12
                half_label = f"H2 {year} (Jul - Dec)"

            start_date = datetime(year, start_month, 1).date()
            last_day = datetime(year, end_month, 1).replace(day=28) + timedelta(days=4)
            last_day = last_day.replace(day=1) - timedelta(days=1)
            computed_end = last_day.date()

            # ── If the computed period extends into the future, cap end_date at today ──
            end_date = min(computed_end, today)
            half_label = f"{half_label} (as on {today.strftime('%d %b %Y')})" if end_date < computed_end else half_label
        else:
            half_label = date_range_label

        logger.debug('HalfYearlySaleReportView.get start_date=%s end_date=%s schedule=%s tenant=%s user=%s', start_date, end_date, selected_schedule, request.tenant, request.user)

        sales = SaleInvoice.objects.filter(
            tenant=request.tenant,
            created_at__date__gte=start_date,
            created_at__date__lte=end_date
        )
        if selected_schedule and selected_schedule.lower() != 'all':
            sales = sales.filter(items__product__product_schedule__schedule_name=selected_schedule).distinct()

        monthly_data = []
        current_month_date = datetime(start_date.year, start_date.month, 1).date()
        while current_month_date <= end_date:
            month_sales = sales.filter(
                created_at__year=current_month_date.year,
                created_at__month=current_month_date.month
            )
            month_name = current_month_date.strftime('%B')

            stats = month_sales.aggregate(
                total=Sum('total_amount'),
                count=Count('id'),
                tax=Sum('tax_amount'),
                discount=Sum('discount_amount')
            )

            avg_sale = stats['total'] / stats['count'] if stats['count'] and stats['count'] > 0 else Decimal('0')
            monthly_data.append({
                'month': month_name,
                'month_num': current_month_date.month,
                'sales_count': stats['count'] or 0,
                'total': stats['total'] or Decimal('0'),
                'tax': stats['tax'] or Decimal('0'),
                'discount': stats['discount'] or Decimal('0'),
                'avg_sale': avg_sale,
            })
            next_month = current_month_date.replace(day=28) + timedelta(days=4)
            current_month_date = next_month.replace(day=1)

        # Half year totals
        h_stats = sales.aggregate(
            total_sales=Count('id'),
            total_amount=Sum('total_amount'),
            total_tax=Sum('tax_amount'),
            total_discount=Sum('discount_amount'),
            subtotal=Sum('sub_total')
        )
        
        # Add average per transaction
        if h_stats['total_sales'] and h_stats['total_sales'] > 0:
            h_stats['avg_amount'] = h_stats['total_amount'] / h_stats['total_sales']
        else:
            h_stats['avg_amount'] = Decimal('0')

        # Top customers
        top_customers = sales.values('customer__name').annotate(
            purchases=Count('id'),
            amount=Sum('total_amount')
        ).order_by('-amount')[:10]
        
        # Add average per purchase
        for customer in top_customers:
            customer['avg_amount'] = customer['amount'] / customer['purchases'] if customer['purchases'] > 0 else 0

        # Sale details for each matching invoice (useful for patient/date-level review)
        sale_details = sales.select_related('customer').prefetch_related(
                        Prefetch(
                            'items',
                            queryset=SaleItem.objects.select_related(
                                'product',
                                'product__product_schedule'
                            )
                        )
                    ).order_by('-created_at')
        

        # Product-level summary for selected schedule / half-year period
        product_summary = SaleItem.objects.filter(
            tenant=request.tenant,
            sale_invoice__in=sales
        ).values(
            'product__product_name',
            'product__product_schedule__schedule_name'
        ).annotate(
            quantity_sold=Sum('quantity'),
            revenue=Sum('total_amount')
        ).order_by('-quantity_sold')
        
        report_schedules = ProductSchedule.objects.filter(Q(tenant=request.tenant) | Q(tenant__isnull=True)).order_by('schedule_name')
        
        context = {
            'half_label': half_label,
            'half': half,
            'year': year,
            'start_date': start_date,
            'end_date': end_date,
            'monthly_data': monthly_data,
            'h_stats': h_stats,
            'top_customers': top_customers,
            'sale_details': sale_details,
            'product_summary': product_summary,
            'report_schedules': report_schedules,
            'selected_schedule': selected_schedule,
        }
        if request.GET.get('csv') == '1':
            filename_suffix = selected_schedule if selected_schedule != 'all' else 'all'
            filename = f"half_yearly_sale_report_{filename_suffix}_{start_date}_{end_date}.csv"
            return export_sales_csv(request, sales, filename=filename)

        if request.GET.get('pdf') == '1':
            fn = f"sale_report_{selected_schedule}.pdf" if selected_schedule != 'all' else "sale_report.pdf"
            return render_to_pdf(request, self.template_name, context, filename=fn)

        return render(request, self.template_name, context)


class ProfitReportView(LoginRequiredMixin,View):
    """Profit Report - Date-wise profit analysis"""
    template_name = 'reports/profit_report.html'

    def get(self, request):
        # Get date range from request
        start_date_str = request.GET.get('start_date')
        end_date_str = request.GET.get('end_date')

        # Default to last 30 days
        end_date = now().date()
        start_date = end_date - timedelta(days=30)

        if start_date_str:
            try:
                start_date = datetime.strptime(start_date_str, '%Y-%m-%d').date()
            except ValueError:
                pass

        if end_date_str:
            try:
                end_date = datetime.strptime(end_date_str, '%Y-%m-%d').date()
            except ValueError:
                pass

        # Sales in period
        sales = SaleInvoice.objects.filter(
            tenant=request.tenant,
            created_at__date__gte=start_date,
            created_at__date__lte=end_date
        )

        # Cost of goods sold and profit based on MRP minus purchase price
        sale_items = SaleItem.objects.filter(
            tenant=request.tenant,
            sale_invoice__created_at__date__gte=start_date,
            sale_invoice__created_at__date__lte=end_date
        ).select_related('sale_invoice', 'product')

        doctor_commissions = {
            doctor['name'].casefold(): Decimal(str(doctor['doctor_commission'])) if doctor['doctor_commission'] else Decimal('0.00')
            for doctor in DoctorModel.objects.filter(tenant=request.tenant).values('name', 'doctor_commission')
        }

        from easypharma.models.general_setup import GeneralSetup
        setup = GeneralSetup.objects.filter(tenant=request.tenant).only('sale_type').first()
        sale_type = setup.sale_type if setup else 'unit'

        # Prefetch stock batches in bulk to avoid N+1 queries
        sale_items_list = list(sale_items)
        prod_ids = {item.product_id for item in sale_items_list if item.product_id}
        batch_nos = {item.batch_number for item in sale_items_list if item.batch_number}
        batch_map = {}
        if prod_ids and batch_nos:
            for b in StockBatch.objects.filter(
                tenant=request.tenant,
                product_id__in=prod_ids,
                batch_number__in=batch_nos
            ):
                batch_map[(b.product_id, b.batch_number)] = b

        cost_by_date = {}
        profit_by_date = {}
        below_cost_items_by_date = {}
        below_cost_bills_by_date = {}
        below_cost_loss_by_date = {}
        below_cost_sales = []
        below_cost_bill_ids = set()

        for item in sale_items_list:
            sale_date = item.sale_invoice.created_at.date()
            batch_cost = Decimal('0')
            if item.batch_number:
                batch = batch_map.get((item.product_id, item.batch_number))
                if batch and batch.purchase_price is not None:
                    batch_cost = Decimal(str(batch.purchase_price))

            conv_factor = Decimal(str(item.product.conversion_factor or 1))
            unit_cost = batch_cost if sale_type == 'strip' else (batch_cost / conv_factor)
            qty = Decimal(str(item.quantity or 0))
            item_cost = unit_cost * qty
            
            # Deduct commission per item proportional to total_amount
            doc_name = (item.sale_invoice.doctor_name or '').strip().casefold()
            pct = doctor_commissions.get(doc_name, Decimal('0.00'))
            sale_value = item.total_amount or Decimal('0')
            comm = sale_value * pct / Decimal('100')
            
            item_cost += comm
            
            cost_by_date[sale_date] = cost_by_date.get(sale_date, Decimal('0')) + item_cost
            profit_by_date[sale_date] = (
                            profit_by_date.get(sale_date, Decimal('0'))
                            + (sale_value - item_cost)
                        )

            # Detect below-purchase-rate sale mistake (effective rate after discount < purchase rate)
            effective_sale_rate = (sale_value / qty) if qty > 0 else Decimal('0')
            if unit_cost > Decimal('0') and effective_sale_rate < unit_cost - Decimal('0.01'):
                item_loss = (unit_cost - effective_sale_rate) * qty
                below_cost_items_by_date[sale_date] = below_cost_items_by_date.get(sale_date, 0) + 1
                below_cost_bills_by_date.setdefault(sale_date, set()).add(item.sale_invoice_id)
                below_cost_loss_by_date[sale_date] = below_cost_loss_by_date.get(sale_date, Decimal('0')) + item_loss
                below_cost_bill_ids.add(item.sale_invoice_id)
                below_cost_sales.append({
                    'date': sale_date,
                    'invoice_number': item.sale_invoice.invoice_number,
                    'customer': item.sale_invoice.patient_name or (
                        item.sale_invoice.customer.name if item.sale_invoice.customer else 'Walk-in'
                    ),
                    'product_name': item.product.product_name,
                    'batch_number': item.batch_number or '—',
                    'quantity': item.quantity,
                    'purchase_rate': unit_cost.quantize(Decimal('0.01')),
                    'sale_rate': effective_sale_rate.quantize(Decimal('0.01')),
                    'loss_amount': item_loss.quantize(Decimal('0.01')),
                })

        below_cost_sales.sort(key=lambda x: (x['date'], x['invoice_number']), reverse=True)

        # Daily profit data
        daily_profit = []
        current_date = start_date
        while current_date <= end_date:
            day_sales = sales.filter(created_at__date=current_date).aggregate(
                total=Sum('total_amount'),
                subtotal=Sum('sub_total')
            )

            revenue = day_sales['total'] or Decimal('0')
            cost = cost_by_date.get(current_date, Decimal('0'))
            profit = profit_by_date.get(current_date, Decimal('0'))

            daily_profit.append({
                'date': current_date,
                'revenue': revenue,
                'cost': cost,
                'profit': profit,
                'tax': (day_sales['total'] or Decimal('0')) - (day_sales['subtotal'] or Decimal('0')),
                'below_cost_items': below_cost_items_by_date.get(current_date, 0),
                'below_cost_bills': len(below_cost_bills_by_date.get(current_date, set())),
                'below_cost_loss': below_cost_loss_by_date.get(current_date, Decimal('0')).quantize(Decimal('0.01')),
            })

            current_date += timedelta(days=1)

        # Summary stats
        total_revenue = sum(d['revenue'] for d in daily_profit)
        total_cost = sum(d['cost'] for d in daily_profit)
        total_profit = sum(d['profit'] for d in daily_profit)
        profit_margin = ((total_profit / total_revenue) * 100 if total_revenue > 0 else 0)
        total_below_cost_items = len(below_cost_sales)
        total_below_cost_bills = len(below_cost_bill_ids)
        total_below_cost_loss = sum((s['loss_amount'] for s in below_cost_sales), Decimal('0.00'))

        context = {
            'start_date': start_date,
            'end_date': end_date,
            'daily_profit': daily_profit,
            'total_revenue': total_revenue,
            'total_cost': total_cost,
            'total_profit': total_profit,
            'profit_margin': round(profit_margin, 2),
            'below_cost_sales': below_cost_sales,
            'total_below_cost_items': total_below_cost_items,
            'total_below_cost_bills': total_below_cost_bills,
            'total_below_cost_loss': total_below_cost_loss,
        }
        if request.GET.get('pdf') == '1':
            return render_to_pdf(self.template_name, context, filename="profit_report.pdf")

        return render(request, self.template_name, context)


class GSTReportView(LoginRequiredMixin,View):
    """GST Report - GST as per Indian GST Law"""
    template_name = 'reports/gst_report.html'

    def get(self, request):
        # Get month and year from request or use current
        month = int(request.GET.get('month', now().month))
        year = int(request.GET.get('year', now().year))

        # Get sales for the month
        sales = SaleInvoice.objects.filter(
            tenant=request.tenant,
            created_at__year=year,
            created_at__month=month
        ).prefetch_related('items')

        # Get purchases for the month
        purchases = PurchaseInvoice.objects.filter(
            tenant=request.tenant,
            created_at__year=year,
            created_at__month=month
        ).prefetch_related('items')

        # Calculate GST data
        sale_items = SaleItem.objects.filter(
            tenant=request.tenant,
            sale_invoice__created_at__year=year,
            sale_invoice__created_at__month=month
        )

        purchase_items = PurchaseItem.objects.filter(
            tenant=request.tenant,
            purchase_invoice__created_at__year=year,
            purchase_invoice__created_at__month=month
        )

        # Group by GST rate
        sales_by_gst = sale_items.values('tax_percentage').annotate(
                        taxable_value=Sum(
                            ExpressionWrapper(
                                F('quantity') * F('unit_price'),
                                output_field=DecimalField(max_digits=12, decimal_places=2)
                            )
                        ),
                        tax_amount=Sum(
                            ExpressionWrapper(
                                (F('quantity') * F('unit_price') * F('tax_percentage')) / 100,
                                output_field=DecimalField(max_digits=12, decimal_places=2)
                            )
                        ),
                        total=Sum('total_amount')
                    ).order_by('tax_percentage')

        # Summary
        total_sales_value = sale_items.aggregate(
            total=Sum(
                ExpressionWrapper(
                    F('quantity') * F('unit_price'),
                    output_field=DecimalField(max_digits=12, decimal_places=2)
                )
            )
        )['total'] or Decimal('0')

        total_sales_gst = sale_items.aggregate(
                            total=Sum(
                                ExpressionWrapper(
                                    (F('quantity') * F('unit_price') * F('tax_percentage')) / 100,
                                    output_field=DecimalField(max_digits=12, decimal_places=2)
                                )
                            )
                        )['total'] or Decimal('0')

        total_purchase_value = purchase_items.aggregate(
            total=Sum(
                ExpressionWrapper(
                    F('quantity') * F('purchase_price'),
                    output_field=DecimalField(max_digits=12, decimal_places=2)
                )
            )
        )['total'] or Decimal('0')

        purchases_by_gst = purchase_items.values('tax_percentage').annotate(
                            taxable_value=Sum(
                                ExpressionWrapper(
                                    F('quantity') * F('purchase_price'),
                                    output_field=DecimalField(max_digits=12, decimal_places=2)
                                )
                            ),
                            tax_amount=Sum(
                                ExpressionWrapper(
                                    (F('quantity') * F('purchase_price') * F('tax_percentage')) / 100,
                                    output_field=DecimalField(max_digits=12, decimal_places=2)
                                )
                            ),
                            total=Sum('total_amount')
                        ).order_by('tax_percentage')

        total_purchase_gst = purchase_items.aggregate(
                            total=Sum(
                                ExpressionWrapper(
                                    (F('quantity') * F('purchase_price') * F('tax_percentage')) / 100,
                                    output_field=DecimalField(max_digits=12, decimal_places=2)
                                )
                            )
                        )['total'] or Decimal('0')

        # GST Liability (Outward GST - Inward GST)
        gst_liability = total_sales_gst - total_purchase_gst

        # GST return filing info
        month_name = datetime(year, month, 1).strftime('%B %Y')

        context = {
            'month': month,
            'year': year,
            'month_name': month_name,
            'sales_by_gst': sales_by_gst,
            'purchases_by_gst': purchases_by_gst,
            'total_sales_value': total_sales_value,
            'total_sales_gst': total_sales_gst,
            'total_purchase_value': total_purchase_value,
            'total_purchase_gst': total_purchase_gst,
            'gst_liability': gst_liability,
            'pharmacy_gst': request.tenant.gst_number or 'N/A',
        }
        if request.GET.get('pdf') == '1':
            return render_to_pdf(self.template_name, context, filename=f"gst_report_{month}_{year}.pdf")

        return render(request, self.template_name, context)


# ── Cache helpers ──────────────────────────────────────────────
PRODUCT_HISTORY_CACHE_TIMEOUT = 120  # seconds (tune as needed)
STOCK_REPORT_CACHE_TIMEOUT   = 300  # 5 minutes
DAILY_SALE_CACHE_TIMEOUT     = 300  # 5 minutes


def _product_history_cache_key(tenant_id, product_id):
    return f"product_history:{tenant_id}:{product_id}"


def _stock_report_cache_key(tenant_id):
    return f"stock_report:{tenant_id}"


def _stock_report_cache_version_key(tenant_id):
    return f"{_stock_report_cache_key(tenant_id)}:version"


def _stock_report_cache_enabled():
    backend = settings.CACHES.get('default', {}).get('BACKEND', '')
    return not backend.endswith('LocMemCache')


def _daily_sale_cache_key(tenant_id, date_str, schedule, user_id='all'):
    return f"daily_sale:{tenant_id}:{date_str}:{schedule}:{user_id}"


def invalidate_stock_cache(tenant_id):
    """Call after any purchase is saved or stock is modified."""
    cache.set(_stock_report_cache_version_key(tenant_id), uuid.uuid4().hex, timeout=None)
    from easypharma.dashboard_cache import invalidate_dashboard_context
    invalidate_dashboard_context(tenant_id)


def invalidate_daily_sale_cache(tenant_id, date_str=None):
    """Call after any sale or sales return is saved or deleted."""
    from django.utils.timezone import now as _now
    if date_str is None:
        date_str = str(_now().date())
    # Invalidate all known schedule variants so filtered daily report caches clear.
    schedule_keys = {'all', 'H', 'H1', 'X', 'OTC'}
    try:
        schedule_keys.update(
            ProductSchedule.objects.filter(Q(tenant_id=tenant_id) | Q(tenant__isnull=True))
            .values_list('schedule_name', flat=True)
        )
    except Exception:
        pass
    for sched in schedule_keys:
        cache.delete(_daily_sale_cache_key(tenant_id, date_str, sched))


def invalidate_product_history_cache(tenant_id, product_id):
    """
    Call this whenever a PurchaseItem / SaleItem / StockBatch is
    created, updated or deleted for this product, so the cached
    history doesn't go stale.
    """
    cache.delete(_product_history_cache_key(tenant_id, product_id))


class ProductHistoryView(LoginRequiredMixin,View):
    template_name = 'reports/product_history.html'

    def get(self, request):
        product_id = request.GET.get('product_id')
        if not product_id:
            return render(request, self.template_name)

        is_ajax = (
            request.headers.get('x-requested-with') == 'XMLHttpRequest'
            or request.GET.get('ajax') == '1'
        )
        is_pdf = request.GET.get('pdf') == '1'

        cache_key = _product_history_cache_key(request.tenant.id, product_id)

        # ── Try cache first (only for the AJAX/JSON path, not PDF) ──
        if is_ajax and not is_pdf:
            cached_data = cache.get(cache_key)
            if cached_data is not None:
                return JsonResponse(cached_data)

        try:
            product = Products.objects.get(id=product_id, tenant=request.tenant)
        except Products.DoesNotExist:
            if is_ajax:
                return JsonResponse({'error': 'Product not found'}, status=404)
            messages.error(request, 'Product not found.')
            return redirect('product_history')

        # Purchases:
        purchases = PurchaseItem.objects.filter(
            product=product,
            tenant=request.tenant
        ).select_related('purchase_invoice', 'purchase_invoice__supplier').order_by('-purchase_invoice__purchase_date')

        purchase_list = []
        total_purchased_qty = 0
        total_free_qty = 0
        total_purchase_val = Decimal('0')
        for item in purchases:
            total_purchased_qty += item.quantity + (item.free_quantity or 0)
            total_free_qty += item.free_quantity or 0
            total_purchase_val += Decimal(str(item.quantity)) * Decimal(str(item.purchase_price))
            purchase_list.append({
                'date': item.purchase_invoice.purchase_date.strftime('%Y-%m-%d'),
                'invoice_number': item.purchase_invoice.invoice_number,
                'supplier_name': item.purchase_invoice.supplier.name if item.purchase_invoice.supplier else '—',
                'batch_number': item.batch_number,
                'expiry_date': item.expiry_date.strftime('%m/%Y') if item.expiry_date else '—',
                'quantity': item.quantity,
                'free_quantity': item.free_quantity or 0,
                'mrp': float(item.mrp) if item.mrp is not None else None,
                'purchase_price': float(item.purchase_price),
                'total': float(Decimal(str(item.quantity)) * Decimal(str(item.purchase_price)))
            })

        # Opening Stocks:
        from easypharma.models.purchase_invoice import OpeningStockItem
        opening_stocks = OpeningStockItem.objects.filter(
            product=product,
            tenant=request.tenant
        ).select_related('opening_stock').order_by('-opening_stock__opening_stock_date')

        for item in opening_stocks:
            qty = item.quantity
            total_purchased_qty += qty
            total_purchase_val += Decimal(str(qty)) * Decimal(str(item.purchase_price))
            purchase_list.append({
                'date': item.opening_stock.opening_stock_date.strftime('%Y-%m-%d') if item.opening_stock.opening_stock_date else '—',
                'invoice_number': item.opening_stock.voucher_number or '—',
                'supplier_name': 'Opening Stock',
                'batch_number': item.batch_number,
                'expiry_date': item.expiry_date.strftime('%m/%Y') if item.expiry_date else '—',
                'quantity': qty,
                'free_quantity': 0,
                'mrp': float(item.mrp) if item.mrp is not None else None,
                'purchase_price': float(item.purchase_price),
                'total': float(Decimal(str(qty)) * Decimal(str(item.purchase_price)))
            })

        # Sort combined list by date descending
        purchase_list.sort(key=lambda x: x['date'], reverse=True)

        # Sales:
        sales = SaleItem.objects.filter(
            product=product,
            tenant=request.tenant
        ).select_related('sale_invoice').order_by('-sale_invoice__created_at')

        sale_list = []
        total_sold_qty = 0
        total_sales_val = Decimal('0')
        for item in sales:
            total_sold_qty += item.quantity
            total_sales_val += Decimal(str(item.total_amount))
            sale_list.append({
                'date': item.sale_invoice.created_at.strftime('%Y-%m-%d %H:%M'),
                'invoice_number': item.sale_invoice.invoice_number,
                'patient_name': item.sale_invoice.patient_name or 'Walk-in',
                'batch_number': item.batch_number,
                'quantity': item.quantity,
                'unit_price': float(item.unit_price),
                'total': float(item.total_amount)
            })

        # Stocks:
        stocks = StockBatch.objects.filter(
            product=product,
            tenant=request.tenant
        ).order_by('expiry_date')

        stock_list = []
        current_stock = 0
        for b in stocks:
            current_stock += b.current_quantity
            stock_list.append({
                'batch_number': b.batch_number,
                'expiry_date': b.expiry_date.strftime('%m/%Y') if b.expiry_date else '—',
                'stock': b.current_quantity,
                'purchase_price': float(b.purchase_price) if b.purchase_price else 0.0,
                'sale_price': float(b.sale_price) if b.sale_price else 0.0,
                'mrp': float(b.mrp) if b.mrp else 0.0
            })

        avg_purchase_price = float(total_purchase_val / total_purchased_qty) if total_purchased_qty > 0 else 0.0
        avg_sale_price = float(total_sales_val / total_sold_qty) if total_sold_qty > 0 else 0.0

        data = {
            'product_name': product.product_name,
            'packing': product.product_packing or '—',
            'conversion_factor': product.conversion_factor,
            'total_purchased': total_purchased_qty,
            'total_free': total_free_qty,
            'total_sold': total_sold_qty,
            'current_stock': current_stock,
            'avg_purchase_price': round(avg_purchase_price, 2),
            'avg_sale_price': round(avg_sale_price, 2),
            'purchases': purchase_list,
            'sales': sale_list,
            'stocks': stock_list
        }

        if is_ajax:
            if not is_pdf:
                cache.set(cache_key, data, PRODUCT_HISTORY_CACHE_TIMEOUT)
            return JsonResponse(data)

        context = {
            'product': product,
            'data': data
        }

        if is_pdf:
            return render_to_pdf(self.template_name, context, filename=f"product_history_{product.product_name}.pdf")

        return render(request, self.template_name, context)


# ========== SCHEDULE H & NARCOTIC DRUG REGISTER ==========

class ScheduleHReportView(LoginRequiredMixin,View):
    """
    Schedule H / H1 Drug Register — lists all sales of Schedule H/H1 drugs
    in a format suitable for statutory drug register submission.
    """
    template_name = 'reports/schedule_h_report.html'

    def get(self, request):
        schedule_type = request.GET.get('schedule_type', 'Schedule H')
        start_date_str = request.GET.get('start_date')
        end_date_str = request.GET.get('end_date')

        if start_date_str:
            try:
                start_date = datetime.strptime(start_date_str, '%Y-%m-%d').date()
            except ValueError:
                start_date = now().date().replace(day=1)
        else:
            start_date = now().date().replace(day=1)

        if end_date_str:
            try:
                end_date = datetime.strptime(end_date_str, '%Y-%m-%d').date()
            except ValueError:
                end_date = now().date()
        else:
            end_date = now().date()

        logger.debug('ScheduleHReportView.get schedule=%s start=%s end=%s tenant=%s', schedule_type, start_date, end_date, request.tenant)

        # Get sale items for the selected schedule in the date range
        sale_items = SaleItem.objects.filter(
            tenant=request.tenant,
            product__product_schedule__schedule_name=schedule_type,
            sale_invoice__created_at__date__gte=start_date,
            sale_invoice__created_at__date__lte=end_date,
        ).select_related(
            'product',
            'product__product_schedule',
            'sale_invoice',
            'sale_invoice__customer',
        ).order_by('sale_invoice__created_at')

        # Build register rows
        register_rows = []
        serial = 1
        for item in sale_items:
            inv = item.sale_invoice
            register_rows.append({
                'sr': serial,
                'date': inv.created_at.strftime('%d/%m/%Y'),
                'invoice_no': inv.invoice_number,
                'patient_name': inv.patient_name or (inv.customer.name if inv.customer else 'Walk-in'),
                'patient_address': inv.patient_address or '—',
                'patient_phone': inv.patient_phone or '—',
                'doctor_name': inv.doctor_name or '—',
                'product_name': item.product.product_name,
                'packing': item.product.product_packing or '—',
                'batch_number': item.batch_number or '—',
                'expiry_date': item.expiry_date.strftime('%m/%Y') if item.expiry_date else '—',
                'quantity': item.quantity,
                'unit_price': float(item.unit_price),
                'total': float(item.total_amount),
                'payment_mode': inv.payment_mode,
                'sale_type': inv.sale_type,
            })
            serial += 1

        # Summary stats
        total_qty = sum(r['quantity'] for r in register_rows)
        total_value = sum(r['total'] for r in register_rows)

        # Available schedule types for filter
        schedule_choices = ProductSchedule.objects.filter(
            Q(tenant=request.tenant) | Q(tenant__isnull=True)
        ).order_by('schedule_name')

        context = {
            'schedule_type': schedule_type,
            'start_date': start_date,
            'end_date': end_date,
            'register_rows': register_rows,
            'total_qty': total_qty,
            'total_value': total_value,
            'schedule_choices': schedule_choices,
            'pharmacy': request.tenant,
        }

        if request.GET.get('pdf') == '1':
            fn = f"schedule_h_register_{schedule_type.replace(' ', '_')}_{start_date}_{end_date}.pdf"
            return render_to_pdf(request, 'reports/schedule_h_report_pdf.html', context, filename=fn)

        return render(request, self.template_name, context)


class DailyH1SaleReportView(LoginRequiredMixin,View):
    """
    Daily Schedule H1 Drug Sale Report - explicitly shows ONLY today's H1 sales
    with batch numbers, no date filters or dropdowns needed.
    """
    template_name = 'reports/daily_h1_sale_report.html'

    def get(self, request):
        today = now().date()
        
        start_date_str = request.GET.get('start_date')
        end_date_str = request.GET.get('end_date')

        if start_date_str:
            try:
                start_date = datetime.strptime(start_date_str, '%Y-%m-%d').date()
            except ValueError:
                start_date = today
        else:
            start_date = today

        if end_date_str:
            try:
                end_date = datetime.strptime(end_date_str, '%Y-%m-%d').date()
            except ValueError:
                end_date = today
        else:
            end_date = today

        logger.debug('DailyH1SaleReportView.get start=%s end=%s tenant=%s', start_date, end_date, request.tenant)

        # Get sale items for H1 schedule in date range
        sale_items = SaleItem.objects.filter(
            tenant=request.tenant,
            product__product_schedule__schedule_name__icontains='H1',
            sale_invoice__created_at__date__gte=start_date,
            sale_invoice__created_at__date__lte=end_date,
        ).select_related(
            'product',
            'product__product_schedule',
            'sale_invoice',
            'sale_invoice__customer',
        ).order_by('sale_invoice__created_at')

        # Build register rows
        register_rows = []
        serial = 1
        for item in sale_items:
            inv = item.sale_invoice
            register_rows.append({
                'sr': serial,
                'date': inv.created_at.strftime('%d/%m/%Y'),
                'invoice_no': inv.invoice_number,
                'patient_name': inv.patient_name or (inv.customer.name if inv.customer else 'Walk-in'),
                'patient_address': inv.patient_address or '-',
                'patient_phone': inv.patient_phone or '-',
                'doctor_name': inv.doctor_name or '-',
                'product_name': item.product.product_name,
                'packing': item.product.product_packing or '-',
                'batch_number': item.batch_number or '-',
                'expiry_date': item.expiry_date.strftime('%m/%Y') if item.expiry_date else '-',
                'quantity': item.quantity,
                'unit_price': float(item.unit_price),
                'total': float(item.total_amount),
                'payment_mode': inv.payment_mode,
                'sale_type': inv.sale_type,
            })
            serial += 1

        total_qty = sum(r['quantity'] for r in register_rows)
        total_value = sum(r['total'] for r in register_rows)

        context = {
            'today': today,
            'start_date': start_date,
            'end_date': end_date,
            'schedule_type': 'H1',
            'register_rows': register_rows,
            'total_qty': total_qty,
            'total_value': total_value,
            'pharmacy': request.tenant,
        }

        if request.GET.get('pdf') == '1':
            fn = f"h1_sale_{start_date}_{end_date}.pdf"
            return render_to_pdf(request, 'reports/daily_h1_sale_report_pdf.html', context, filename=fn)

        return render(request, self.template_name, context)


class ScheduleH1PurchaseReportView(LoginRequiredMixin, View):
    """
    Schedule H1 Purchase Report — lists all purchases of Schedule H1 drugs
    as required for statutory records.
    """
    template_name = 'reports/schedule_h1_purchase_report.html'

    def get(self, request):
        start_date_str = request.GET.get('start_date')
        end_date_str = request.GET.get('end_date')

        if start_date_str:
            try:
                start_date = datetime.strptime(start_date_str, '%Y-%m-%d').date()
            except ValueError:
                start_date = now().date().replace(day=1)
        else:
            start_date = now().date().replace(day=1)

        if end_date_str:
            try:
                end_date = datetime.strptime(end_date_str, '%Y-%m-%d').date()
            except ValueError:
                end_date = now().date()
        else:
            end_date = now().date()

        # Get purchase items for Schedule H1 in the date range
        purchase_items = PurchaseItem.objects.filter(
            tenant=request.tenant,
            product__product_schedule__schedule_name__iexact='Schedule H1',
            purchase_invoice__purchase_date__gte=start_date,
            purchase_invoice__purchase_date__lte=end_date,
        ).select_related(
            'product',
            'product__product_schedule',
            'purchase_invoice',
            'purchase_invoice__supplier',
        ).order_by('purchase_invoice__purchase_date')

        # Build register rows
        register_rows = []
        serial = 1
        for item in purchase_items:
            inv = item.purchase_invoice
            register_rows.append({
                'sr': serial,
                'date': inv.purchase_date.strftime('%d/%m/%Y') if inv.purchase_date else '—',
                'supplier_name': inv.supplier.name if inv.supplier else '—',
                'supplier_dl': inv.supplier.dl_number if inv.supplier and hasattr(inv.supplier, 'dl_number') else '—',
                'inv_no': inv.invoice_number,
                'product_name': item.product.product_name,
                'batch_number': item.batch_number or '—',
                'expiry_date': item.expiry_date.strftime('%m/%Y') if item.expiry_date else '—',
                'quantity': item.quantity,
                'unit_price': float(item.purchase_price),
                'total': float(item.total_amount),
            })
            serial += 1

        # Summary stats
        total_qty = sum(r['quantity'] for r in register_rows)
        total_value = sum(r['total'] for r in register_rows)

        context = {
            'start_date': start_date,
            'end_date': end_date,
            'register_rows': register_rows,
            'total_qty': total_qty,
            'total_value': total_value,
            'pharmacy': request.tenant,
        }

        if request.GET.get('pdf') == '1':
            fn = f"schedule_h1_purchase_register_{start_date}_{end_date}.pdf"
            return render_to_pdf(request, 'reports/schedule_h1_purchase_report_pdf.html', context, filename=fn)

        return render(request, self.template_name, context)


class NarcoticDrugReportView(LoginRequiredMixin,View):
    """
    Narcotic Drug Register — purchase & sale register for narcotic drugs
    (as required under NDPS Act).
    """
    template_name = 'reports/narcotic_drug_report.html'

    def get(self, request):
        start_date_str = request.GET.get('start_date')
        end_date_str = request.GET.get('end_date')

        if start_date_str:
            try:
                start_date = datetime.strptime(start_date_str, '%Y-%m-%d').date()
            except ValueError:
                start_date = now().date().replace(day=1)
        else:
            start_date = now().date().replace(day=1)

        if end_date_str:
            try:
                end_date = datetime.strptime(end_date_str, '%Y-%m-%d').date()
            except ValueError:
                end_date = now().date()
        else:
            end_date = now().date()

        logger.debug('NarcoticDrugReportView.get start=%s end=%s tenant=%s', start_date, end_date, request.tenant)

        NARCOTIC_SCHEDULES = ['Narcotic', 'Schedule X', 'NDPS']

        # Purchase register
        purchase_items = PurchaseItem.objects.filter(
            tenant=request.tenant,
            product__product_schedule__schedule_name__in=NARCOTIC_SCHEDULES,
            purchase_invoice__purchase_date__gte=start_date,
            purchase_invoice__purchase_date__lte=end_date,
        ).select_related(
            'product',
            'product__product_schedule',
            'purchase_invoice',
            'purchase_invoice__supplier',
        ).order_by('purchase_invoice__purchase_date')

        purchase_rows = []
        p_serial = 1
        for item in purchase_items:
            inv = item.purchase_invoice
            purchase_rows.append({
                'sr': p_serial,
                'date': inv.purchase_date.strftime('%d/%m/%Y') if inv.purchase_date else '—',
                'voucher_no': inv.voucher_number or inv.invoice_number,
                'supplier_name': inv.supplier.name if inv.supplier else '—',
                'supplier_dl': inv.supplier.dl_number if inv.supplier and hasattr(inv.supplier, 'dl_number') else '—',
                'product_name': item.product.product_name,
                'packing': item.product.product_packing or '—',
                'batch_number': item.batch_number,
                'expiry_date': item.expiry_date.strftime('%m/%Y') if item.expiry_date else '—',
                'quantity': item.quantity,
                'free_quantity': item.free_quantity,
                'purchase_price': float(item.purchase_price),
                'total': float(item.total_amount),
                'schedule': item.product.product_schedule.schedule_name if item.product.product_schedule else '—',
            })
            p_serial += 1

        # Sale register
        sale_items = SaleItem.objects.filter(
            tenant=request.tenant,
            product__product_schedule__schedule_name__in=NARCOTIC_SCHEDULES,
            sale_invoice__created_at__date__gte=start_date,
            sale_invoice__created_at__date__lte=end_date,
        ).select_related(
            'product',
            'product__product_schedule',
            'sale_invoice',
            'sale_invoice__customer',
        ).order_by('sale_invoice__created_at')

        sale_rows = []
        s_serial = 1
        for item in sale_items:
            inv = item.sale_invoice
            sale_rows.append({
                'sr': s_serial,
                'date': inv.created_at.strftime('%d/%m/%Y'),
                'invoice_no': inv.invoice_number,
                'patient_name': inv.patient_name or (inv.customer.name if inv.customer else 'Walk-in'),
                'patient_address': inv.patient_address or '—',
                'doctor_name': inv.doctor_name or '—',
                'product_name': item.product.product_name,
                'packing': item.product.product_packing or '—',
                'batch_number': item.batch_number or '—',
                'expiry_date': item.expiry_date.strftime('%m/%Y') if item.expiry_date else '—',
                'quantity': item.quantity,
                'unit_price': float(item.unit_price),
                'total': float(item.total_amount),
                'schedule': item.product.product_schedule.schedule_name if item.product.product_schedule else '—',
            })
            s_serial += 1

        total_purchase_qty = sum(r['quantity'] for r in purchase_rows)
        total_purchase_val = sum(r['total'] for r in purchase_rows)
        total_sale_qty = sum(r['quantity'] for r in sale_rows)
        total_sale_val = sum(r['total'] for r in sale_rows)

        context = {
            'start_date': start_date,
            'end_date': end_date,
            'purchase_rows': purchase_rows,
            'sale_rows': sale_rows,
            'total_purchase_qty': total_purchase_qty,
            'total_purchase_val': total_purchase_val,
            'total_sale_qty': total_sale_qty,
            'total_sale_val': total_sale_val,
            'pharmacy': request.tenant,
        }

        if request.GET.get('pdf') == '1':
            fn = f"narcotic_drug_register_{start_date}_{end_date}.pdf"
            return render_to_pdf(request, 'reports/narcotic_drug_report_pdf.html', context, filename=fn)

        return render(request, self.template_name, context)


# ============================================================
#  GSTR-3B REPORT — Auto-computed from actual transactions
# ============================================================

class GSTR3BReportView(LoginRequiredMixin,View):
    """
    GSTR-3B: Monthly return showing outward supply summary (Section 3.1)
    and Input Tax Credit available (Section 4), both auto-filled from
    SaleItem and PurchaseItem records (Option A — live data).
    """
    template_name = 'reports/gstr3b_report.html'

    def get(self, request):
        month = int(request.GET.get('month', now().month))
        year  = int(request.GET.get('year',  now().year))

        # ── OUTWARD (Section 3.1) — from SaleItem ────────────────────────────
        sale_items = SaleItem.objects.filter(
            tenant=request.tenant,
            sale_invoice__created_at__year=year,
            sale_invoice__created_at__month=month,
        ).select_related('product')

        outward_by_rate = {}
        nil_exempt_taxable = Decimal('0')

        for item in sale_items:
            rate = float(item.tax_percentage)
            tv = Decimal(str(item.quantity)) * Decimal(str(item.unit_price))
            tax = Decimal(str(item.tax_amount or 0))
            if rate == 0:
                nil_exempt_taxable += tv
                continue
            if rate not in outward_by_rate:
                outward_by_rate[rate] = {'taxable': Decimal('0'), 'tax': Decimal('0')}
            outward_by_rate[rate]['taxable'] += tv
            outward_by_rate[rate]['tax']     += tax

        outward_rows = []
        total_out_taxable = Decimal('0')
        total_out_cgst    = Decimal('0')
        total_out_sgst    = Decimal('0')
        total_out_tax     = Decimal('0')

        for rate in sorted(outward_by_rate.keys()):
            tv  = outward_by_rate[rate]['taxable'].quantize(Decimal('0.01'))
            tax = outward_by_rate[rate]['tax'].quantize(Decimal('0.01'))
            cgst = (tax / 2).quantize(Decimal('0.01'))
            sgst = (tax / 2).quantize(Decimal('0.01'))
            total_out_taxable += tv
            total_out_cgst    += cgst
            total_out_sgst    += sgst
            total_out_tax     += tax
            outward_rows.append({
                'rate': rate, 'taxable': tv,
                'cgst': cgst, 'sgst': sgst, 'igst': Decimal('0'), 'total_tax': tax,
            })

        # ── INWARD / ITC (Section 4) — from PurchaseItem ─────────────────────
        purchase_items = PurchaseItem.objects.filter(
            tenant=request.tenant,
            purchase_invoice__purchase_date__year=year,
            purchase_invoice__purchase_date__month=month,
        )

        itc_by_rate = {}
        for item in purchase_items:
            rate = float(item.tax_percentage)
            if rate == 0:
                continue
            tv  = Decimal(str(item.quantity)) * Decimal(str(item.purchase_price))
            tax = (tv * Decimal(str(rate)) / 100).quantize(Decimal('0.01'))
            if rate not in itc_by_rate:
                itc_by_rate[rate] = {'taxable': Decimal('0'), 'tax': Decimal('0')}
            itc_by_rate[rate]['taxable'] += tv
            itc_by_rate[rate]['tax']     += tax

        itc_rows = []
        total_itc_cgst = Decimal('0')
        total_itc_sgst = Decimal('0')
        total_itc_tax  = Decimal('0')
        total_itc_tv   = Decimal('0')

        for rate in sorted(itc_by_rate.keys()):
            tv   = itc_by_rate[rate]['taxable'].quantize(Decimal('0.01'))
            tax  = itc_by_rate[rate]['tax'].quantize(Decimal('0.01'))
            cgst = (tax / 2).quantize(Decimal('0.01'))
            sgst = (tax / 2).quantize(Decimal('0.01'))
            total_itc_cgst += cgst
            total_itc_sgst += sgst
            total_itc_tax  += tax
            total_itc_tv   += tv
            itc_rows.append({
                'rate': rate, 'taxable': tv,
                'cgst': cgst, 'sgst': sgst, 'igst': Decimal('0'), 'total_tax': tax,
            })

        # ── Net Tax Payable ───────────────────────────────────────────────────
        net_cgst        = (total_out_cgst - total_itc_cgst).quantize(Decimal('0.01'))
        net_sgst        = (total_out_sgst - total_itc_sgst).quantize(Decimal('0.01'))
        net_tax_payable = (total_out_tax  - total_itc_tax ).quantize(Decimal('0.01'))

        month_name = datetime(year, month, 1).strftime('%B %Y')

        # Total sales invoices count for reference
        total_invoices = SaleInvoice.objects.filter(
            tenant=request.tenant,
            created_at__year=year,
            created_at__month=month,
        ).count()

        context = {
            'month': month, 'year': year, 'month_name': month_name,
            # Outward
            'outward_rows':     outward_rows,
            'nil_exempt_taxable': nil_exempt_taxable,
            'total_out_taxable':  total_out_taxable,
            'total_out_cgst':     total_out_cgst,
            'total_out_sgst':     total_out_sgst,
            'total_out_tax':      total_out_tax,
            # ITC
            'itc_rows':        itc_rows,
            'total_itc_tv':    total_itc_tv,
            'total_itc_cgst':  total_itc_cgst,
            'total_itc_sgst':  total_itc_sgst,
            'total_itc_tax':   total_itc_tax,
            # Net
            'net_cgst':        net_cgst,
            'net_sgst':        net_sgst,
            'net_tax_payable': net_tax_payable,
            # Meta
            'total_invoices':  total_invoices,
            'pharmacy':        request.tenant,
        }

        return render(request, self.template_name, context)


# ============================================================
#  GSTR-1 BILL-WISE REPORT — with CSV Export
# ============================================================

class GSTR1ReportView(LoginRequiredMixin,View):
    """
    GSTR-1: Invoice-level outward supply report.
    Each row = one SaleInvoice with aggregated CGST / SGST / taxable value.
    Export via ?csv=1.
    """
    template_name = 'reports/gstr1_report.html'

    def get(self, request):
        month = int(request.GET.get('month', now().month))
        year  = int(request.GET.get('year',  now().year))

        sales = SaleInvoice.objects.filter(
            tenant=request.tenant,
            created_at__year=year,
            created_at__month=month,
        ).prefetch_related(
            Prefetch('items', queryset=SaleItem.objects.select_related('product'))
        ).order_by('created_at')

        # ── Build bill-wise rows ─────────────────────────────────────────────
        bill_rows = []
        for invoice in sales:
            taxable_value = Decimal('0')
            total_cgst    = Decimal('0')
            total_sgst    = Decimal('0')
            total_tax     = Decimal('0')
            rate_map      = {}

            for item in invoice.items.all():
                rate = float(item.tax_percentage)
                tv   = Decimal(str(item.total_amount)) - Decimal(str(item.tax_amount or 0))
                tax  = Decimal(str(item.tax_amount or 0))
                cgst = (tax / 2).quantize(Decimal('0.01'))
                sgst = (tax / 2).quantize(Decimal('0.01'))
                taxable_value += tv
                total_cgst    += cgst
                total_sgst    += sgst
                total_tax     += tax
                if rate not in rate_map:
                    rate_map[rate] = {'taxable': Decimal('0'), 'cgst': Decimal('0'), 'sgst': Decimal('0')}
                rate_map[rate]['taxable'] += tv
                rate_map[rate]['cgst']    += cgst
                rate_map[rate]['sgst']    += sgst

            customer_name = (
                invoice.patient_name
                or (invoice.customer.name if invoice.customer else 'Walk-in')
            )

            bill_rows.append({
                'invoice_number': invoice.invoice_number,
                'date':           invoice.created_at.strftime('%d/%m/%Y'),
                'customer':       customer_name,
                'sale_type':      invoice.sale_type,
                'payment_mode':   invoice.payment_mode,
                'taxable_value':  taxable_value.quantize(Decimal('0.01')),
                'cgst':           total_cgst.quantize(Decimal('0.01')),
                'sgst':           total_sgst.quantize(Decimal('0.01')),
                'igst':           Decimal('0'),
                'total_tax':      total_tax.quantize(Decimal('0.01')),
                'total':          (taxable_value + total_tax).quantize(Decimal('0.01')),
                'rate_map':       rate_map,
            })

        # ── Summary totals ───────────────────────────────────────────────────
        total_invoices    = len(bill_rows)
        grand_taxable     = sum(r['taxable_value'] for r in bill_rows)
        grand_cgst        = sum(r['cgst']          for r in bill_rows)
        grand_sgst        = sum(r['sgst']          for r in bill_rows)
        grand_total_tax   = grand_cgst + grand_sgst
        grand_total       = grand_taxable + grand_total_tax

        # ── CSV Export ───────────────────────────────────────────────────────
        if request.GET.get('csv') == 'b2cs':
            GST_STATE_CODES = {
                '01': '01-Jammu & Kashmir', '02': '02-Himachal Pradesh', '03': '03-Punjab', '04': '04-Chandigarh',
                '05': '05-Uttarakhand', '06': '06-Haryana', '07': '07-Delhi', '08': '08-Rajasthan',
                '09': '09-Uttar Pradesh', '10': '10-Bihar', '11': '11-Sikkim', '12': '12-Arunachal Pradesh',
                '13': '13-Nagaland', '14': '14-Manipur', '15': '15-Mizoram', '16': '16-Tripura',
                '17': '17-Meghalaya', '18': '18-Assam', '19': '19-West Bengal', '20': '20-Jharkhand',
                '21': '21-Odisha', '22': '22-Chhattisgarh', '23': '23-Madhya Pradesh', '24': '24-Gujarat',
                '26': '26-Dadra & Nagar Haveli and Daman & Diu', '27': '27-Maharashtra', '28': '28-Andhra Pradesh',
                '29': '29-Karnataka', '30': '30-Goa', '31': '31-Lakshadweep', '32': '32-Kerala',
                '33': '33-Tamil Nadu', '34': '34-Puducherry', '35': '35-Andaman & Nicobar Islands',
                '36': '36-Telangana', '37': '37-Andhra Pradesh (New)', '38': '38-Ladakh'
            }
            response = HttpResponse(content_type='text/csv')
            label = datetime(year, month, 1).strftime('%B_%Y')
            response['Content-Disposition'] = f'attachment; filename="GSTR1_B2CS_{label}.csv"'
            writer = csv.writer(response)
            
            # Official GST Portal B2CS offline utility columns
            writer.writerow([
                'Type', 'Place Of Supply', 'Applicable % of Tax Rate', 'Taxable Value', 'Cess Amount', 'E-Commerce GSTIN'
            ])
            
            # Aggregate taxable values by tax rate
            b2cs_aggregation = {}
            for row in bill_rows:
                for rate, vals in row['rate_map'].items():
                    if rate not in b2cs_aggregation:
                        b2cs_aggregation[rate] = Decimal('0')
                    b2cs_aggregation[rate] += vals['taxable']
            
            gstin = request.tenant.gst_number or ''
            state_code = gstin[:2] if len(gstin) >= 2 and gstin[:2].isdigit() else '27'
            pos = GST_STATE_CODES.get(state_code, '27-Maharashtra')
            
            for rate, taxable in sorted(b2cs_aggregation.items()):
                rate_formatted = f"{float(rate):.1f}" if rate % 1 != 0 else f"{int(rate)}.0"
                writer.writerow([
                    'OE',           # Type
                    pos,            # Place of Supply
                    rate_formatted, # Tax Rate
                    float(taxable.quantize(Decimal('0.01'))), # Taxable Value
                    0.00,           # Cess
                    ''              # E-comm GSTIN
                ])
            return response

        if request.GET.get('csv') == '1':
            response = HttpResponse(content_type='text/csv')
            label = datetime(year, month, 1).strftime('%B_%Y')
            response['Content-Disposition'] = f'attachment; filename="GSTR1_{label}.csv"'
            writer = csv.writer(response)
            writer.writerow([
                'Invoice No', 'Date', 'Customer / Patient', 'Taxable Value (₹)',
                'CGST (₹)', 'SGST (₹)', 'IGST (₹)', 'Total Tax (₹)', 'Invoice Total (₹)'
            ])
            for row in bill_rows:
                writer.writerow([
                    row['invoice_number'],
                    row['date'],
                    row['customer'],
                    float(row['taxable_value']),
                    float(row['cgst']),
                    float(row['sgst']),
                    0,
                    float(row['total_tax']),
                    float(row['total']),
                ])
            writer.writerow([])
            writer.writerow([
                'TOTAL', '', '',
                float(grand_taxable),
                float(grand_cgst),
                float(grand_sgst),
                0,
                float(grand_cgst + grand_sgst),
                float(grand_total),
            ])
            return response

        month_name = datetime(year, month, 1).strftime('%B %Y')

        context = {
            'month': month, 'year': year, 'month_name': month_name,
            'bill_rows':       bill_rows,
            'total_invoices':  total_invoices,
            'grand_taxable':   grand_taxable,
            'grand_cgst':      grand_cgst,
            'grand_sgst':      grand_sgst,
            'grand_total_tax': grand_total_tax,
            'grand_total':     grand_total,
            'pharmacy':        request.tenant,
        }

        return render(request, self.template_name, context)


# ============================================================
#  PURCHASE ANALYSIS DASHBOARD
# ============================================================

class PurchaseAnalysisView(LoginRequiredMixin,View):
    """
    Advanced purchase analytics: KPIs, supplier spending, GST breakdown,
    monthly trend, top products, expiry risk, payment mode split.
    """
    template_name = 'reports/purchase_analysis.html'

    def get(self, request):
        # ── Date range (default = current month) ─────────────────────────────
        today = now().date()
        start_date_str = request.GET.get('start_date')
        end_date_str   = request.GET.get('end_date')

        start_date = today.replace(day=1)
        end_date   = today

        if start_date_str:
            try:
                start_date = datetime.strptime(start_date_str, '%Y-%m-%d').date()
            except ValueError:
                pass
        if end_date_str:
            try:
                end_date = datetime.strptime(end_date_str, '%Y-%m-%d').date()
            except ValueError:
                pass

        # Fetch suppliers list for filter dropdown
        from easypharma.models.purchase_invoice import Supplier
        suppliers = Supplier.objects.filter(tenant=request.tenant).order_by('name')
        selected_supplier_id = request.GET.get('supplier_id', '').strip()

        purchases = PurchaseInvoice.objects.filter(
            tenant=request.tenant,
            purchase_date__gte=start_date,
            purchase_date__lte=end_date,
        ).select_related('supplier')

        purchase_items = PurchaseItem.objects.filter(
            tenant=request.tenant,
            purchase_invoice__purchase_date__gte=start_date,
            purchase_invoice__purchase_date__lte=end_date,
        ).select_related('product', 'purchase_invoice', 'purchase_invoice__supplier')

        if selected_supplier_id:
            purchases = purchases.filter(supplier_id=selected_supplier_id)
            purchase_items = purchase_items.filter(purchase_invoice__supplier_id=selected_supplier_id)

        # ── KPI Aggregates ────────────────────────────────────────────────────
        kpi = purchases.aggregate(
            count=Count('id'),
            total=Sum('total_amount'),
            total_tax=Sum('tax_amount'),
        )
        kpi['count']     = kpi['count'] or 0
        kpi['total']     = kpi['total'] or Decimal('0')
        kpi['total_tax'] = kpi['total_tax'] or Decimal('0')
        kpi['avg']       = (kpi['total'] / kpi['count']).quantize(Decimal('0.01')) if kpi['count'] else Decimal('0')
        kpi['unique_suppliers'] = purchases.exclude(supplier=None).values('supplier').distinct().count()

        # ── Supplier-wise spending (top 10) ───────────────────────────────────
        supplier_spending = list(
            purchases.values('supplier__name').annotate(
                total=Sum('total_amount'),
                count=Count('id'),
            ).order_by('-total')[:10]
        )

        # ── GST-rate breakdown ────────────────────────────────────────────────
        gst_breakdown = list(
            purchase_items.values('tax_percentage').annotate(
                taxable_value=Sum(
                    ExpressionWrapper(
                        F('quantity') * F('purchase_price'),
                        output_field=DecimalField(max_digits=15, decimal_places=2)
                    )
                ),
                tax_collected=Sum(
                    ExpressionWrapper(
                        F('quantity') * F('purchase_price') * F('tax_percentage') / 100,
                        output_field=DecimalField(max_digits=15, decimal_places=2)
                    )
                ),
            ).order_by('tax_percentage')
        )

        # ── Monthly trend (last 6 months) ─────────────────────────────────────
        monthly_trend = []
        for i in range(5, -1, -1):
            m = (today.month - i - 1) % 12 + 1
            y = today.year - ((today.month - i - 1) // 12)
            m_start = datetime(y, m, 1).date()
            if m == 12:
                m_end = datetime(y + 1, 1, 1).date() - timedelta(days=1)
            else:
                m_end = datetime(y, m + 1, 1).date() - timedelta(days=1)
            
            trend_qs = PurchaseInvoice.objects.filter(
                tenant=request.tenant,
                purchase_date__gte=m_start,
                purchase_date__lte=m_end,
            )
            if selected_supplier_id:
                trend_qs = trend_qs.filter(supplier_id=selected_supplier_id)
            
            m_total = trend_qs.aggregate(t=Sum('total_amount'))['t'] or Decimal('0')
            monthly_trend.append({
                'month': datetime(y, m, 1).strftime('%b %Y'),
                'total': float(m_total),
            })

        # ── Top purchased products (by qty) ───────────────────────────────────
        top_products = list(
            purchase_items.values('product__product_name').annotate(
                qty=Sum('quantity'),
                value=Sum(
                    ExpressionWrapper(
                        F('quantity') * F('purchase_price'),
                        output_field=DecimalField(max_digits=15, decimal_places=2)
                    )
                ),
            ).order_by('-qty')[:10]
        )

        # ── Payment mode split ────────────────────────────────────────────────
        payment_mode = list(
            purchases.values('payment_mode').annotate(
                count=Count('id'),
                total=Sum('total_amount'),
            )
        )

        # ── Expiry risk — stock expiring in next 90 days ──────────────────────
        expiry_threshold = today + timedelta(days=90)
        expiry_risk = StockBatch.objects.filter(
            tenant=request.tenant,
            current_quantity__gt=0,
            expiry_date__lte=expiry_threshold,
            expiry_date__gte=today,
        ).select_related('product').order_by('expiry_date')

        if selected_supplier_id:
            candidate_batches = list(expiry_risk.values_list('product_id', 'batch_number'))
            q_candidates = Q()
            for prod_id, batch_num in candidate_batches:
                q_candidates |= Q(product_id=prod_id, batch_number=batch_num)
            
            if q_candidates:
                matching_supplier_batches = set(PurchaseItem.objects.filter(
                    tenant=request.tenant,
                    purchase_invoice__supplier_id=selected_supplier_id
                ).filter(q_candidates).values_list('product_id', 'batch_number'))
                
                q_matching = Q()
                for prod_id, batch_num in matching_supplier_batches:
                    q_matching |= Q(product_id=prod_id, batch_number=batch_num)
                
                if q_matching:
                    expiry_risk = expiry_risk.filter(q_matching)
                else:
                    expiry_risk = expiry_risk.none()
            else:
                expiry_risk = expiry_risk.none()

        expiry_risk = list(expiry_risk[:20])

        expiry_value = Decimal('0')
        for b in expiry_risk:
            conv = Decimal(str(b.product.conversion_factor or 1))
            pp   = Decimal(str(b.purchase_price or 0))
            expiry_value += (pp / conv) * b.current_quantity

        # ── JSON for Chart.js ─────────────────────────────────────────────────
        supplier_labels = json_module.dumps([s['supplier__name'] or 'Unknown' for s in supplier_spending])
        supplier_values = json_module.dumps([float(s['total'] or 0) for s in supplier_spending])

        gst_labels = json_module.dumps([f"{g['tax_percentage']}%" for g in gst_breakdown])
        gst_values = json_module.dumps([float(g['taxable_value'] or 0) for g in gst_breakdown])

        trend_labels = json_module.dumps([m['month'] for m in monthly_trend])
        trend_values = json_module.dumps([m['total'] for m in monthly_trend])

        context = {
            'start_date': start_date,
            'end_date':   end_date,
            'suppliers':  suppliers,
            'selected_supplier_id': selected_supplier_id,
            'kpi':               kpi,
            'supplier_spending': supplier_spending,
            'gst_breakdown':     gst_breakdown,
            'monthly_trend':     monthly_trend,
            'top_products':      top_products,
            'payment_mode':      payment_mode,
            'expiry_risk':       expiry_risk,
            'expiry_value':      expiry_value,
            # chart JSON
            'supplier_labels': supplier_labels,
            'supplier_values': supplier_values,
            'gst_labels':      gst_labels,
            'gst_values':      gst_values,
            'trend_labels':    trend_labels,
            'trend_values':    trend_values,
        }

        return render(request, self.template_name, context)


class SaleBillWiseProfit(LoginRequiredMixin,View):
    template_name = 'reports/sale_billwise_profit.html'

    def get(self, request):
        today = now().date()

        # Default: today only
        date_from_str = request.GET.get('date_from', today.strftime('%Y-%m-%d'))
        date_to_str   = request.GET.get('date_to',   today.strftime('%Y-%m-%d'))

        try:
            date_from = datetime.strptime(date_from_str, '%Y-%m-%d').date()
            date_to   = datetime.strptime(date_to_str,   '%Y-%m-%d').date()
        except ValueError:
            date_from = date_to = today

        sales = SaleInvoice.objects.filter(
            tenant=request.tenant,
            created_at__date__gte=date_from,
            created_at__date__lte=date_to,
        ).prefetch_related(
            Prefetch(
                'items',
                queryset=SaleItem.objects.select_related('product').prefetch_related(
                    Prefetch(
                        'product__batches',
                        queryset=StockBatch.objects.filter(
                            tenant=request.tenant,
                        ).order_by('-expiry_date'),
                        to_attr='all_tenant_batches'
                    )
                )
            )
        ).order_by('created_at')

        from easypharma.models.general_setup import GeneralSetup
        setup = GeneralSetup.objects.filter(tenant=request.tenant).only('sale_type').first()
        sale_type = setup.sale_type if setup else 'unit'

        only_below_cost = request.GET.get('below_cost') == '1'

        doctor_commissions = {
            doctor['name'].casefold(): Decimal(str(doctor['doctor_commission'])) if doctor['doctor_commission'] else Decimal('0.00')
            for doctor in DoctorModel.objects.filter(tenant=request.tenant).values('name', 'doctor_commission')
        }

        bill_rows = []
        below_cost_bills_count = 0
        below_cost_items_count = 0
        total_below_cost_loss = Decimal('0.00')

        for invoice in sales:
            total_sale = Decimal('0')
            total_cost = Decimal('0')
            below_cost_items = []
            bill_below_cost_loss = Decimal('0.00')

            for item in invoice.items.all():
                item_sale = Decimal(str(item.total_amount))
                total_sale += item_sale

                purchase_price = Decimal('0')
                all_batches = getattr(item.product, 'all_tenant_batches', [])

                if item.batch_number:
                    matched = next(
                        (b for b in all_batches if b.batch_number == item.batch_number),
                        None
                    )
                    if matched and matched.purchase_price is not None:
                        purchase_price = Decimal(str(matched.purchase_price))

                if purchase_price == Decimal('0'):
                    active_fallback = next((b for b in all_batches if b.current_quantity > 0 and b.purchase_price is not None), None)
                    if active_fallback:
                        purchase_price = Decimal(str(active_fallback.purchase_price))

                conversion = Decimal(str(item.product.conversion_factor or 1))
                unit_purchase_price = purchase_price if sale_type == 'strip' else (purchase_price / conversion)
                qty = Decimal(str(item.quantity or 0))
                total_cost += unit_purchase_price * qty

                # Check if effective sale rate (after bill discount) is below purchase rate
                effective_sale_rate = (item_sale / qty) if qty > 0 else Decimal('0')
                if unit_purchase_price > Decimal('0') and effective_sale_rate < unit_purchase_price - Decimal('0.01'):
                    item_loss = (unit_purchase_price - effective_sale_rate) * qty
                    bill_below_cost_loss += item_loss
                    below_cost_items.append({
                        'product_name': item.product.product_name,
                        'batch_number': item.batch_number or '—',
                        'quantity': item.quantity,
                        'purchase_rate': unit_purchase_price.quantize(Decimal('0.01')),
                        'sale_rate': effective_sale_rate.quantize(Decimal('0.01')),
                        'loss_amount': item_loss.quantize(Decimal('0.01')),
                    })

            # Deduct doctor commission
            doc_name = (invoice.doctor_name or '').strip().casefold()
            pct = doctor_commissions.get(doc_name, Decimal('0.00'))
            comm = total_sale * pct / Decimal('100')
            total_cost += comm

            profit = total_sale - total_cost
            has_below_cost = len(below_cost_items) > 0
            if has_below_cost:
                below_cost_bills_count += 1
                below_cost_items_count += len(below_cost_items)
                total_below_cost_loss += bill_below_cost_loss

            bill_rows.append({
                'invoice_number': invoice.invoice_number,
                'date':           invoice.created_at.strftime('%d/%m/%Y'),
                'customer':       invoice.patient_name or (
                                      invoice.customer.name if invoice.customer else 'Walk-in'
                                  ),
                'total_sale':     total_sale.quantize(Decimal('0.01')),
                'total_cost':     total_cost.quantize(Decimal('0.01')),
                'profit':         profit.quantize(Decimal('0.01')),
                'profit_pct':     (
                    (profit / total_sale * 100).quantize(Decimal('0.1'))
                    if total_sale else Decimal('0')
                ),
                'has_below_cost': has_below_cost,
                'below_cost_items': below_cost_items,
                'below_cost_count': len(below_cost_items),
                'below_cost_loss': bill_below_cost_loss.quantize(Decimal('0.01')),
            })

        displayed_rows = [r for r in bill_rows if r['has_below_cost']] if only_below_cost else bill_rows
        grand_sale   = sum((r['total_sale'] for r in displayed_rows), Decimal('0.00'))
        grand_cost   = sum((r['total_cost'] for r in displayed_rows), Decimal('0.00'))
        grand_profit = sum((r['profit']     for r in displayed_rows), Decimal('0.00'))

        context = {
            'date_from':              date_from.strftime('%Y-%m-%d'),
            'date_to':                date_to.strftime('%Y-%m-%d'),
            'bill_rows':              displayed_rows,
            'grand_sale':             grand_sale,
            'grand_cost':             grand_cost,
            'grand_profit':           grand_profit,
            'pharmacy':               request.tenant,
            'only_below_cost':        only_below_cost,
            'below_cost_bills_count': below_cost_bills_count,
            'below_cost_items_count': below_cost_items_count,
            'total_below_cost_loss':  total_below_cost_loss.quantize(Decimal('0.01')),
            'total_all_bills_count':  len(bill_rows),
        }

        return render(request, self.template_name, context)


class SalesReturnReportView(LoginRequiredMixin, View):
    template_name = 'reports/sales_return_report.html'
    pdf_template = 'reports/sales_return_report_pdf.html'

    def get(self, request):
        start_date_str = request.GET.get('start_date')
        end_date_str = request.GET.get('end_date')
        pdf_export = request.GET.get('pdf') == '1'
        csv_export = request.GET.get('csv') == '1'
        
        # Default to current date (today) if not provided
        today = now().date()
        
        if start_date_str:
            try:
                start_date = datetime.strptime(start_date_str, '%Y-%m-%d').date()
            except ValueError:
                start_date = today
        else:
            start_date = today

        if end_date_str:
            try:
                end_date = datetime.strptime(end_date_str, '%Y-%m-%d').date()
            except ValueError:
                end_date = today
        else:
            end_date = today

        if start_date > end_date:
            start_date, end_date = end_date, start_date

        returns = SalesReturn.objects.filter(
            tenant=request.tenant,
            return_at__date__gte=start_date,
            return_at__date__lte=end_date
        ).select_related('sale_invoice').order_by('-return_at')

        # Summary statistics
        total_return_amount = returns.aggregate(Sum('return_amount'))['return_amount__sum'] or Decimal('0.00')
        total_returns_count = returns.count()
        total_items_returned = returns.aggregate(Sum('return_qty'))['return_qty__sum'] or 0

        context = {
            'returns': returns,
            'start_date': start_date,
            'end_date': end_date,
            'total_return_amount': total_return_amount,
            'total_returns_count': total_returns_count,
            'total_items_returned': total_items_returned,
        }

        if pdf_export:
            # Handle PDF generation
            filename = f"sales_return_report_{start_date}_to_{end_date}.pdf"
            return render_to_pdf(request, self.pdf_template, context, filename=filename)

        if csv_export:
            # Handle CSV generation
            import csv
            from django.http import HttpResponse
            response = HttpResponse(content_type='text/csv')
            response['Content-Disposition'] = f'attachment; filename="sales_return_report_{start_date}_to_{end_date}.csv"'
            writer = csv.writer(response)
            writer.writerow(['Return No.', 'Sale Invoice', 'Customer', 'Returned Qty', 'Returned Amount', 'Date'])
            for ret in returns:
                cust_name = ret.sale_invoice.customer.name if ret.sale_invoice.customer else (ret.sale_invoice.patient_name or 'Walk-in')
                writer.writerow([
                    ret.return_inv_no,
                    ret.sale_invoice.invoice_number,
                    cust_name,
                    ret.return_qty,
                    ret.return_amount,
                    ret.return_at.strftime('%Y-%m-%d %H:%M')
                ])
            return response

        return render(request, self.template_name, context)


@method_decorator(module_required('reports'), name='dispatch')
class DoctorSaleReportView(LoginRequiredMixin, View):
    template_name = 'reports/doctor_sale_report.html'

    def get(self, request):
        today = date.today()
        start_date_str = request.GET.get('start_date', '')
        end_date_str = request.GET.get('end_date', '')
        selected_doctor = request.GET.get('doctor', '').strip()
        export_type = request.GET.get('export', '').lower()

        if not start_date_str:
            start_date = today.replace(day=1)
        else:
            try:
                start_date = datetime.strptime(start_date_str, '%Y-%m-%d').date()
            except ValueError:
                start_date = today.replace(day=1)

        if not end_date_str:
            end_date = today
        else:
            try:
                end_date = datetime.strptime(end_date_str, '%Y-%m-%d').date()
            except ValueError:
                end_date = today

        if start_date > end_date:
            start_date, end_date = end_date, start_date

        invoices = SaleInvoice.objects.filter(
            tenant=request.tenant,
            created_at__date__gte=start_date,
            created_at__date__lte=end_date
        )

        if selected_doctor:
            invoices = invoices.filter(doctor_name__icontains=selected_doctor)

        available_doctors = DoctorModel.objects.filter(
            tenant=request.tenant
        ).values_list('name', flat=True).order_by('name')

        doctor_commissions = {
            doctor['name'].casefold(): Decimal(str(doctor['doctor_commission'])) if doctor['doctor_commission'] else Decimal('0.00')
            for doctor in DoctorModel.objects.filter(tenant=request.tenant).values('name', 'doctor_commission')
        }

        def get_doctor_commission(doctor_name, sale_amount):
            percentage = doctor_commissions.get((doctor_name or '').strip().casefold(), Decimal('0.00'))
            # Ensure percentage is a Decimal to avoid TypeError with Decimal * float
            percentage_decimal = Decimal(str(percentage))
            return percentage_decimal, (sale_amount or Decimal('0.00')) * percentage_decimal / Decimal('100')

        from django.db.models.functions import Upper
        doctor_summary = []
        doctor_stats_query = invoices.annotate(
            doc_name_upper=Upper('doctor_name')
        ).values('doc_name_upper').annotate(
            total_bills=Count('id'),
            total_sales=Sum('total_amount'),
            total_discount=Sum('discount_amount'),
            unique_patients=Count('patient_name', distinct=True)
        ).order_by('-total_sales')

        for item in doctor_stats_query:
            doc_name = item['doc_name_upper'] if item['doc_name_upper'] else 'SELF / UNSPECIFIED'
            total_sales = item['total_sales'] or Decimal('0.00')
            commission_percentage, commission_amount = get_doctor_commission(doc_name, total_sales)
            avg_bill = total_sales / Decimal(item['total_bills']) if item['total_bills'] else Decimal('0.00')

            doctor_summary.append({
                'doctor_name': doc_name,
                'total_bills': item['total_bills'],
                'total_sales': total_sales,
                'commission_percentage': commission_percentage,
                'commission_amount': commission_amount,
                'total_discount': item['total_discount'] or Decimal('0.00'),
                'avg_bill': avg_bill,
                'unique_patients': item['unique_patients'] or 0
            })

        total_revenue = invoices.aggregate(Sum('total_amount'))['total_amount__sum'] or Decimal('0.00')
        total_bills_count = invoices.count()
        total_discount_amount = invoices.aggregate(Sum('discount_amount'))['discount_amount__sum'] or Decimal('0.00')
        total_commission_amount = sum(
            (row['commission_amount'] for row in doctor_summary),
            Decimal('0.00')
        )
        has_commission = any(row['commission_percentage'] > 0 for row in doctor_summary)
        total_unique_patients = invoices.exclude(patient_name__isnull=True).exclude(patient_name__exact='').values('patient_name').distinct().count()
        total_doctors_count = len([d for d in doctor_summary if d['doctor_name'] != 'SELF / Unspecified'])

        top_medicines = SaleItem.objects.filter(
            tenant=request.tenant,
            sale_invoice__in=invoices
        ).values('product__product_name').annotate(
            total_qty=Sum('quantity'),
            total_revenue=Sum('total_amount')
        ).order_by('-total_qty')[:10]

        invoice_list = list(invoices.select_related('customer', 'user').order_by('-created_at')[:100])
        invoice_total_amount = sum(
            (invoice.total_amount or Decimal('0.00') for invoice in invoice_list),
            Decimal('0.00')
        )
        invoice_total_commission = Decimal('0.00')
        for invoice in invoice_list:
            invoice.commission_percentage, invoice.commission_amount = get_doctor_commission(
                invoice.doctor_name, invoice.total_amount
            )
            invoice_total_commission += invoice.commission_amount

        if export_type == 'csv':
            response = HttpResponse(content_type='text/csv')
            response['Content-Disposition'] = f'attachment; filename="doctor_sales_report_{start_date}_to_{end_date}.csv"'
            writer = csv.writer(response)
            headers = ['Doctor Name', 'Total Bills', 'Unique Patients', 'Total Discount (Rs)', 'Total Sales Revenue (Rs)', 'Average Bill Value (Rs)']
            if has_commission:
                headers[1:1] = ['Commission (%)']
                headers.insert(-1, 'Commission (Rs)')
            writer.writerow(headers)
            for row in doctor_summary:
                csv_row = [
                    row['doctor_name'],
                    row['total_bills'],
                    row['unique_patients'],
                    f"{row['total_discount']:.2f}",
                    f"{row['total_sales']:.2f}",
                    f"{row['avg_bill']:.2f}"
                ]
                if has_commission:
                    csv_row[1:1] = [f"{row['commission_percentage']:.2f}"]
                    csv_row.insert(-1, f"{row['commission_amount']:.2f}")
                writer.writerow(csv_row)
            return response

        context = {
            'start_date': start_date,
            'end_date': end_date,
            'selected_doctor': selected_doctor,
            'available_doctors': available_doctors,
            'doctor_summary': doctor_summary,
            'total_revenue': total_revenue,
            'total_bills_count': total_bills_count,
            'total_discount_amount': total_discount_amount,
            'total_commission_amount': total_commission_amount,
            'has_commission': has_commission,
            'total_unique_patients': total_unique_patients,
            'total_doctors_count': total_doctors_count,
            'top_medicines': top_medicines,
            'invoice_list': invoice_list,
            'invoice_total_amount': invoice_total_amount,
            'invoice_total_commission': invoice_total_commission,
        }

        return render(request, self.template_name, context)