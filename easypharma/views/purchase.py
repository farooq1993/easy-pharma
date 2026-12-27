from django.views import View
from django.shortcuts import render, redirect
from django.http import JsonResponse,HttpResponse
from django.core.paginator import Paginator
from django.core.cache import cache
from django.db.models import Sum,F, Q, Min
from django.contrib.auth.mixins import LoginRequiredMixin
import csv
from easypharma.views.reports import render_to_pdf
from easypharma.models.Items import (Products,DrugCompany, ProductContent, 
                                     ProductSchedule,
                                     ProductTax, ProductType)

from easypharma.models.purchase_invoice import Supplier, PurchaseInvoice, PurchaseItem,OpeningStock,OpeningStockItem
from easypharma.models.stock import StockBatch, StockDiscard
from easypharma.models.sales import SaleItem
from django.db import transaction
from django.utils.timezone import now
from django.utils import timezone
from datetime import timedelta,datetime
import json
import io
import re
import logging
from decimal import Decimal
from easypharma.models.general_setup import GeneralSetup
from django.views.decorators.csrf import ensure_csrf_cookie
from django.utils.decorators import method_decorator

logger = logging.getLogger('easypharma.purchase')

# Import from your utility file
from easypharma.utility.purchase_import import process_csv_file


def _apply_purchase_stock_delta(batch, delta):
    current_quantity = batch.current_quantity + delta
    initial_quantity = batch.initial_quantity + delta
    if current_quantity < 0 or initial_quantity < 0:
        logger.warning(
            "Purchase edit stock adjustment floored at zero "
            "(tenant=%s, product=%s, batch=%s, delta=%s)",
            batch.tenant_id,
            batch.product_id,
            batch.batch_number,
            delta,
        )
    batch.current_quantity = max(0, current_quantity)
    batch.initial_quantity = max(0, initial_quantity)


_EXPIRY_EXEMPT_TYPES = {'GENERAL', 'SURGICAL', 'AYURVEDIC'}
_EXPIRY_EXEMPT_SCHEDULES = {'GENERAL', 'AYURVEDIC'}


def _is_expiry_exempt_product(product):
    if not product:
        return False
    type_name = (product.product_type.name if getattr(product, 'product_type', None) else '') or ''
    sched_name = (product.product_schedule.schedule_name if getattr(product, 'product_schedule', None) else '') or ''
    return (
        type_name.strip().upper() in _EXPIRY_EXEMPT_TYPES
        or sched_name.strip().upper() in _EXPIRY_EXEMPT_SCHEDULES
    )


def _parse_opening_expiry_date(raw_expiry, product=None):
    """Parse opening stock expiry input into a datetime.date (matching Purchase Entry formats)."""
    text = str(raw_expiry or '').strip()
    if not text:
        if _is_expiry_exempt_product(product):
            return datetime(2099, 12, 1).date()
        raise ValueError(f"Expiry date is required for '{product.product_name if product else 'item'}'.")

    cleaned = re.sub(r'[/.\s_]+', '-', text)
    parts = [p for p in cleaned.split('-') if p]

    year = month = day = None
    if len(parts) == 3:
        if len(parts[0]) == 4:
            year, month, day = int(parts[0]), int(parts[1]), int(parts[2])
        elif len(parts[2]) == 4:
            day, month, year = int(parts[0]), int(parts[1]), int(parts[2])
    elif len(parts) == 2:
        p1, p2 = parts
        if len(p1) == 4 and len(p2) <= 2:
            year, month, day = int(p1), int(p2), 1
        else:
            month, year, day = int(p1), int(p2), 1
    else:
        digits = re.sub(r'\D', '', cleaned)
        if len(digits) == 3:
            month, year, day = int(digits[0]), int(digits[1:]), 1
        elif len(digits) == 4:
            month, year, day = int(digits[:2]), int(digits[2:]), 1
        elif len(digits) == 6:
            first4 = int(digits[:4])
            if 2000 <= first4 <= 2100:
                year, month, day = first4, int(digits[4:]), 1
            else:
                month, year, day = int(digits[:2]), int(digits[2:]), 1
        elif len(digits) == 8:
            day, month, year = int(digits[:2]), int(digits[2:4]), int(digits[4:])

    if year is not None and year < 100:
        year += 2000
    if year is None or month is None or day is None or not (2000 <= year <= 2100):
        raise ValueError(f"Invalid expiry date '{text}'. Use MM-YY format (e.g. 04-27).")

    try:
        return datetime(year, month, day).date()
    except ValueError as exc:
        raise ValueError(f"Invalid expiry date '{text}'. Use MM-YY format (e.g. 04-27).") from exc


def _serialize_opening_stock_edit_data(stock):
    items = [{
        'product_id': item.product.id,
        'name': item.product.product_name,
        'batch_number': item.batch_number,
        'expiry_date': item.expiry_date.strftime('%Y-%m') if item.expiry_date else '',
        'quantity': item.quantity,
        'purchase_price': float(item.purchase_price),
        'mrp': float(item.mrp),
        'tax_percentage': float(item.tax_percentage),
        'total': float(item.total_amount),
        'schedule_name': item.product.product_schedule.schedule_name if item.product.product_schedule else '',
        'product_type_name': item.product.product_type.name if item.product.product_type else '',
    } for item in stock.items.select_related('product', 'product__product_schedule', 'product__product_type').all()]

    return {
        'id': stock.id,
        'voucher_number': stock.voucher_number,
        'opening_stock_date': stock.opening_stock_date.strftime('%Y-%m-%d') if stock.opening_stock_date else '',
        'items': items,
        'sub_total': float(stock.sub_total),
        'tax_amount': float(stock.tax_amount),
        'discount_amount': float(stock.discount_amount),
        'total_amount': float(stock.total_amount),
    }


def _save_opening_stock(request, data, stock_id=None):
    """Create or update OpeningStock with batched product & StockBatch writes."""
    raw_items = data.get('items') or []
    with transaction.atomic():
        old_items = []
        if stock_id:
            stock = OpeningStock.objects.get(id=stock_id, tenant=request.tenant)
            old_items = list(stock.items.select_related('product').all())
        else:
            stock = OpeningStock(tenant=request.tenant)

        product_ids = set()
        for item in raw_items:
            raw_pid = item.get('product_id')
            if raw_pid:
                try:
                    product_ids.add(int(raw_pid))
                except (ValueError, TypeError):
                    pass

        products_by_id = Products.objects.filter(
            id__in=product_ids,
            tenant=request.tenant,
        ).select_related('product_type', 'product_schedule').in_bulk()
        products_by_name = {}

        resolved_items = []
        new_batch_units = {}
        for item in raw_items:
            prod_id = item.get('product_id')
            product = None
            if prod_id:
                try:
                    product = products_by_id.get(int(prod_id))
                except (ValueError, TypeError):
                    product = None

            fallback_name = (item.get('name') or item.get('product_name') or '').strip()
            if not product and fallback_name:
                product = products_by_name.get(fallback_name.casefold())
                if not product:
                    product = Products.objects.filter(
                        product_name__iexact=fallback_name,
                        tenant=request.tenant,
                    ).select_related('product_type', 'product_schedule').first()
                    if product:
                        products_by_name[fallback_name.casefold()] = product

            if not product:
                raise Products.DoesNotExist(f"Product '{fallback_name or prod_id}' not found.")

            batch_number = str(item.get('batch_number') or '').strip() or 'OPENING'
            quantity = int(item['quantity'])
            expiry_date = _parse_opening_expiry_date(item.get('expiry_date'), product=product)

            resolved_items.append((item, product, batch_number, quantity, expiry_date))
            key = (product.id, batch_number)
            new_batch_units[key] = new_batch_units.get(key, 0) + quantity

        old_batch_units = {}
        old_product_names = {}
        for old_item in old_items:
            key = (old_item.product_id, old_item.batch_number)
            old_batch_units[key] = old_batch_units.get(key, 0) + int(old_item.quantity)
            old_product_names[old_item.product_id] = old_item.product.product_name

        all_prod_ids = {pid for pid, _ in old_batch_units} | {pid for pid, _ in new_batch_units}
        all_batch_numbers = {bn for _, bn in old_batch_units} | {bn for _, bn in new_batch_units}

        existing_batches = {}
        if all_prod_ids and all_batch_numbers:
            existing_batches = {
                (batch.product_id, batch.batch_number): batch
                for batch in StockBatch.objects.select_for_update().filter(
                    tenant=request.tenant,
                    product_id__in=all_prod_ids,
                    batch_number__in=all_batch_numbers,
                )
            }

        if stock_id:
            for (prod_id, b_num), old_total_units in old_batch_units.items():
                batch = existing_batches.get((prod_id, b_num))
                if batch and batch.current_quantity < batch.initial_quantity:
                    new_total_units = new_batch_units.get((prod_id, b_num))
                    prod_name = old_product_names.get(prod_id, 'Item')
                    if new_total_units is None:
                        return JsonResponse({
                            'success': False,
                            'error': f"Cannot remove item '{prod_name}' (Batch {b_num}) because some quantity has already been sold."
                        }, status=400)
                    if new_total_units < old_total_units:
                        return JsonResponse({
                            'success': False,
                            'error': f"Cannot reduce quantity of '{prod_name}' (Batch {b_num}) because some quantity has already been sold."
                        }, status=400)

            stock.items.all().delete()

        computed_sub_total = sum(
            (Decimal(str(qty)) * Decimal(str(raw.get('purchase_price') or 0)) for raw, _, _, qty, _ in resolved_items),
            Decimal('0.00'),
        )
        computed_tax_amount = sum(
            (
                Decimal(str(qty)) * Decimal(str(raw.get('purchase_price') or 0))
                * (Decimal(str(raw.get('tax_percentage') or 0)) / Decimal('100'))
                for raw, _, _, qty, _ in resolved_items
            ),
            Decimal('0.00'),
        )
        stock.opening_stock_date = data.get('opening_stock_date') or stock.opening_stock_date or timezone.localdate()
        stock.sub_total = Decimal(str(data['sub_total'])) if data.get('sub_total') is not None else computed_sub_total
        stock.tax_amount = Decimal(str(data['tax_amount'])) if data.get('tax_amount') is not None else computed_tax_amount
        stock.discount_percentage = Decimal(str(data.get('discount_percentage', 0) or 0))
        stock.discount_amount = Decimal(str(data.get('discount_amount', 0) or 0))
        stock.total_amount = (
            Decimal(str(data['total_amount']))
            if data.get('total_amount') is not None
            else (stock.sub_total + stock.tax_amount - stock.discount_amount)
        )

        if not stock_id or not stock.voucher_number:
            stock.voucher_number = OpeningStock.generate_voucher_number(
                tenant=request.tenant,
                opening_stock_date=stock.opening_stock_date
            )
        stock.save()

        now_ts = timezone.now()
        opening_items_to_create = []
        new_batches = {}
        batches_to_update = {}
        affected_product_ids = {pid for pid, _ in old_batch_units}

        for item, product, batch_number, quantity, expiry_date in resolved_items:
            affected_product_ids.add(product.id)
            conversion_factor = Decimal(str(product.conversion_factor or 1))
            unit_purchase_price = Decimal(str(item.get('purchase_price') or 0))
            unit_mrp = Decimal(str(item.get('mrp') or 0))
            batch_purchase_price = unit_purchase_price * conversion_factor
            batch_mrp = unit_mrp * conversion_factor
            batch_sale_price = unit_mrp

            tax_pct = Decimal(str(item.get('tax_percentage', 0) or 0))
            line_sub = Decimal(str(quantity)) * unit_purchase_price
            default_line_total = line_sub + (line_sub * tax_pct / Decimal('100'))
            line_total = Decimal(str(item['total'])) if item.get('total') is not None else default_line_total

            opening_items_to_create.append(OpeningStockItem(
                tenant=request.tenant,
                opening_stock=stock,
                product=product,
                batch_number=batch_number,
                expiry_date=expiry_date,
                quantity=quantity,
                purchase_price=unit_purchase_price,
                mrp=unit_mrp,
                tax_percentage=tax_pct,
                total_amount=line_total,
            ))

            key = (product.id, batch_number)
            prev_units = old_batch_units.pop(key, 0)
            net_delta = quantity - prev_units

            if key in existing_batches:
                batch = existing_batches[key]
                _apply_purchase_stock_delta(batch, net_delta)
                batch.purchase_price = batch_purchase_price
                batch.mrp = batch_mrp
                batch.sale_price = batch_sale_price
                batch.expiry_date = expiry_date
                batch.updated_at = now_ts
                batches_to_update[batch.pk] = batch
            elif key in new_batches:
                batch = new_batches[key]
                batch.current_quantity = max(0, batch.current_quantity + quantity)
                batch.initial_quantity = max(0, batch.initial_quantity + quantity)
                batch.purchase_price = batch_purchase_price
                batch.mrp = batch_mrp
                batch.sale_price = batch_sale_price
                batch.expiry_date = expiry_date
            else:
                init_qty = max(0, quantity)
                new_batches[key] = StockBatch(
                    tenant=request.tenant,
                    product=product,
                    batch_number=batch_number,
                    expiry_date=expiry_date,
                    purchase_price=batch_purchase_price,
                    mrp=batch_mrp,
                    sale_price=batch_sale_price,
                    initial_quantity=init_qty,
                    current_quantity=init_qty,
                    created_at=now_ts,
                    updated_at=now_ts,
                )

        for (prod_id, b_num), prev_units in old_batch_units.items():
            batch = existing_batches.get((prod_id, b_num))
            if batch:
                _apply_purchase_stock_delta(batch, -prev_units)
                batch.updated_at = now_ts
                batches_to_update[batch.pk] = batch

        if opening_items_to_create:
            OpeningStockItem.objects.bulk_create(opening_items_to_create)
        if new_batches:
            StockBatch.objects.bulk_create(list(new_batches.values()))
        if batches_to_update:
            StockBatch.objects.bulk_update(
                batches_to_update.values(),
                [
                    'current_quantity',
                    'initial_quantity',
                    'purchase_price',
                    'mrp',
                    'sale_price',
                    'expiry_date',
                    'updated_at',
                ],
            )

    tenant_id = request.tenant.id
    try:
        from easypharma.views.reports import invalidate_stock_cache, invalidate_product_history_cache
        from easypharma.views.sales import invalidate_pos_cache
        invalidate_stock_cache(tenant_id)
        invalidate_pos_cache(tenant_id)
        for pid in affected_product_ids:
            invalidate_product_history_cache(tenant_id, pid)
    except Exception as exc:
        logger.warning('Opening stock saved but cache invalidation failed: %s', exc)

    return JsonResponse({
        'success': True,
        'stock_id': stock.id,
        'voucher_number': stock.voucher_number,
    })


@method_decorator(ensure_csrf_cookie, name='dispatch')
class PurchaseEntryView(LoginRequiredMixin,View):
    template_name = 'purchase/entry.html'
    
    def get(self, request, invoice_id=None):
        tenant_filter = Q(tenant=request.tenant) | Q(tenant__isnull=True)
        suppliers = Supplier.objects.filter(tenant=request.tenant).only('id', 'name', 'address').order_by('name')
        product_taxes = ProductTax.objects.filter(tenant=request.tenant)
        product_types = ProductType.objects.filter(tenant_filter).order_by('name')
        product_schedules = ProductSchedule.objects.filter(tenant_filter).order_by('schedule_name')
        drug_companies = DrugCompany.objects.filter(tenant_filter).order_by('company_name')
        product_contents = ProductContent.objects.filter(tenant_filter).order_by('content_name')
        
        edit_data = None
        if invoice_id:
            try:
                invoice = PurchaseInvoice.objects.select_related('supplier').get(id=invoice_id, tenant=request.tenant)
                items = []
                for item in invoice.items.select_related(
                    'product', 'product__product_schedule', 'product__product_type'
                ).all():
                    items.append({
                        'product_id': item.product.id,
                        'name': item.product.product_name,
                        'batch_number': item.batch_number,
                        'expiry_date': item.expiry_date.strftime('%Y-%m') if item.expiry_date else '',
                        'quantity': item.quantity,
                        'free_quantity': item.free_quantity,
                        'total_units': (item.quantity + item.free_quantity) * (item.product.conversion_factor or 1),
                        'purchase_price': float(item.purchase_price),
                        'tax_percentage': float(item.tax_percentage),
                        'discount_percentage': float(item.discount_percentage or 0),
                        'tax_amount': float(((item.quantity * float(item.purchase_price) * (1 - float(item.discount_percentage or 0)/100)) * float(item.tax_percentage)) / 100),
                        'mrp': float(item.mrp),
                        'sale_price': float(item.sale_price),
                        'total': float(item.total_amount),
                        'schedule_name': item.product.product_schedule.schedule_name if item.product.product_schedule else '',
                        'product_type_name': item.product.product_type.name if item.product.product_type else ''
                    })
                edit_data = {
                    'id': invoice.id,
                    'supplier_id': invoice.supplier.id if invoice.supplier else '',
                    'invoice_number': invoice.invoice_number,
                    'voucher_number': invoice.voucher_number,
                    'purchase_date': invoice.purchase_date.strftime('%Y-%m-%d') if invoice.purchase_date else '',
                    'items': items,
                    'discount_amount': float(invoice.discount_amount),
                    'discount_percentage': float(invoice.discount_percentage or 0),
                    'total_amount': float(invoice.total_amount or 0),
                    'payment_mode': invoice.payment_mode
                }
            except PurchaseInvoice.DoesNotExist:
                return redirect('purchase_list')
        edit_data = json.dumps(edit_data) if edit_data else None
        
        general_setup, _ = GeneralSetup.objects.get_or_create(tenant=request.tenant)
        
        return render(request, self.template_name, {
            'suppliers': suppliers,
            'product_types': product_types,
            'product_taxes': product_taxes,
            'product_type': product_types,
            'product_schedules': product_schedules,
            'drug_companies': drug_companies,
            'product_contents': product_contents,
            'edit_data': edit_data,
            'today': now().date(),
            'general_setup': general_setup
        })

    def post(self, request, invoice_id=None):
        try:
            data = json.loads(request.body)
            purchase_date_str = data.get('purchase_date')
            if purchase_date_str:
                from easypharma.utility.fy_helper import is_date_in_locked_fy
                try:
                    raw_purchase_date = str(purchase_date_str).split('T')[0].strip()
                    normalized_raw = re.sub(r'[/.\s]+', '-', raw_purchase_date)
                    if re.match(r'^\d{1,2}-\d{1,2}-\d{4}$', normalized_raw):
                        p_date = datetime.strptime(normalized_raw, '%d-%m-%Y').date()
                        data['purchase_date'] = p_date.strftime('%Y-%m-%d')
                    elif re.match(r'^\d{1,2}-\d{1,2}-\d{2}$', normalized_raw):
                        p_date = datetime.strptime(normalized_raw, '%d-%m-%y').date()
                        data['purchase_date'] = p_date.strftime('%Y-%m-%d')
                    else:
                        p_date = datetime.strptime(raw_purchase_date, '%Y-%m-%d').date()
                    if is_date_in_locked_fy(request.tenant, p_date):
                        return JsonResponse({
                            'error': f'Financial Year for purchase date {p_date.strftime("%d-%b-%Y")} is LOCKED (Frozen). No entries allowed.'
                        }, status=400)
                except ValueError:
                    return JsonResponse({'error': 'Invalid purchase date. Use dd-mm-yyyy format.'}, status=400)

            invoice_id = invoice_id or data.get('id') or data.get('invoice_id')
            with transaction.atomic():
                old_batch_units = {}
                stock_batches_to_update = {}
                if invoice_id:
                    invoice = PurchaseInvoice.objects.get(id=invoice_id, tenant=request.tenant)
                    
                    # Store previous batch units per (product_id, batch_number)
                    for old_item in invoice.items.select_related('product').all():
                        key = (old_item.product.id, old_item.batch_number)
                        units = (old_item.quantity + old_item.free_quantity) * old_item.product.conversion_factor
                        old_batch_units[key] = old_batch_units.get(key, 0) + units

                    invoice.items.all().delete()
                else:
                    invoice = PurchaseInvoice(tenant=request.tenant, user=request.user)

                # Resolve supplier (handles both online ID and offline-created supplier)
                supplier = None
                raw_supp_id = data.get('supplier_id')
                if raw_supp_id:
                    try:
                        supplier = Supplier.objects.filter(id=int(raw_supp_id), tenant=request.tenant).first()
                    except (ValueError, TypeError):
                        supplier = None
                if not supplier and data.get('supplier_name'):
                    supplier = Supplier.objects.filter(name__iexact=str(data['supplier_name']).strip(), tenant=request.tenant).first()
                    if not supplier:
                        supplier = Supplier.objects.create(
                            tenant=request.tenant,
                            name=str(data['supplier_name']).strip()
                        )
                if not supplier:
                    # Fallback to first tenant supplier if somehow unspecified
                    supplier = Supplier.objects.filter(tenant=request.tenant).first()
                    if not supplier:
                        supplier = Supplier.objects.create(tenant=request.tenant, name="General Supplier")

                # Prevent duplicate invoice numbers for the same supplier
                existing_qs = PurchaseInvoice.objects.filter(
                    tenant=request.tenant,
                    supplier=supplier,
                    invoice_number__iexact=str(data['invoice_number']).strip()
                )
                if invoice_id:
                    existing_qs = existing_qs.exclude(id=invoice_id)
                existing_invoice = existing_qs.first()
                if existing_invoice:
                    supp_name = existing_invoice.supplier.name if existing_invoice.supplier else 'this supplier'
                    v_num = existing_invoice.voucher_number or f'PV-{existing_invoice.id}'
                    p_dt = existing_invoice.purchase_date.strftime('%d-%m-%Y') if existing_invoice.purchase_date else 'N/A'
                    tot = float(existing_invoice.total_amount or 0)
                    return JsonResponse({
                        'error': f"Invoice #{data['invoice_number']} already exists for '{supp_name}' (Voucher: {v_num}, Date: {p_dt}, Amount: ₹{tot:,.2f}). Duplicate invoices are not allowed."
                    }, status=400)

                invoice.supplier = supplier
                invoice.invoice_number = data['invoice_number']
                invoice.purchase_date = data['purchase_date']
                invoice.sub_total = data['sub_total']
                invoice.tax_amount = data['tax_amount']
                invoice.discount_percentage = data.get('discount_percentage', 0)
                invoice.discount_amount = data.get('discount_amount', 0)
                invoice.payment_mode = data.get('payment_mode', 'Cash')
                invoice.total_amount = data['total_amount']

                applied_returns = data.get('applied_returns', [])
                total_credit_applied = sum(float(r['amount']) for r in applied_returns)
                if invoice.payment_mode == 'Cash':
                    invoice.paid_amount = invoice.total_amount
                else:
                    invoice.paid_amount += total_credit_applied

                 # ── Generate voucher number (new invoices only) ───────────────
                if not invoice_id or not invoice.voucher_number:
                    invoice.voucher_number = PurchaseInvoice.generate_voucher_number(
                        tenant=request.tenant,
                        purchase_date=data.get('purchase_date')
                    )

                invoice.save()

                product_ids = set()
                for item in data['items']:
                    try:
                        if item.get('product_id'):
                            product_ids.add(int(item['product_id']))
                    except (ValueError, TypeError):
                        pass
                products_by_id = Products.objects.filter(
                    id__in=product_ids,
                    tenant=request.tenant,
                ).in_bulk()
                products_by_name = {}
                purchase_items = []

                for item in data['items']:
                    prod_id = item.get('product_id')
                    product = None
                    if prod_id:
                        try:
                            product = products_by_id.get(int(prod_id))
                        except (ValueError, TypeError):
                            product = None
                    if not product and item.get('name'):
                        product_name = str(item['name']).strip()
                        product = products_by_name.get(product_name.casefold())
                        if not product:
                            product = Products.objects.filter(
                                product_name__iexact=product_name,
                                tenant=request.tenant,
                            ).first()
                            if product:
                                products_by_name[product_name.casefold()] = product
                    if not product and item.get('name'):
                        # Auto-create product for offline-entered items so sync never crashes
                        default_type = ProductType.objects.filter(Q(tenant=request.tenant) | Q(tenant__isnull=True)).first()
                        conv_factor = int(item.get('conversion_factor') or 1)
                        product = Products.objects.create(
                            tenant=request.tenant,
                            product_name=product_name,
                            product_packing=str(item.get('packing', '1')),
                            product_type=default_type,
                            conversion_factor=conv_factor
                        )
                        products_by_name[product_name.casefold()] = product
                    if not product:
                        raise Products.DoesNotExist(f"Product '{item.get('name') or prod_id}' not found.")
                    total_units = (int(item['quantity']) + int(item.get('free_quantity', 0))) * product.conversion_factor
                    
                    key = (product.id, item['batch_number'])
                    prev_units = old_batch_units.pop(key, 0)
                    net_delta = total_units - prev_units

                    # Create PurchaseItem record
                    purchase_items.append(PurchaseItem(
                        tenant=request.tenant,
                        purchase_invoice=invoice,
                        product=product,
                        batch_number=item['batch_number'],
                        expiry_date=item['expiry_date'] if '-' in item['expiry_date'] and len(item['expiry_date']) > 7 else item['expiry_date'] + "-01",
                        quantity=item['quantity'],
                        free_quantity=item.get('free_quantity', 0),
                        purchase_price=item['purchase_price'],
                        mrp=item['mrp'],
                        sale_price=item['sale_price'],
                        tax_percentage=item.get('tax_percentage', 0),
                        discount_percentage=item.get('discount_percentage', 0),
                        total_amount=item['total']
                    ))

                    # Update StockBatch with net_delta difference
                    batch, created = StockBatch.objects.get_or_create(
                        tenant=request.tenant,
                        product=product,
                        batch_number=item['batch_number'],
                        defaults={
                            'expiry_date': item['expiry_date'] if '-' in item['expiry_date'] and len(item['expiry_date']) > 7 else item['expiry_date'] + "-01",
                            'purchase_price': item['purchase_price'],
                            'mrp': item['mrp'],
                            'sale_price': item['sale_price'],
                            'initial_quantity': total_units,
                            'current_quantity': total_units
                        }
                    )
                    if not created:
                        _apply_purchase_stock_delta(batch, net_delta)
                        batch.purchase_price = item['purchase_price']
                        batch.mrp = item['mrp']
                        batch.sale_price = item['sale_price']
                        batch.expiry_date = item['expiry_date'] if '-' in item['expiry_date'] and len(item['expiry_date']) > 7 else item['expiry_date'] + "-01"
                        batch.updated_at = timezone.now()
                        stock_batches_to_update[batch.pk] = batch

                if purchase_items:
                    PurchaseItem.objects.bulk_create(purchase_items)

                # Revert stock for any batches completely removed from the invoice
                if old_batch_units:
                    old_product_ids = {product_id for product_id, _ in old_batch_units}
                    old_batch_numbers = {batch_number for _, batch_number in old_batch_units}
                    old_batches = {
                        (batch.product_id, batch.batch_number): batch
                        for batch in StockBatch.objects.select_for_update().filter(
                            tenant=request.tenant,
                            product_id__in=old_product_ids,
                            batch_number__in=old_batch_numbers,
                        )
                    }
                else:
                    old_batches = {}

                for (prod_id, b_num), prev_units in old_batch_units.items():
                    batch = old_batches.get((prod_id, b_num))
                    if batch:
                        _apply_purchase_stock_delta(batch, -prev_units)
                        batch.updated_at = timezone.now()
                        stock_batches_to_update[batch.pk] = batch

                if stock_batches_to_update:
                    StockBatch.objects.bulk_update(
                        stock_batches_to_update.values(),
                        [
                            'current_quantity',
                            'initial_quantity',
                            'purchase_price',
                            'mrp',
                            'sale_price',
                            'expiry_date',
                            'updated_at',
                        ],
                    )
                
                from easypharma.models.accounting import SupplierLedger, ExpiryReturn
                
                if invoice_id:
                    SupplierLedger.objects.filter(tenant=request.tenant, reference_number=invoice.invoice_number, transaction_type='Purchase').delete()

                for ret in applied_returns:
                    try:
                        exp_return = ExpiryReturn.objects.get(id=ret['return_id'], tenant=request.tenant)
                        if not exp_return.return_details:
                            exp_return.return_details = {}
                        if 'adjusted_invoices' not in exp_return.return_details:
                            exp_return.return_details['adjusted_invoices'] = []
                        
                        exp_return.return_details['adjusted_invoices'].append({
                            'id': invoice.id,
                            'amount': ret['amount']
                        })
                        exp_return.save()
                    except ExpiryReturn.DoesNotExist:
                        pass

                SupplierLedger.objects.create(
                    tenant=request.tenant,
                    supplier=supplier,
                    date=invoice.purchase_date,
                    transaction_type='Purchase',
                    reference_number=invoice.invoice_number,
                    debit=0,
                    credit=invoice.total_amount,
                    remarks="Purchase Invoice"
                )
                # ── Invalidate caches after successful purchase save ──
                try:
                    from easypharma.views.sales import invalidate_pos_cache
                    invalidate_pos_cache(request.tenant.id)
                except Exception as e:
                    logger.warning('Purchase saved but POS cache invalidation failed: %s', e)

                return JsonResponse({
                    'success': True,
                    'invoice_id': invoice.id,
                    'voucher_number': invoice.voucher_number,
                })

        except Exception as e:
            return JsonResponse({'success': False, 'error': str(e)}, status=400)

class PurchaseImportCSVView(View):
    def post(self, request):
        csv_file = request.FILES.get('csv_file')

        if not csv_file:
            return JsonResponse({'success': False, 'error': 'Please upload a CSV file.'}, status=400)


# Then continue with your existing code
        try:
            # Use the specialized parser we created for your CSV format
            data = process_csv_file(csv_file, request)
            return JsonResponse(data)

        except Exception as e:
            import traceback
            return JsonResponse({
                'success': False, 
                'error': str(e)
            })

def find_duplicate_purchase_invoice(tenant, invoice_number, supplier_id=None, invoice_id=None, supplier_name=None):
    """
    Reusable helper (DRY) to look up duplicate purchase invoice by number AND supplier.
    In retail and wholesale pharmacy, different suppliers can use the same invoice number (e.g. #3289).
    An invoice is ONLY a duplicate if it belongs to the SAME supplier.
    """
    if not invoice_number or not str(invoice_number).strip():
        return None

    qs = PurchaseInvoice.objects.filter(
        tenant=tenant,
        invoice_number__iexact=str(invoice_number).strip()
    ).select_related('supplier')

    if invoice_id:
        qs = qs.exclude(id=invoice_id)

    # 1. If supplier_id is provided, check strictly for this supplier
    if supplier_id:
        try:
            return qs.filter(supplier_id=int(supplier_id)).first()
        except (ValueError, TypeError):
            return None

    # 2. If supplier_name is provided, match strictly by supplier name
    if supplier_name and str(supplier_name).strip():
        sname = str(supplier_name).strip()
        matched = qs.filter(supplier__name__iexact=sname).first()
        if not matched:
            matched = qs.filter(supplier__name__icontains=sname).first()
        return matched

    # 3. If neither supplier_id nor supplier_name is provided, cannot determine duplicate
    return None


class CheckInvoiceNumberView(LoginRequiredMixin, View):
    """Live check: invoice number already used for this supplier."""
    def get(self, request):
        supplier_id = request.GET.get('supplier_id')
        supplier_name = request.GET.get('supplier_name', '').strip()
        invoice_number = request.GET.get('invoice_number', '').strip()
        invoice_id = request.GET.get('invoice_id')  # present only in edit mode

        inv = find_duplicate_purchase_invoice(
            tenant=request.tenant,
            invoice_number=invoice_number,
            supplier_id=supplier_id,
            invoice_id=invoice_id,
            supplier_name=supplier_name
        )

        if inv:
            return JsonResponse({
                'exists': True,
                'supplier_name': inv.supplier.name if inv.supplier else '',
                'supplier_id': inv.supplier_id,
                'invoice_number': inv.invoice_number,
                'voucher_number': inv.voucher_number or f'PV-{inv.id}',
                'purchase_date': inv.purchase_date.strftime('%d-%m-%Y') if inv.purchase_date else '',
                'total_amount': float(inv.total_amount or 0),
                'same_supplier': True
            })
        return JsonResponse({'exists': False})

class SupplierAutocomplete(LoginRequiredMixin,View):
    def get(self, request):
        query = request.GET.get('q', '')
        suppliers = Supplier.objects.filter(tenant=request.tenant, name__icontains=query)[:10]
        data = [{'id': s.id, 'name': s.name} for s in suppliers]
        return JsonResponse(data, safe=False)

class QuickCreateProductView(LoginRequiredMixin,View):
    """Inline product creation from CSV import."""
    def post(self, request):
        try:
            data = json.loads(request.body)
            product_name = data.get('product_name', '').strip()
            if not product_name:
                return JsonResponse({'success': False, 'error': 'Product name required'}, status=400)
            
            # Check if product already exists
            existing = Products.objects.filter(tenant=request.tenant, product_name__iexact=product_name).first()
            if existing:
                return JsonResponse({'success': True, 'product': {
                    'id': existing.id,
                    'name': existing.product_name
                }})
            
            # Get optional fields
            product_type = None
            if data.get('type_id'):
                try:
                    product_type = ProductType.objects.get(id=data.get('type_id'))
                except ProductType.DoesNotExist:
                    pass
            if not product_type:
                product_type = ProductType.objects.filter(Q(tenant=request.tenant) | Q(tenant__isnull=True)).first()
            
            schedule = None
            if data.get('schedule_id'):
                try:
                    schedule = ProductSchedule.objects.get(id=data.get('schedule_id'))
                except ProductSchedule.DoesNotExist:
                    pass
            
            company = None
            if data.get('company_id'):
                try:
                    company = DrugCompany.objects.get(id=data.get('company_id'))
                except DrugCompany.DoesNotExist:
                    pass
            
            # Create new product
            product = Products.objects.create(
                tenant=request.tenant,
                product_name=product_name,
                product_type=product_type,
                product_schedule=schedule,
                compny_name=company,
                product_packing=data.get('packing', ''),
                product_hsn_code=data.get('hsn', ''),
                conversion_factor=1
            )
            print("product name:",product.product_name)
            return JsonResponse({'success': True, 'product': {
                'id': product.id,
                'name': product.product_name
            }})
        except Exception as e:
            import traceback
            traceback.print_exc()
            return JsonResponse({'success': False, 'error': str(e)}, status=400)

class PurchaseListView(LoginRequiredMixin,View):
    template_name = 'purchase/list.html'
    ITEMS_PER_PAGE = 20

    def get(self, request):
        qs = (
            PurchaseInvoice.objects
            .filter(tenant=request.tenant)
            .select_related('supplier')
            .order_by('-voucher_number')
        )
        
        # ── Search: voucher no / supplier invoice no / supplier name ─────────
        search_query = request.GET.get('q', '').strip()
        if search_query:
            qs = qs.filter(
                Q(voucher_number__icontains=search_query) |
                Q(invoice_number__icontains=search_query) |
                Q(supplier__name__icontains=search_query)
            )
        
        # ── Date range filter ─────────────────────────────────────────────────
        date_from = request.GET.get('date_from', '').strip()
        date_to   = request.GET.get('date_to',   '').strip()
        if date_from:
            qs = qs.filter(purchase_date__gte=date_from)
        if date_to:
            qs = qs.filter(purchase_date__lte=date_to)

              # ── Payment mode filter ───────────────────────────────────────────────
        payment_filter = request.GET.get('payment_mode', '').strip()
        if payment_filter in ('Cash', 'Credit'):
            qs = qs.filter(payment_mode=payment_filter)
 
        # ── Pagination ────────────────────────────────────────────────────────
        paginator   = Paginator(qs, self.ITEMS_PER_PAGE)
        page_number = request.GET.get('page', 1)
        page_obj    = paginator.get_page(page_number)

        return render(request, self.template_name, 
            {'page_obj':page_obj,
            'invoices':       page_obj,        # alias so existing template tag works
            'search_query':   search_query,
            'date_from':      date_from,
            'date_to':        date_to,
            'payment_filter': payment_filter,
            'total_count':    paginator.count,
        })

    def delete(self, request, invoice_id):
        try:
            with transaction.atomic():
                invoice = PurchaseInvoice.objects.get(id=invoice_id, tenant=request.tenant)
                # When deleting an invoice, we must check if any items have been sold
                for item in invoice.items.all():
                    from easypharma.models.stock import StockBatch
                    batch = StockBatch.objects.filter(
                        tenant=request.tenant, 
                        product=item.product, 
                        batch_number=item.batch_number
                    ).first()
                    if batch:
                        if batch.current_quantity < batch.initial_quantity:
                            return JsonResponse({
                                'success': False,
                                'error': f"Cannot delete invoice. Batch {item.batch_number} for {item.product.product_name} has already been sold."
                            }, status=400)
                
                # Decrease stock
                for item in invoice.items.all():
                    from easypharma.models.stock import StockBatch
                    batch = StockBatch.objects.filter(
                        tenant=request.tenant, 
                        product=item.product, 
                        batch_number=item.batch_number
                    ).first()
                    if batch:
                        total_units = (item.quantity + item.free_quantity) * item.product.conversion_factor
                        batch.current_quantity -= total_units
                        batch.save()
                
                invoice.delete()
                return JsonResponse({'success': True})
        except Exception as e:
            return JsonResponse({'success': False, 'error': str(e)})


class SupplierWisePurchaseReportView(LoginRequiredMixin,View):
    template_name = 'purchase/supplier_report.html'

    def get(self, request):
        suppliers = Supplier.objects.filter(tenant=request.tenant)
        return render(request, self.template_name, {'suppliers': suppliers})


class SupplierReportDataView(LoginRequiredMixin,View):
    def get(self, request, supplier_id):
        # Support supplier_id == 0 => all suppliers
        try:
            if int(supplier_id) == 0:
                purchases = PurchaseInvoice.objects.filter(tenant=request.tenant)
            else:
                supplier = Supplier.objects.get(id=supplier_id, tenant=request.tenant)
                purchases = PurchaseInvoice.objects.filter(supplier=supplier, tenant=request.tenant)

            # Optional payment mode filter and date range filters
            payment_mode = request.GET.get('payment_mode', '').strip()
            if payment_mode in ('Cash', 'Credit'):
                purchases = purchases.filter(payment_mode=payment_mode)

            date_from = request.GET.get('date_from', '').strip()
            date_to = request.GET.get('date_to', '').strip()
            if date_from:
                purchases = purchases.filter(purchase_date__gte=date_from)
            if date_to:
                purchases = purchases.filter(purchase_date__lte=date_to)

            data = {
                'purchases': [
                    {
                        'id': p.id,
                        'invoice_number': p.invoice_number,
                        'supplier_name': p.supplier.name if p.supplier else '',
                        'payment_mode': p.payment_mode,
                        'date': str(p.purchase_date),
                        'total_amount': str(p.total_amount),
                        'items': [
                            {
                                'product_name': item.product.product_name,
                                'quantity': str(item.quantity),
                                'unit_price': str(item.purchase_price),
                                'mrp': str(item.mrp),
                                'batch_number': item.batch_number,
                                'expiry_date': str(item.expiry_date),
                                'tax_percentage': str(item.tax_percentage),
                                'total_amount': str(item.total_amount),
                            }
                            for item in p.items.all()
                        ]
                    }
                    for p in purchases
                ]
            }
            return JsonResponse(data)
        except Supplier.DoesNotExist:
            return JsonResponse({'purchases': []}, status=404)


# ========== PURCHASE BILL EXPORT ==========


def _get_filtered_purchases(request):
    """Helper — return a filtered purchase invoice queryset based on GET params."""
    qs = (
        PurchaseInvoice.objects
        .filter(tenant=request.tenant)
        .select_related('supplier')
        .prefetch_related('items__product')
        .order_by('-purchase_date', '-created_at')
    )

    search_query = request.GET.get('q', '').strip()
    if search_query:
        qs = qs.filter(
            Q(voucher_number__icontains=search_query) |
            Q(invoice_number__icontains=search_query) |
            Q(supplier__name__icontains=search_query)
        )

    date_from = request.GET.get('date_from', '').strip()
    date_to   = request.GET.get('date_to',   '').strip()
    if date_from:
        qs = qs.filter(purchase_date__gte=date_from)
    if date_to:
        qs = qs.filter(purchase_date__lte=date_to)

    payment_filter = request.GET.get('payment_mode', '').strip()
    if payment_filter in ('Cash', 'Credit'):
        qs = qs.filter(payment_mode=payment_filter)

    return qs


class PurchaseExportCSVView(LoginRequiredMixin,View):
    """Export filtered purchase list as CSV — includes all transaction line items."""

    def get(self, request):
        qs = _get_filtered_purchases(request)

        response = HttpResponse(content_type='text/csv')
        response['Content-Disposition'] = 'attachment; filename="purchase_bills.csv"'

        writer = csv.writer(response)
        # Header row
        writer.writerow([
            'Voucher No.', 'Purchase Date', 'Invoice No.', 'Supplier',
            'Payment Mode', 'Product Name', 'Packing',
            'Batch No.', 'Expiry Date', 'Qty', 'Free Qty',
            'Purchase Price (₹)', 'MRP (₹)', 'Sale Price (₹)',
            'GST %', 'Item Total (₹)',
            'Invoice Sub Total (₹)', 'Invoice GST (₹)',
            'Invoice Discount (₹)', 'Invoice Total (₹)',
        ])

        for invoice in qs:
            items = invoice.items.all()
            if items.exists():
                for item in items:
                    writer.writerow([
                        invoice.voucher_number or '—',
                        invoice.purchase_date.strftime('%d/%m/%Y') if invoice.purchase_date else '—',
                        invoice.invoice_number,
                        invoice.supplier.name if invoice.supplier else '—',
                        invoice.payment_mode,
                        item.product.product_name,
                        item.product.product_packing or '—',
                        item.batch_number,
                        'N/A' if item.expiry_date and item.expiry_date.year == 2099 else (item.expiry_date.strftime('%m/%Y') if item.expiry_date else '—'),
                        item.quantity,
                        item.free_quantity,
                        float(item.purchase_price),
                        float(item.mrp),
                        float(item.sale_price),
                        float(item.tax_percentage),
                        float(item.total_amount),
                        float(invoice.sub_total),
                        float(invoice.tax_amount),
                        float(invoice.discount_amount),
                        float(invoice.total_amount),
                    ])
            else:
                # Invoice with no items — write header row only
                writer.writerow([
                    invoice.voucher_number or '—',
                    invoice.purchase_date.strftime('%d/%m/%Y') if invoice.purchase_date else '—',
                    invoice.invoice_number,
                    invoice.supplier.name if invoice.supplier else '—',
                    invoice.payment_mode,
                    '—', '—', '—', '—', '—', '—', '—', '—', '—', '—', '—',
                    float(invoice.sub_total),
                    float(invoice.tax_amount),
                    float(invoice.discount_amount),
                    float(invoice.total_amount),
                ])

        return response


class PurchaseExportPDFView(LoginRequiredMixin,View):
    """Export filtered purchase list as PDF — all transaction data."""

    template_name = 'purchase/purchase_export_pdf.html'

    def get(self, request):
        qs = _get_filtered_purchases(request)

        invoices_data = []
        for invoice in qs:
            items = []
            for item in invoice.items.all():
                items.append({
                    'product_name': item.product.product_name,
                    'packing': item.product.product_packing or '—',
                    'batch_number': item.batch_number,
                    'expiry_date': 'N/A' if item.expiry_date and item.expiry_date.year == 2099 else (item.expiry_date.strftime('%m/%Y') if item.expiry_date else '—'),
                    'quantity': item.quantity,
                    'free_quantity': item.free_quantity,
                    'purchase_price': float(item.purchase_price),
                    'mrp': float(item.mrp),
                    'sale_price': float(item.sale_price),
                    'tax_percentage': float(item.tax_percentage),
                    'total_amount': float(item.total_amount),
                })
            invoices_data.append({
                'voucher_number': invoice.voucher_number or '—',
                'purchase_date': invoice.purchase_date.strftime('%d/%m/%Y') if invoice.purchase_date else '—',
                'invoice_number': invoice.invoice_number,
                'supplier_name': invoice.supplier.name if invoice.supplier else '—',
                'payment_mode': invoice.payment_mode,
                'sub_total': float(invoice.sub_total),
                'tax_amount': float(invoice.tax_amount),
                'discount_amount': float(invoice.discount_amount),
                'total_amount': float(invoice.total_amount),
                'items': items,
            })

        # Overall totals
        grand_total = sum(i['total_amount'] for i in invoices_data)
        grand_sub_total = sum(i['sub_total'] for i in invoices_data)
        grand_tax = sum(i['tax_amount'] for i in invoices_data)
        grand_discount = sum(i['discount_amount'] for i in invoices_data)

        context = {
            'invoices_data': invoices_data,
            'grand_total': grand_total,
            'grand_sub_total': grand_sub_total,
            'grand_tax': grand_tax,
            'grand_discount': grand_discount,
            'pharmacy': request.tenant,
            'date_from': request.GET.get('date_from', ''),
            'date_to': request.GET.get('date_to', ''),
            'search_query': request.GET.get('q', ''),
            'total_invoices': len(invoices_data),
        }

        return render_to_pdf(self.template_name, context, filename='purchase_bills.pdf')

class ProductBatchHistoryView(LoginRequiredMixin,View):
    def get(self, request):
        product_id = request.GET.get('product_id')
        if not product_id:
            return JsonResponse([], safe=False)
        
        from easypharma.models.general_setup import GeneralSetup
        setup = GeneralSetup.objects.filter(tenant=request.tenant).first()
        sale_type = setup.sale_type if setup else 'unit'
        
        batches = (
            StockBatch.objects
            .filter(tenant=request.tenant, product_id=product_id)
            .order_by('-expiry_date')
            .values('batch_number', 'expiry_date', 'mrp', 'purchase_price', 'current_quantity', 'product__conversion_factor')[:100]
        )
        result = [
            {
                'batch_number': b['batch_number'],
                'expiry_date':  b['expiry_date'].strftime('%Y-%m') if b['expiry_date'] else '',
                'mrp':          float(b['mrp'] or 0),
                'purchase_price': float(b['purchase_price'] or 0),
                'stock_quantity': int(b['current_quantity'] / (b.get('product__conversion_factor') or 1)) if sale_type == 'strip' else b['current_quantity'],
                'conversion_factor': 1 if sale_type == 'strip' else (b.get('product__conversion_factor') or 1),
            }
            for b in batches
        ]
        return JsonResponse(result, safe=False)


class SmartPurchaseSuggestPageView(LoginRequiredMixin,View):
    """Renders the HTML page."""
    template_name = 'purchase/purchase_suggestion.html'

    def get(self, request):
        return render(request, self.template_name)


class SmartPurchaseSuggestAPIView(LoginRequiredMixin, View):
    """
    Suggests products to purchase today based on:
    - Average daily sales calculated over the actual number of active sale days
      (not a fixed 30-day divisor, so new products with limited history are handled correctly)
    - Current stock vs projected need (avg_daily_sale * reorder_days)
    - Best supplier (lowest last purchase price = highest profit) vs last used supplier

    Supports pagination via ?page=<n>&page_size=<n> query params.
    No caching is applied — data is always computed fresh on each request.
    """

    DAYS_FOR_AVG = 30          # window to look back for sales history
    REORDER_DAYS = 7           # how many days of stock you want to maintain
    DEFAULT_PAGE_SIZE = 20
    MAX_PAGE_SIZE = 100

    def get(self, request):
        tenant = request.tenant

        cutoff_date = timezone.now() - timedelta(days=self.DAYS_FOR_AVG)

        # Step 1: Get total sold + first sale date per product within the window
        sales_data = (
            SaleItem.objects
            .filter(
                tenant=tenant,
                sale_invoice__created_at__gte=cutoff_date
            )
            .values('product_id')
            .annotate(
                total_sold=Sum('quantity'),
                first_sale_date=Min('sale_invoice__created_at')
            )
        )

        sales_map = {}
        for row in sales_data:
            days_active = (timezone.now() - row['first_sale_date']).days
            days_active = max(days_active, 1)  # avoid division by zero for same-day sales
            sales_map[row['product_id']] = {
                'total_sold': row['total_sold'],
                'days_active': days_active,
            }

        if not sales_map:
            return JsonResponse({
                'count': 0,
                'page': 1,
                'page_size': self.DEFAULT_PAGE_SIZE,
                'total_pages': 0,
                'has_next': False,
                'has_previous': False,
                'results': [],
            }, safe=False)

        # Step 2: Get current stock for these products
        products_qs = (
            Products.objects
            .filter(tenant=tenant, id__in=sales_map.keys())
            .annotate(total_stock=Sum('batches__current_quantity'))
        )

        suggestions = []

        for product in products_qs:
            total_stock = product.total_stock or 0

            data = sales_map.get(product.id)
            total_sold = data['total_sold']
            days_active = data['days_active']

            avg_daily_sale = total_sold / days_active
            projected_need = avg_daily_sale * self.REORDER_DAYS

            # Only suggest if current stock is less than projected need for reorder period
            if total_stock >= projected_need:
                continue

            reorder_qty = round(projected_need - total_stock)
            if reorder_qty <= 0:
                continue

            # ── Days remaining calculation ──────────────────────────────────
            # Kitne din ka stock bacha hai abhi
            if avg_daily_sale > 0:
                days_remaining = round(total_stock / avg_daily_sale, 1)
            else:
                days_remaining = 999  # effectively infinite / no sales data

            purchase_items = (
                PurchaseItem.objects
                .filter(tenant=tenant, product=product)
                .select_related('purchase_invoice', 'purchase_invoice__supplier')
                .order_by('-purchase_invoice__purchase_date')
            )

            # ── No purchase history ─────────────────────────────────────────
            if not purchase_items.exists():
                suggestions.append({
                    'id': product.id,
                    'name': product.product_name,
                    'packing': product.product_packing,
                    'conversion_factor': product.conversion_factor,
                    'total_stock': total_stock,
                    'avg_daily_sale': round(avg_daily_sale, 2),
                    'reorder_qty': reorder_qty,
                    'days_remaining': days_remaining,          # <-- NEW
                    'last_purchase': None,
                    'last_supplier': None,
                    'last_purchase_price': None,
                    'best_supplier': None,
                    'best_purchase_price': None,
                    'profit_difference': None,
                    'compare_reason': "No previous purchase history found for this product. Please select a supplier.",
                    'suggested_supplier': None,
                })
                continue

            last_item = purchase_items.first()
            last_supplier = last_item.purchase_invoice.supplier
            last_price = last_item.purchase_price
            last_date = last_item.purchase_invoice.purchase_date

            # ── Find best (cheapest) supplier from all past purchases ───────
            supplier_latest_prices = {}
            for item in purchase_items:
                supplier = item.purchase_invoice.supplier
                if supplier.id not in supplier_latest_prices:
                    supplier_latest_prices[supplier.id] = {
                        'supplier': supplier,
                        'purchase_price': item.purchase_price,
                        'purchase_date': item.purchase_invoice.purchase_date,
                    }

            best_entry = min(
                supplier_latest_prices.values(),
                key=lambda x: x['purchase_price']
            )
            best_supplier = best_entry['supplier']
            best_price = best_entry['purchase_price']

            profit_diff = last_price - best_price

            if best_supplier.id != last_supplier.id and profit_diff > 0:
                compare_reason = (
                    f"Last time you purchased from '{last_supplier.name}' at ₹{last_price}/unit. "
                    f"'{best_supplier.name}' offers it at ₹{best_price}/unit "
                    f"(₹{profit_diff} more profit per unit)."
                )
                suggested_supplier_data = {
                    'id': best_supplier.id,
                    'name': best_supplier.name,
                    'purchase_price': float(best_price),
                }
            else:
                compare_reason = f"'{last_supplier.name}' is already offering the best price (₹{last_price}/unit)."
                suggested_supplier_data = {
                    'id': last_supplier.id,
                    'name': last_supplier.name,
                    'purchase_price': float(last_price),
                }

            # ── Normal case ─────────────────────────────────────────────────
            suggestions.append({
                'id': product.id,
                'name': product.product_name,
                'packing': product.product_packing,
                'conversion_factor': product.conversion_factor,
                'total_stock': total_stock,
                'avg_daily_sale': round(avg_daily_sale, 2),
                'reorder_qty': reorder_qty,
                'days_remaining': days_remaining,              # <-- NEW
                'last_purchase': last_date.strftime('%Y-%m-%d') if last_date else None,
                'last_supplier': {
                    'id': last_supplier.id,
                    'name': last_supplier.name,
                },
                'last_purchase_price': float(last_price),
                'best_supplier': {
                    'id': best_supplier.id,
                    'name': best_supplier.name,
                },
                'best_purchase_price': float(best_price),
                'profit_difference': float(profit_diff),
                'compare_reason': compare_reason,
                'suggested_supplier': suggested_supplier_data,
            })

        # ── Sort: most urgent first (least days of stock remaining) ────────
        # CHANGED: was sorted by avg_daily_sale — now sorted by days_remaining
        suggestions.sort(key=lambda x: x['days_remaining'])

        # ── Pagination ──────────────────────────────────────────────────────
        try:
            page_number = int(request.GET.get('page', 1))
        except (TypeError, ValueError):
            page_number = 1

        try:
            page_size = int(request.GET.get('page_size', self.DEFAULT_PAGE_SIZE))
        except (TypeError, ValueError):
            page_size = self.DEFAULT_PAGE_SIZE

        page_size = max(1, min(page_size, self.MAX_PAGE_SIZE))

        paginator = Paginator(suggestions, page_size)
        page_number = max(1, min(page_number, paginator.num_pages or 1))
        page_obj = paginator.get_page(page_number)

        return JsonResponse({
            'count': paginator.count,
            'page': page_obj.number,
            'page_size': page_size,
            'total_pages': paginator.num_pages,
            'has_next': page_obj.has_next(),
            'has_previous': page_obj.has_previous(),
            'results': list(page_obj.object_list),
        }, safe=False)


class OpeningStockListView(LoginRequiredMixin, View):
    template_name = 'purchase/opening_list.html'
    partial_template_name = 'purchase/_opening_stock_table.html'  # NEW: table+pagination only
    ITEMS_PER_PAGE = 20

    def get(self, request):
        qs = OpeningStock.objects.filter(tenant=request.tenant).order_by('-voucher_number')

        search_query = request.GET.get('q', '').strip()
        if search_query:
            qs = qs.filter(voucher_number__icontains=search_query)

        date_from = request.GET.get('date_from', '').strip()
        date_to = request.GET.get('date_to', '').strip()
        if date_from:
            qs = qs.filter(opening_stock_date__gte=date_from)
        if date_to:
            qs = qs.filter(opening_stock_date__lte=date_to)

        paginator = Paginator(qs, self.ITEMS_PER_PAGE)
        page_obj = paginator.get_page(request.GET.get('page', 1))

        context = {
            'page_obj': page_obj,
            'opening_stocks': page_obj,
            'search_query': search_query,
            'date_from': date_from,
            'date_to': date_to,
            'total_count': paginator.count,
        }

        if request.headers.get('x-requested-with') == 'XMLHttpRequest':
            return render(request, self.partial_template_name, context)

        return render(request, self.template_name, context)


class OpeningStockEntryView(LoginRequiredMixin, View):
    template_name = 'purchase/opening_entry.html'

    def get(self, request, stock_id=None):
        products = []
        product_taxes = ProductTax.objects.filter(tenant=request.tenant)
        product_type = ProductType.objects.filter(tenant=request.tenant).order_by('name')
        product_schedules = ProductSchedule.objects.filter(Q(tenant=request.tenant) | Q(tenant__isnull=True))
        drug_companies = DrugCompany.objects.filter(Q(tenant=request.tenant) | Q(tenant__isnull=True))
        product_contents = ProductContent.objects.filter(Q(tenant=request.tenant) | Q(tenant__isnull=True)).order_by('content_name')
        general_setup, _ = GeneralSetup.objects.get_or_create(tenant=request.tenant)

        edit_data = None
        if stock_id:
            try:
                stock = OpeningStock.objects.get(id=stock_id, tenant=request.tenant)
                edit_data = _serialize_opening_stock_edit_data(stock)
            except OpeningStock.DoesNotExist:
                return redirect('opening_stock')

        return render(request, self.template_name, {
            'products': products,
            'product_taxes': product_taxes,
            'product_type': product_type,
            'product_schedules': product_schedules,
            'drug_companies': drug_companies,
            'product_contents': product_contents,
            'edit_data': json.dumps(edit_data).replace('</', '<\\/') if edit_data else None,
            'today': now().date(),
            'general_setup': general_setup,
        })

    def post(self, request, stock_id=None):
        try:
            data = json.loads(request.body)
            return _save_opening_stock(request, data, stock_id=stock_id)
        except Exception as e:
            logger.exception('OpeningStockEntryView post failed')
            return JsonResponse({'success': False, 'error': str(e)}, status=400)


class OpeningStockEditView(LoginRequiredMixin, View):
    template_name = 'purchase/opening_edit.html'

    def get(self, request, stock_id):
        try:
            stock = OpeningStock.objects.get(id=stock_id, tenant=request.tenant)
        except OpeningStock.DoesNotExist:
            return redirect('opening_stock')

        products = []
        product_taxes = ProductTax.objects.filter(tenant=request.tenant)
        product_type = ProductType.objects.filter(tenant=request.tenant).order_by('name')
        product_schedules = ProductSchedule.objects.filter(Q(tenant=request.tenant) | Q(tenant__isnull=True))
        drug_companies = DrugCompany.objects.filter(Q(tenant=request.tenant) | Q(tenant__isnull=True))
        product_contents = ProductContent.objects.filter(Q(tenant=request.tenant) | Q(tenant__isnull=True)).order_by('content_name')
        general_setup, _ = GeneralSetup.objects.get_or_create(tenant=request.tenant)

        edit_data = _serialize_opening_stock_edit_data(stock)

        return render(request, self.template_name, {
            'stock': stock,
            'products': products,
            'product_taxes': product_taxes,
            'product_schedules': product_schedules,
            'product_type': product_type,
            'drug_companies': drug_companies,
            'product_contents': product_contents,
            'edit_data': json.dumps(edit_data).replace('</', '<\\/'),
            'today': now().date(),
            'is_edit': True,
            'general_setup': general_setup,
        })

    def post(self, request, stock_id=None):
        try:
            data = json.loads(request.body)
            return _save_opening_stock(request, data, stock_id=stock_id)
        except Exception as e:
            logger.exception('OpeningStockEditView post failed')
            return JsonResponse({'success': False, 'error': str(e)}, status=400)


class OpeningStockDeleteView(LoginRequiredMixin, View):
    def delete(self, request, stock_id):
        try:
            with transaction.atomic():
                stock = OpeningStock.objects.get(id=stock_id, tenant=request.tenant)
                # Check if any items have already been sold
                product_ids = []
                for item in stock.items.all():
                    product_ids.append(item.product.id)
                    batch = StockBatch.objects.filter(
                        tenant=request.tenant, 
                        product=item.product, 
                        batch_number=item.batch_number
                    ).first()
                    if batch:
                        if batch.current_quantity < batch.initial_quantity:
                            return JsonResponse({
                                'success': False,
                                'error': f"Cannot delete opening stock. Batch {item.batch_number} for {item.product.product_name} has already been sold."
                            }, status=400)
                
                # Revert stock quantities from batches before deleting
                for item in stock.items.all():
                    batch = StockBatch.objects.filter(
                        tenant=request.tenant, 
                        product=item.product, 
                        batch_number=item.batch_number
                    ).first()
                    if batch:
                        quantity_units = int(item.quantity)
                        batch.current_quantity -= quantity_units
                        batch.initial_quantity -= quantity_units
                        if batch.current_quantity < 0:
                            batch.current_quantity = 0
                        if batch.initial_quantity < 0:
                            batch.initial_quantity = 0
                        batch.save()
                stock.delete()

                # Invalidate caches after successful delete
                try:
                    from easypharma.views.reports import invalidate_stock_cache, invalidate_product_history_cache
                    from easypharma.views.sales import invalidate_pos_cache
                    invalidate_stock_cache(request.tenant.id)
                    invalidate_pos_cache(request.tenant.id)
                    for pid in product_ids:
                        invalidate_product_history_cache(request.tenant.id, pid)
                except Exception:
                    pass

                return JsonResponse({'success': True})
        except OpeningStock.DoesNotExist:
            return JsonResponse({'success': False, 'error': 'Opening Stock record not found'}, status=404)
        except Exception as e:
            return JsonResponse({'success': False, 'error': str(e)}, status=400)


class DiscardExpiredBatchView(LoginRequiredMixin, View):
    def post(self, request):
        try:
            import json
            from datetime import date
            data = json.loads(request.body)
            action = data.get('action')
            tenant_id = request.tenant.id
            
            if action == 'clear_all':
                today = date.today()
                updated_count = StockBatch.objects.filter(
                    tenant=request.tenant,
                    expiry_date__lt=today,
                    current_quantity__gt=0
                ).update(current_quantity=0)
                
                # Invalidate POS and Stock reports cache
                try:
                    from easypharma.views.sales import invalidate_pos_cache
                    from easypharma.views.reports import invalidate_stock_cache
                    invalidate_pos_cache(tenant_id)
                    invalidate_stock_cache(tenant_id)
                except Exception:
                    pass
                
                return JsonResponse({
                    'success': True,
                    'message': f'Successfully removed {updated_count} expired batch(es) from stock.'
                })
                
            batch_id = data.get('batch_id')
            if not batch_id:
                return JsonResponse({'success': False, 'error': 'Batch ID is required'}, status=400)
                
            batch = StockBatch.objects.get(id=batch_id, tenant=request.tenant)
            batch.current_quantity = 0
            batch.save()
            
            # Invalidate POS and Stock reports cache
            try:
                from easypharma.views.sales import invalidate_pos_cache
                from easypharma.views.reports import invalidate_stock_cache
                invalidate_pos_cache(tenant_id)
                invalidate_stock_cache(tenant_id)
            except Exception:
                pass
                
            return JsonResponse({'success': True, 'message': 'Expired batch removed successfully.'})
        except StockBatch.DoesNotExist:
            return JsonResponse({'success': False, 'error': 'Batch not found'}, status=404)
        except Exception as e:
            return JsonResponse({'success': False, 'error': str(e)}, status=400)


from django.shortcuts import get_object_or_404
class StockDiscardView(LoginRequiredMixin, View):
    template_name = 'purchase/stock_discard.html'

    def get(self, request):
        discards = StockDiscard.objects.filter(tenant=request.tenant).select_related('product').order_by('-discard_date', '-created_at')
        active_batches = StockBatch.objects.filter(
            tenant=request.tenant, current_quantity__gt=0
        ).select_related('product').order_by('product__product_name', 'expiry_date')
        
        return render(request, self.template_name, {
            'discards': discards,
            'active_batches': active_batches,
            'today': timezone.now().date()
        })

    def post(self, request):
        try:
            import json
            from django.db import transaction
            data = json.loads(request.body)
            
            # Check if this is a multi-item voucher submission
            items = data.get('items', [])
            discard_date = data.get('discard_date')
            remarks = data.get('remarks', '')
            
            if items:
                with transaction.atomic():
                    for item in items:
                        batch_id = item.get('batch_id')
                        quantity = int(item.get('quantity', 0))
                        
                        if not batch_id or quantity <= 0:
                            return JsonResponse({'success': False, 'error': 'Invalid batch or quantity in items'}, status=400)
                            
                        batch = get_object_or_404(StockBatch, id=batch_id, tenant=request.tenant)
                        
                        if batch.current_quantity < quantity:
                            return JsonResponse({
                                'success': False, 
                                'error': f'Insufficient stock for {batch.product.product_name} (Batch {batch.batch_number}). Available: {batch.current_quantity}'
                            }, status=400)
                            
                        batch.current_quantity -= quantity
                        batch.save()
                        
                        StockDiscard.objects.create(
                            tenant=request.tenant,
                            product=batch.product,
                            batch_number=batch.batch_number,
                            quantity=quantity,
                            discard_date=discard_date,
                            remarks=remarks
                        )
                
                # Invalidate POS and Stock reports cache
                try:
                    tenant_id = request.tenant.id
                    from easypharma.views.sales import invalidate_pos_cache
                    from easypharma.views.reports import invalidate_stock_cache
                    invalidate_pos_cache(tenant_id)
                    invalidate_stock_cache(tenant_id)
                except Exception:
                    pass
                    
                return JsonResponse({'success': True})
            
            else:
                # Fallback for single item discard/editing
                batch_id = data.get('batch_id')
                quantity = int(data.get('quantity', 0))
                discard_id = data.get('discard_id')
                
                if not batch_id or quantity <= 0:
                    return JsonResponse({'success': False, 'error': 'Invalid batch or quantity'}, status=400)
                
                batch = get_object_or_404(StockBatch, id=batch_id, tenant=request.tenant)
                
                with transaction.atomic():
                    if discard_id:
                        discard = get_object_or_404(StockDiscard, id=discard_id, tenant=request.tenant)
                        # Revert old quantity
                        old_batch = StockBatch.objects.filter(
                            tenant=request.tenant, product=discard.product, batch_number=discard.batch_number
                        ).first()
                        if old_batch:
                            old_batch.current_quantity += discard.quantity
                            old_batch.save()
                        
                        # Check and deduct new quantity
                        batch = StockBatch.objects.get(id=batch.id, tenant=request.tenant)
                        if batch.current_quantity < quantity:
                            # Revert old batch changes to prevent corruption in case of error
                            if old_batch:
                                old_batch.current_quantity -= discard.quantity
                                old_batch.save()
                            return JsonResponse({'success': False, 'error': f'Insufficient stock in batch. Available: {batch.current_quantity}'}, status=400)
                        
                        batch.current_quantity -= quantity
                        batch.save()
                        
                        discard.product = batch.product
                        discard.batch_number = batch.batch_number
                        discard.quantity = quantity
                        discard.discard_date = discard_date
                        discard.remarks = remarks
                        discard.save()
                    else:
                        if batch.current_quantity < quantity:
                            return JsonResponse({'success': False, 'error': f'Insufficient stock in batch. Available: {batch.current_quantity}'}, status=400)
                        
                        batch.current_quantity -= quantity
                        batch.save()
                        
                        StockDiscard.objects.create(
                            tenant=request.tenant,
                            product=batch.product,
                            batch_number=batch.batch_number,
                            quantity=quantity,
                            discard_date=discard_date,
                            remarks=remarks
                        )
                
                # Invalidate POS and Stock reports cache
                try:
                    tenant_id = request.tenant.id
                    from easypharma.views.sales import invalidate_pos_cache
                    from easypharma.views.reports import invalidate_stock_cache
                    invalidate_pos_cache(tenant_id)
                    invalidate_stock_cache(tenant_id)
                except Exception:
                    pass
                    
                return JsonResponse({'success': True})
        except Exception as e:
            return JsonResponse({'success': False, 'error': str(e)}, status=400)


class StockDiscardDeleteView(LoginRequiredMixin, View):
    def delete(self, request, discard_id):
        try:
            with transaction.atomic():
                discard = get_object_or_404(StockDiscard, id=discard_id, tenant=request.tenant)
                # Revert stock quantity
                batch = StockBatch.objects.filter(
                    tenant=request.tenant, product=discard.product, batch_number=discard.batch_number
                ).first()
                if batch:
                    batch.current_quantity += discard.quantity
                    batch.save()
                discard.delete()
                
                # Invalidate POS and Stock reports cache
                try:
                    tenant_id = request.tenant.id
                    from easypharma.views.sales import invalidate_pos_cache
                    from easypharma.views.reports import invalidate_stock_cache
                    invalidate_pos_cache(tenant_id)
                    invalidate_stock_cache(tenant_id)
                except Exception:
                    pass

                return JsonResponse({'success': True})
        except Exception as e:
            return JsonResponse({'success': False, 'error': str(e)}, status=400)


from easypharma.models.purchase_scan_log import PurchaseScanLog
from easypharma.utility.purchase_ocr_service import extract_purchase_bill_data
from easypharma.utility.purchase_import import find_product, find_product_in_cache, build_product_cache, parse_expiry
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import csrf_exempt

@method_decorator(csrf_exempt, name='dispatch')
class PurchaseScanAPI(LoginRequiredMixin, View):
    def post(self, request):
        if not request.tenant:
            return JsonResponse({'success': False, 'error': 'No Pharmacy detected!'})
            
        # 1. Check daily limit
        today_start = timezone.now().replace(hour=0, minute=0, second=0, microsecond=0)
        scans_today = PurchaseScanLog.objects.filter(
            tenant=request.tenant,
            created_at__gte=today_start
        ).count()
        
        limit = request.tenant.max_daily_scans
        if scans_today >= limit:
            return JsonResponse({
                'success': False, 
                'error': f'Daily bill scan limit of {limit} reached! Please upgrade your subscription plan.'
            })
            
        # 2. Get uploaded files (support single or multiple files)
        bill_files = request.FILES.getlist('bill_images')
        if not bill_files:
            single_file = request.FILES.get('bill_image')
            if single_file:
                bill_files = [single_file]
                
        if not bill_files:
            return JsonResponse({'success': False, 'error': 'No bill image files uploaded.'})
            
        # 3. Call service to parse each image page and combine them
        parsed_items_combined = []
        parsed_supplier_name = None
        parsed_invoice_number = None
        parsed_purchase_date = None
        parsed_payment_mode = 'Cash'

        try:
            for idx, file in enumerate(bill_files):
                parsed_page = extract_purchase_bill_data(file)
                page_items = parsed_page.get('items', [])
                parsed_items_combined.extend(page_items)
                
                # Use metadata from the first page that contains them
                if not parsed_supplier_name and parsed_page.get('supplier_name'):
                    parsed_supplier_name = parsed_page.get('supplier_name')
                if not parsed_invoice_number and parsed_page.get('invoice_number'):
                    parsed_invoice_number = parsed_page.get('invoice_number')
                if not parsed_purchase_date and parsed_page.get('purchase_date'):
                    parsed_purchase_date = parsed_page.get('purchase_date')
                if parsed_payment_mode == 'Cash' and parsed_page.get('payment_mode') == 'Credit':
                    parsed_payment_mode = 'Credit'
            
            parsed_data = {
                'supplier_name': parsed_supplier_name,
                'invoice_number': parsed_invoice_number,
                'purchase_date': parsed_purchase_date,
                'payment_mode': parsed_payment_mode,
                'items': parsed_items_combined
            }
        except ValueError as ve:
            logger.warning(f"AI Scan validation error: {ve}")
            return JsonResponse({'success': False, 'error': str(ve)})
        except Exception as e:
            logger.error(f"AI Scan failed internally: {str(e)}", exc_info=True)
            return JsonResponse({'success': False, 'error': 'AI Scanner could not read this bill image at the moment. Please ensure the photo is clear, flat, and try again in a few moments.'})
            
        # 4. Success: Log the scan
        PurchaseScanLog.objects.create(
            tenant=request.tenant,
            user=request.user
        )
        
        # 5. Try to match supplier
        supplier_name = parsed_data.get('supplier_name')
        matched_supplier_id = None
        if supplier_name:
            supplier_name_clean = supplier_name.strip()
            # Match supplier by name containing the extracted supplier name
            supplier = Supplier.objects.filter(
                tenant=request.tenant,
                name__icontains=supplier_name_clean
            ).first()
            if supplier:
                matched_supplier_id = supplier.id
                
        # 6. Match extracted medicines with database Products using in-memory cache
        extracted_items = parsed_data.get('items', [])
        matched_items = []
        missing_products = []
        product_cache = build_product_cache(request.tenant)
        
        for idx, item in enumerate(extracted_items, start=1):
            name = (item.get('name') or '').strip()
            batch_number = (item.get('batch_number') or '').strip().upper()
            expiry_raw = (item.get('expiry_date') or '').strip()
            
            # Expiry date parsing
            expiry_date = parse_expiry(expiry_raw)
            if expiry_date and len(expiry_date) == 7:
                expiry_date = expiry_date + '-01'
            
            raw_qty = item.get('quantity')
            if raw_qty is None:
                raw_qty = item.get('qty') or item.get('quant') or 0
            try:
                quantity = int(round(float(str(raw_qty).replace(',', '').strip())))
            except (ValueError, TypeError):
                quantity = 0
                
            raw_free = item.get('free_quantity')
            if raw_free is None:
                raw_free = item.get('free_qty') or item.get('freeQty') or item.get('free') or 0
            try:
                free_quantity = int(round(float(str(raw_free).replace(',', '').strip())))
            except (ValueError, TypeError):
                free_quantity = 0
                
            try:
                purchase_price = float(str(item.get('purchase_price') or item.get('price') or item.get('rate') or item.get('pur_rate') or 0.0).replace(',', '').strip())
            except (ValueError, TypeError):
                purchase_price = 0.0
                
            try:
                mrp = float(str(item.get('mrp') or 0.0).replace(',', '').strip())
            except (ValueError, TypeError):
                mrp = 0.0
                
            try:
                tax_percentage = float(str(item.get('tax_percentage') or 12.0).replace('%', '').strip())
            except (ValueError, TypeError):
                tax_percentage = 12.0

            # Calculate amount (base subtotal) and total (with GST) like manual entry
            amount = quantity * purchase_price  # base amount before GST
            tax_amt = amount * (tax_percentage / 100.0)
            total_with_gst = amount + tax_amt

            # Find product in db via memory cache
            product = find_product_in_cache(product_cache, name) if name else None
            if not product and name:
                product = find_product(request.tenant, name)
            if product:
                tax_rate = getattr(getattr(product, 'product_tax', None), 'tax_rate', tax_percentage)
                cf = getattr(product, 'conversion_factor', 1) or 1
                unit_sale_price = round(mrp / cf, 2) if cf > 1 else mrp
                matched_items.append({
                    'product_id': product.id,
                    'name': product.product_name,
                    'packing': getattr(product, 'product_packing', ''),
                    'conversion_factor': cf,
                    'batch_number': batch_number,
                    'expiry_date': expiry_date,
                    'quantity': quantity,
                    'free_quantity': free_quantity,
                    'total_units': (quantity + free_quantity) * cf,
                    'purchase_price': purchase_price,
                    'tax_percentage': float(tax_rate),
                    'tax_amount': amount * float(tax_rate) / 100.0,
                    'mrp': mrp,
                    'sale_price': unit_sale_price,
                    'amount': amount,
                    'total': amount + (amount * float(tax_rate) / 100.0),
                })
            else:
                missing_products.append({
                    'row': idx,
                    'product': name,
                    'batch_number': batch_number,
                    'expiry_date': expiry_date,
                    'quantity': quantity,
                    'free_quantity': free_quantity,
                    'purchase_price': purchase_price,
                    'mrp': mrp,
                    'tax_percentage': tax_percentage,
                    'amount': amount,
                    'total': total_with_gst,
                })
                
        # 7. Check if invoice number is duplicate for this supplier (DRY helper)
        invoice_number = parsed_data.get('invoice_number')
        is_duplicate = False
        duplicate_details = None
        if invoice_number and (matched_supplier_id or supplier_name):
            dup_inv = find_duplicate_purchase_invoice(
                tenant=request.tenant,
                invoice_number=invoice_number,
                supplier_id=matched_supplier_id,
                supplier_name=supplier_name
            )
            if dup_inv:
                is_duplicate = True
                duplicate_details = {
                    'supplier_name': dup_inv.supplier.name if dup_inv.supplier else '',
                    'invoice_number': dup_inv.invoice_number,
                    'voucher_number': dup_inv.voucher_number or f'PV-{dup_inv.id}',
                    'purchase_date': dup_inv.purchase_date.strftime('%d-%m-%Y') if dup_inv.purchase_date else '',
                    'total_amount': float(dup_inv.total_amount or 0)
                }

        return JsonResponse({
            'success': True,
            'scans_today': scans_today + 1,
            'max_scans': limit,
            'supplier_id': matched_supplier_id,
            'supplier_name': supplier_name,
            'invoice_number': invoice_number,
            'purchase_date': parsed_data.get('purchase_date'),
            'payment_mode': parsed_data.get('payment_mode') or 'Cash',
            'items': matched_items,
            'missing_products': missing_products,
            'is_duplicate': is_duplicate,
            'duplicate_details': duplicate_details
        })


@method_decorator(csrf_exempt, name='dispatch')
class UpdateStockBatchView(LoginRequiredMixin, View):
    def post(self, request):
        try:
            import json
            from decimal import Decimal
            data = json.loads(request.body)
            batch_id = data.get('batch_id')
            new_batch_number = data.get('batch_number', '').strip()
            new_expiry_raw = data.get('expiry_date', '').strip()
            new_mrp = data.get('mrp')
            new_sale_price = data.get('sale_price')
            new_quantity = data.get('current_quantity')
            
            if not batch_id or not new_batch_number or not new_expiry_raw:
                return JsonResponse({'success': False, 'error': 'Missing required fields'}, status=400)
                
            from easypharma.utility.purchase_import import parse_expiry
            new_expiry_date = parse_expiry(new_expiry_raw)
            if not new_expiry_date:
                return JsonResponse({'success': False, 'error': 'Invalid expiry date format. Use MM/YY or MM/YYYY or DD/MM/YYYY'}, status=400)
                
            if new_expiry_date and len(new_expiry_date) == 7:
                new_expiry_date = new_expiry_date + '-01'
                
            from django.db import transaction
            from easypharma.models.stock import StockBatch
            from easypharma.models.purchase_invoice import PurchaseItem
            from easypharma.models.sales import SaleItem
            from easypharma.views.reports import invalidate_stock_cache, invalidate_daily_sale_cache
            from easypharma.views.sales import invalidate_pos_cache
            
            with transaction.atomic():
                batch = get_object_or_404(StockBatch, id=batch_id, tenant=request.tenant)
                old_batch_number = batch.batch_number
                old_expiry_date = batch.expiry_date
                message = 'Batch details updated successfully'
                
                # Check if new batch number exists for the same product in another record
                existing_batch = None
                if old_batch_number != new_batch_number:
                    existing_batch = StockBatch.objects.filter(
                        tenant=request.tenant,
                        product=batch.product,
                        batch_number=new_batch_number
                    ).exclude(id=batch.id).first()

                    if existing_batch:
                        # Merge quantities and update references
                        if new_quantity is not None and str(new_quantity).strip() != '':
                            existing_batch.current_quantity = int(new_quantity)
                        else:
                            existing_batch.current_quantity += batch.current_quantity
                        existing_batch.expiry_date = new_expiry_date
                        if new_mrp is not None and str(new_mrp).strip() != '':
                            existing_batch.mrp = Decimal(str(new_mrp))
                        if new_sale_price is not None and str(new_sale_price).strip() != '':
                            existing_batch.sale_price = Decimal(str(new_sale_price))
                        existing_batch.save()
                        batch.delete()
                        message = 'Batch merged and updated successfully'
                if existing_batch is None:
                    batch.batch_number = new_batch_number
                    batch.expiry_date = new_expiry_date
                    if new_mrp is not None and str(new_mrp).strip() != '':
                        batch.mrp = Decimal(str(new_mrp))
                    if new_sale_price is not None and str(new_sale_price).strip() != '':
                        batch.sale_price = Decimal(str(new_sale_price))
                    if new_quantity is not None and str(new_quantity).strip() != '':
                        batch.current_quantity = int(new_quantity)
                    batch.save()
                
                # Keep invoice references aligned with the renamed batch.
                PurchaseItem.objects.filter(
                    purchase_invoice__tenant=request.tenant,
                    product=batch.product,
                    batch_number=old_batch_number,
                    expiry_date=old_expiry_date
                ).update(
                    batch_number=new_batch_number,
                    expiry_date=new_expiry_date
                )
                SaleItem.objects.filter(
                    sale_invoice__tenant=request.tenant,
                    product=batch.product,
                    batch_number=old_batch_number,
                    expiry_date=old_expiry_date
                ).update(
                    batch_number=new_batch_number,
                    expiry_date=new_expiry_date
                )

            # Invalidate only after commit so a concurrent report cannot cache old data
            # under the new stock-report cache version.
            invalidate_stock_cache(request.tenant.id)
            invalidate_daily_sale_cache(request.tenant.id)
            invalidate_pos_cache(request.tenant.id)
            return JsonResponse({'success': True, 'message': message})
        except Exception as e:
            return JsonResponse({'success': False, 'error': str(e)}, status=400)

    def put(self, request):
        return self.post(request)

    def patch(self, request):
        return self.post(request)


from easypharma.utility.purchase_ocr_service import extract_opening_stock_data

@method_decorator(csrf_exempt, name='dispatch')
class OpeningStockScanAPI(LoginRequiredMixin, View):
    def post(self, request):
        if not request.tenant:
            return JsonResponse({'success': False, 'error': 'No Pharmacy detected!'})
            
        # 1. Check daily limit
        today_start = timezone.now().replace(hour=0, minute=0, second=0, microsecond=0)
        scans_today = PurchaseScanLog.objects.filter(
            tenant=request.tenant,
            created_at__gte=today_start
        ).count()
        
        limit = request.tenant.max_daily_scans
        if scans_today >= limit:
            return JsonResponse({
                'success': False, 
                'error': f'Daily scan limit of {limit} reached! Please upgrade your subscription plan.'
            })
            
        # 2. Get uploaded file(s)
        stock_files = request.FILES.getlist('stock_images')
        if not stock_files:
            single_file = request.FILES.get('stock_image')
            if single_file:
                stock_files = [single_file]
                
        if not stock_files:
            return JsonResponse({'success': False, 'error': 'No image file uploaded.'})
            
        # 3. Call AI service to parse each image page
        parsed_items_combined = []

        try:
            for idx, file in enumerate(stock_files):
                parsed_page = extract_opening_stock_data(file)
                page_items = parsed_page.get('items', [])
                parsed_items_combined.extend(page_items)
            
            parsed_data = {
                'items': parsed_items_combined
            }
        except ValueError as ve:
            return JsonResponse({'success': False, 'error': str(ve)})
        except Exception as e:
            return JsonResponse({'success': False, 'error': f'AI Scanning failed: {str(e)}'})
            
        # 4. Success: Log the scan
        PurchaseScanLog.objects.create(
            tenant=request.tenant,
            user=request.user
        )
        
        # 5. Match extracted medicines with database Products
        extracted_items = parsed_data.get('items', [])
        matched_items = []
        missing_products = []
        
        for idx, item in enumerate(extracted_items, start=1):
            name = (item.get('name') or '').strip()
            batch_number = (item.get('batch_number') or 'OPENING').strip().upper()
            expiry_raw = (item.get('expiry_date') or '').strip()
            
            # Expiry date parsing
            expiry_date = parse_expiry(expiry_raw)
            if expiry_date and len(expiry_date) == 7:
                expiry_date = expiry_date + '-01'
            
            raw_qty = item.get('quantity')
            if raw_qty is None:
                raw_qty = item.get('qty') or 0
            try:
                quantity = int(round(float(str(raw_qty).replace(',', '').strip())))
            except (ValueError, TypeError):
                quantity = 0
                
            try:
                mrp = float(str(item.get('mrp') or 0.0).replace(',', '').strip())
            except (ValueError, TypeError):
                mrp = 0.0

            try:
                purchase_price = float(str(item.get('purchase_price') or mrp).replace(',', '').strip())
            except (ValueError, TypeError):
                purchase_price = mrp
                
            try:
                tax_percentage = float(str(item.get('tax_percentage') or 5.0).replace('%', '').strip())
            except (ValueError, TypeError):
                tax_percentage = 5.0

            subtotal = quantity * purchase_price
            tax_amount = subtotal * (tax_percentage / 100.0)
            total = subtotal + tax_amount

            # Find product in db
            product = find_product(request.tenant, name)
            if product:
                tax_rate = getattr(getattr(product, 'product_tax', None), 'tax_rate', tax_percentage)
                matched_items.append({
                    'product_id': product.id,
                    'name': product.product_name,
                    'packing': getattr(product, 'product_packing', ''),
                    'conversion_factor': getattr(product, 'conversion_factor', 1),
                    'batch_number': batch_number,
                    'expiry_date': expiry_date,
                    'quantity': quantity,
                    'purchase_price': purchase_price,
                    'tax_percentage': float(tax_rate),
                    'tax_amount': (purchase_price * quantity) * float(tax_rate) / 100.0,
                    'mrp': mrp,
                    'total': total,
                })
            else:
                missing_products.append({
                    'row': idx,
                    'product': name,
                    'batch_number': batch_number,
                    'expiry_date': expiry_date,
                    'quantity': quantity,
                    'purchase_price': purchase_price,
                    'mrp': mrp,
                    'tax_percentage': tax_percentage,
                    'amount': subtotal,
                    'total': total,
                })

        return JsonResponse({
            'success': True,
            'scans_today': scans_today + 1,
            'max_scans': limit,
            'items': matched_items,
            'missing_products': missing_products
        })
