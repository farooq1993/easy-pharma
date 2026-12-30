import logging
from decimal import Decimal, ROUND_HALF_UP
from django.views import View
from django.utils import timezone
from django.shortcuts import render, redirect, get_object_or_404
from django.http import Http404, JsonResponse
from django.contrib import messages
from django.db import IntegrityError, transaction
from django.contrib.auth.mixins import LoginRequiredMixin
from django.db.models import F, Q, Sum, Count, Window
from django.db.models.functions import RowNumber
from django.core.cache import cache
from easypharma.models.general_setup import GeneralSetup
from easypharma.models.stock import StockBatch
from easypharma.models.Items import Products
from easypharma.models.print_setup import PrintSetup
from easypharma.models.sales import (SaleInvoice, SaleItem,
                                    Customer, SalesReturn, SalesReturnItem,PrescriptionReminder)
# from django.http import HttpResponse
# from easypharma.utils.raw_print import print_raw

import json
import re
from datetime import datetime, date, timedelta
from urllib.parse import quote_plus

from easypharma.models.Items import Products, ProductTax
from easypharma.models.doctor import DoctorModel #DoctorModel

logger = logging.getLogger(__name__)

# ── POS cache helpers ──────────────────────────────────────────
POS_CACHE_TIMEOUT = 180  # 3 minutes
POS_PATIENT_CACHE_TIMEOUT = 2 * 24 * 60 * 60


def calculate_sale_summary(sub_total, tax_amount, discount_amount=0):
    """Return exact money breakdown without forcing whole-rupee rounding.

    The POS UI was rounding the grand total via Math.round(), which caused a
    mismatch between the displayed subtotal + GST and the final invoice total.
    For GST invoices we must keep the exact decimal total and store any tiny
    round-off separately when required.
    """
    sub_total = Decimal(str(sub_total or 0))
    tax_amount = Decimal(str(tax_amount or 0))
    discount_amount = Decimal(str(discount_amount or 0))

    gross = sub_total + tax_amount
    if gross > 0 and discount_amount > 0:
        discount_ratio = discount_amount / gross
        sub_total = sub_total * (Decimal('1') - discount_ratio)
        tax_amount = tax_amount * (Decimal('1') - discount_ratio)

    exact_total = (sub_total + tax_amount).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
    round_off = (exact_total - (sub_total + tax_amount)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)

    return {
        'sub_total': sub_total.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP),
        'tax_amount': tax_amount.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP),
        'total_amount': exact_total,
        'round_off': round_off,
    }


def _pos_search_version(tenant_id):
    """Return current search-cache version for this tenant (create if absent)."""
    version_key = f'pos_search_v:{tenant_id}'
    version = cache.get(version_key)
    if version is None:
        cache.set(version_key, 1, timeout=None)  # never expires on its own
        version = 1
    return version

def _pos_products_cache_key(tenant_id):
    return f'pos_products:{tenant_id}'

def _pos_customers_cache_key(tenant_id):
    return f'pos_customers:{tenant_id}'

def _pos_patient_directory_cache_key(tenant_id):
    return f'pos_patient_directory_v3:{tenant_id}'

def invalidate_pos_patient_directory_cache(tenant_id):
    cache.delete(_pos_patient_directory_cache_key(tenant_id))

def update_pos_patient_directory_cache(tenant_id, patient_name, patient_phone, patient_address, created_at):
    name = (patient_name or '').strip()
    if not name:
        return

    cache_key = _pos_patient_directory_cache_key(tenant_id)
    patients = cache.get(cache_key)
    if patients is None:
        return

    timestamp = created_at.timestamp() if created_at else timezone.now().timestamp()
    patient_key = name.casefold()
    patient = next(
        (item for item in patients if item['name'].casefold() == patient_key),
        None,
    )
    if patient is None:
        patients.append({
            'name': name,
            'phone': patient_phone or '',
            'address': patient_address or '',
            'last_seen': timestamp,
        })
    elif timestamp >= patient['last_seen']:
        patient.update({
            'name': name,
            'phone': patient_phone or '',
            'address': patient_address or '',
            'last_seen': timestamp,
        })

    patients.sort(key=lambda item: item['last_seen'], reverse=True)
    cache.set(cache_key, patients, POS_PATIENT_CACHE_TIMEOUT)


def invalidate_pos_cache(tenant_id):
    """Call after any stock-changing event (sale saved, deleted, purchase entry)."""
    cache.delete(_pos_products_cache_key(tenant_id))
    cache.delete(_pos_customers_cache_key(tenant_id))
    cache.delete(f'pos_next_inv:{tenant_id}')
    # Bust ALL per-query search cache entries at once via version bump
    try:
        cache.incr(f'pos_search_v:{tenant_id}')
    except ValueError:
        cache.set(f'pos_search_v:{tenant_id}', 1, timeout=None)


class POSPatientSearchAPI(LoginRequiredMixin, View):
    def get(self, request):
        query = request.GET.get('q', '').strip()
        load_directory = request.GET.get('directory') == '1'
        if len(query) < 2 and not load_directory:
            return JsonResponse({'patients': [], 'has_more': False})

        tenant = request.tenant
        cache_key = _pos_patient_directory_cache_key(tenant.id)
        cached_patients = cache.get(cache_key)
        if cached_patients is None:
            invoice_matches = SaleInvoice.objects.filter(
                tenant=tenant,
            ).exclude(
                patient_name__isnull=True,
            ).exclude(
                patient_name='',
            ).annotate(
                patient_rank=Window(
                    expression=RowNumber(),
                    partition_by=[F('patient_name')],
                    order_by=F('created_at').desc(),
                ),
            ).filter(
                patient_rank=1,
            ).order_by(
                '-created_at',
            ).values(
                'patient_name',
                'patient_phone',
                'patient_address',
                'created_at',
            )

            patients = {}
            for row in invoice_matches:
                name = row['patient_name'].strip()
                if name:
                    patients.setdefault(name.casefold(), {
                        'name': name,
                        'phone': row['patient_phone'] or '',
                        'address': row['patient_address'] or '',
                        'last_seen': row['created_at'].timestamp(),
                    })

            cached_patients = sorted(
                patients.values(),
                key=lambda patient: patient['last_seen'],
                reverse=True,
            )
            cache.set(cache_key, cached_patients, POS_PATIENT_CACHE_TIMEOUT)

        if load_directory:
            return JsonResponse({
                'names': [patient['name'] for patient in cached_patients],
            })

        query_prefix = query.casefold()
        matches = []
        has_more = False
        for patient in cached_patients:
            if patient['name'].casefold().startswith(query_prefix):
                if len(matches) == 10:
                    has_more = True
                    break
                matches.append({
                    'name': patient['name'],
                    'phone': patient['phone'],
                    'address': patient['address'],
                })

        return JsonResponse({'patients': matches, 'has_more': has_more})


class POSView(LoginRequiredMixin,View):
    template_name = 'sales/pos.html'

    def get(self, request, invoice_id=None):
        tenant_id = request.tenant.id

        # ── product_taxes: tiny table, cache it ──
        product_taxes = cache.get(f'pos_taxes:{tenant_id}')
        if product_taxes is None:
            product_taxes = list(ProductTax.objects.filter(tenant=request.tenant))
            cache.set(f'pos_taxes:{tenant_id}', product_taxes, 600)  # 10 min

        # ── default_doctor: rarely changes, cache it ──
        default_doctor = cache.get(f'pos_default_doctor:{tenant_id}')
        if default_doctor is None:
            default_doctor = DoctorModel.objects.filter(
                tenant=request.tenant, is_default=True
            ).only('name').first()
            cache.set(f'pos_default_doctor:{tenant_id}', default_doctor, 600)
        # All doctor tenant wise
        doctors = DoctorModel.objects.filter(tenant=request.tenant).order_by('name')
        
        # ── next invoice number: FY-wise reset ──
        from easypharma.utility.fy_helper import generate_fy_invoice_number, is_date_in_locked_fy
        next_invoice_number = generate_fy_invoice_number(request.tenant)

        # ── NOTE: products & customers removed from context ──
        # Template never looped over them; search is done via /api/products/search/
        # Removing them saves serialising 100s of ORM objects on every page load.

        edit_invoice = None
        edit_data = None
        if invoice_id:
            try:
                edit_invoice = SaleInvoice.objects.get(id=invoice_id, tenant=request.tenant)
                items_qs = list(edit_invoice.items.select_related('product').all())
                
                # Get sale_type configuration so edit purchase_price matches sale unit
                setup = GeneralSetup.objects.filter(tenant=request.tenant).only('sale_type').first()
                sale_type = setup.sale_type if setup else 'unit'

                # Batch fetch stock batches to avoid N+1 queries
                prod_ids = [it.product_id for it in items_qs if it.product_id]
                batch_nos = [it.batch_number for it in items_qs if it.batch_number]
                batch_map = {}
                if prod_ids and batch_nos:
                    batches = StockBatch.objects.filter(
                        tenant=request.tenant,
                        product_id__in=prod_ids,
                        batch_number__in=batch_nos
                    ).values('id', 'product_id', 'batch_number', 'purchase_price')
                    for b in batches:
                        batch_map[(b['product_id'], b['batch_number'])] = b

                items = []
                for item in items_qs:
                    b_info = batch_map.get((item.product_id, item.batch_number))
                    b_id = b_info['id'] if b_info else None
                    raw_pp = float(b_info['purchase_price'] or 0) if b_info else 0.0
                    cf = item.product.conversion_factor or 1
                    unit_pp = round(raw_pp, 2) if sale_type == 'strip' else round(raw_pp / cf, 2) if cf > 1 else round(raw_pp, 2)
                    items.append({
                        'product_id': item.product.id,
                        'batch_id': b_id,
                        'product_name': item.product.product_name,
                        'batch_number': item.batch_number,
                        'expiry_date': item.expiry_date.strftime('%Y-%m-%d') if item.expiry_date else '',
                        'quantity': item.quantity,
                        'price': float(item.unit_price),
                        'purchase_price': unit_pp,
                        'tax_rate': float(item.tax_percentage),
                        'total': float(item.total_amount),
                        'discount_percentage': float(item.discount_percentage or 0)
                    })

                gross_amount = float(edit_invoice.sub_total or 0) + float(edit_invoice.tax_amount or 0)
                discount_amount = float(edit_invoice.discount_amount or 0)
                discount_percentage = gross_amount > 0 and (discount_amount / gross_amount) * 100 or 0

                edit_data = {
                    'invoice_id': edit_invoice.id,
                    'invoice_number': edit_invoice.invoice_number,
                    'date': edit_invoice.created_at.strftime('%Y-%m-%d'),
                    'patient_name': edit_invoice.patient_name,
                    'patient_address': edit_invoice.patient_address,
                    'patient_phone': edit_invoice.patient_phone,
                    'doctor_name': edit_invoice.doctor_name,
                    'payment_mode': edit_invoice.payment_mode,
                    'discount_amount': discount_amount,
                    'discount_percentage': discount_percentage,
                    'items': items
                }
            except SaleInvoice.DoesNotExist:
                edit_data = None

        ps, _ = PrintSetup.objects.get_or_create(tenant=request.tenant)

        return render(request, self.template_name, {
            'product_taxes': product_taxes,
            'doctors':doctors,
            'default_doctor': default_doctor,
            'edit_data': edit_data,
            'next_invoice_number': next_invoice_number,
            'ps': ps,
            'today_date': timezone.localtime(timezone.now()).strftime('%Y-%m-%d'),
        })

    def post(self, request):
        try:
            if not request.tenant:
                return JsonResponse({'success': False, 'error': 'No Pharmacy detected! Please assign a Pharmacy (Tenant) to your user account in Admin.'})
            
            data = json.loads(request.body)
            tenant_id = request.tenant.id
            from easypharma.utility.fy_helper import generate_fy_invoice_number, is_date_in_locked_fy
            from easypharma.models.stock import StockBatch

            bill_date_str = data.get('date') or data.get('created_at')
            bill_date = date.today()
            if bill_date_str:
                try:
                    bill_date = datetime.strptime(str(bill_date_str).split('T')[0], '%Y-%m-%d').date()
                except ValueError:
                    bill_date = date.today()

            if is_date_in_locked_fy(request.tenant, bill_date):
                return JsonResponse({
                    'success': False,
                    'error': f'Financial Year for date {bill_date.strftime("%d-%b-%Y")} is LOCKED (Frozen). No transactions allowed.'
                })
            
            with transaction.atomic():
                invoice_id = data.get('invoice_id')

                if not invoice_id:
                    from tenants.models import Tenant
                    Tenant.objects.select_for_update().get(pk=tenant_id)
                
                # Get sale_type configuration
                setup = GeneralSetup.objects.filter(tenant=request.tenant).first()
                sale_type = setup.sale_type if setup else 'unit'

                if invoice_id:
                    invoice = SaleInvoice.objects.get(id=invoice_id, tenant=request.tenant)
                    # Check if original invoice date is in a locked FY
                    if is_date_in_locked_fy(request.tenant, invoice.created_at.date()):
                        return JsonResponse({
                            'success': False,
                            'error': f'Financial Year for invoice date {invoice.created_at.strftime("%d-%b-%Y")} is LOCKED (Frozen). Edits not allowed.'
                        })
                    old_items = list(invoice.items.select_related('product').all())
                    old_product_ids = {item.product_id for item in old_items}
                    old_batch_numbers = {item.batch_number for item in old_items if item.batch_number is not None}
                    old_batches = StockBatch.objects.select_for_update().filter(
                        tenant=request.tenant,
                        product_id__in=old_product_ids,
                        batch_number__in=old_batch_numbers,
                    )
                    old_batch_map = {
                        (batch.product_id, batch.batch_number): batch
                        for batch in old_batches
                    }
                    for old_item in old_items:
                        batch = old_batch_map.get((old_item.product_id, old_item.batch_number))
                        if batch:
                            cf = old_item.product.conversion_factor or 1
                            qty_to_restore = old_item.quantity * cf if sale_type == 'strip' else old_item.quantity
                            batch.current_quantity += qty_to_restore
                    if old_batch_map:
                        updated_at = timezone.now()
                        for batch in old_batch_map.values():
                            batch.updated_at = updated_at
                        StockBatch.objects.bulk_update(
                            old_batch_map.values(),
                            ['current_quantity', 'updated_at'],
                        )
                    invoice.items.all().delete()
                    from easypharma.models.accounting import CustomerLedger
                    CustomerLedger.objects.filter(tenant=request.tenant, reference_number=invoice.invoice_number).delete()
                    invoice_no = invoice.invoice_number
                else:
                    invoice_no = generate_fy_invoice_number(request.tenant, invoice_date=bill_date)
                    invoice = SaleInvoice(
                        tenant=request.tenant,
                        user=request.user,
                        invoice_number=invoice_no
                    )
                

                invoice.patient_name = data.get('patient_name')
                invoice.patient_address = data.get('patient_address')
                invoice.patient_phone = data.get('patient_phone')
                doc_name_input = data.get('doctor_name')
                invoice.doctor_name = doc_name_input
                
                # Auto-save new doctor to DoctorModel if it doesn't exist (case-insensitive)
                if doc_name_input:
                    doc_name_clean = str(doc_name_input).strip()
                    if doc_name_clean:
                        # from easypharma.models.users import DoctorModel
                        doctor_exists = DoctorModel.objects.filter(
                            tenant=request.tenant,
                            name__iexact=doc_name_clean
                        ).exists()
                        if not doctor_exists:
                            DoctorModel.objects.create(
                                tenant=request.tenant,
                                name=doc_name_clean.upper()
                            )

                invoice.sub_total = data['sub_total']
                invoice.tax_amount = data['tax_amount']
                invoice.discount_amount = data['discount_amount']
                invoice.total_amount = data['total_amount']
                invoice.payment_mode = data['payment_mode']
                invoice.sale_type = data.get('sale_type', 'Prescription')
                if invoice.payment_mode != 'Credit':
                    invoice.paid_amount = data['total_amount']
                else:
                    invoice.paid_amount = 0.00
                if invoice_id and data.get('invoice_number'):
                    invoice.invoice_number = data['invoice_number']
                if bill_date:
                    local_time = timezone.localtime(timezone.now()).time()
                    bill_datetime = datetime.combine(bill_date, local_time)
                    invoice.created_at = timezone.make_aware(bill_datetime, timezone.get_current_timezone())
                invoice.save()

                # If payment mode is Credit, link/create customer account and post to CustomerLedger
                if invoice.payment_mode == 'Credit' and invoice.patient_name:
                    from easypharma.models.sales import Customer
                    customer, created = Customer.objects.get_or_create(
                        tenant=request.tenant,
                        name=invoice.patient_name.strip(),
                        defaults={
                            'phone': invoice.patient_phone or '',
                            'address': invoice.patient_address or '',
                        }
                    )
                    if not created and invoice.patient_phone and not customer.phone:
                        customer.phone = invoice.patient_phone
                        customer.save()
                    
                    invoice.customer = customer
                    invoice.save(update_fields=['customer'])
                    
                    from easypharma.models.accounting import CustomerLedger
                    CustomerLedger.objects.create(
                        tenant=request.tenant,
                        customer=customer,
                        date=invoice.created_at.date() if invoice.created_at else now().date(),
                        transaction_type='Sale',
                        reference_number=invoice.invoice_number,
                        debit=invoice.total_amount,
                        credit=0.00,
                        remarks=f"Sale Invoice #{invoice.invoice_number}"
                    )
                
                # Calculate discount ratio to apply to individual items
                discount_amount = float(data.get('discount_amount') or 0.0)
                gross_amount = float(data.get('sub_total') or 0.0) + float(data.get('tax_amount') or 0.0) + discount_amount
                discount_ratio = (gross_amount - discount_amount) / gross_amount if gross_amount > 0 else 1.0

                # Fetch products, tax rates, and selected batches in batches instead of
                # issuing several database queries for every cart row.
                items_data = data.get('items', [])
                product_ids = {int(item['product_id']) for item in items_data}
                explicit_batch_ids = {
                    int(item['batch_id'])
                    for item in items_data
                    if item.get('batch_id')
                }
                fallback_product_ids = {
                    int(item['product_id'])
                    for item in items_data
                    if not item.get('batch_id')
                }

                products_by_id = {
                    product.id: product
                    for product in Products.objects.filter(
                        tenant=request.tenant,
                        id__in=product_ids,
                    ).select_related('product_tax')
                }
                batches_by_id = {
                    batch.id: batch
                    for batch in StockBatch.objects.select_for_update().filter(
                        tenant=request.tenant,
                        id__in=explicit_batch_ids,
                    )
                }
                fallback_batches_by_product = {}
                if fallback_product_ids:
                    fallback_batches = StockBatch.objects.select_for_update().filter(
                        tenant=request.tenant,
                        product_id__in=fallback_product_ids,
                        current_quantity__gt=0,
                    ).order_by('product_id', 'expiry_date', 'id')
                    for fallback_batch in fallback_batches:
                        batch = batches_by_id.setdefault(fallback_batch.id, fallback_batch)
                        fallback_batches_by_product.setdefault(batch.product_id, []).append(batch)

                remaining_by_batch_id = {
                    batch.id: batch.current_quantity
                    for batch in batches_by_id.values()
                }
                sale_items = []
                changed_batches = {}
                below_cost_warnings = []

                for item in items_data:
                    product = products_by_id.get(int(item['product_id']))
                    if product is None:
                        raise Products.DoesNotExist(f"Product {item['product_id']} not found")

                    batch_id = item.get('batch_id')
                    if batch_id:
                        batch = batches_by_id.get(int(batch_id))
                        if batch is None:
                            raise StockBatch.DoesNotExist(f"Batch {batch_id} not found")
                        if batch.product_id != product.id:
                            raise ValueError("Selected batch does not belong to the selected product")
                    else:
                        batch = next(
                            (
                                candidate
                                for candidate in fallback_batches_by_product.get(product.id, [])
                                if remaining_by_batch_id[candidate.id] > 0 and not candidate.is_expired
                            ),
                            None,
                        )

                    if not batch:
                        raise Exception(f"No stock available for {product.product_name}")
                    if batch.is_expired:
                        raise ValueError(
                            f"Batch {batch.batch_number} for {product.product_name} is expired and cannot be sold"
                        )

                    tax_rate = product.product_tax.tax_rate if product.product_tax else 0
                    quantity = item['quantity']
                    unit_price = item['price']
                    original_base_price = unit_price / (1 + tax_rate / 100) if tax_rate > 0 else unit_price
                    original_tax_per_unit = unit_price - original_base_price
                    actual_tax_amount = original_tax_per_unit * quantity * discount_ratio
                    actual_item_total = (unit_price * quantity) * discount_ratio
                    qty_to_deduct = quantity * product.conversion_factor if sale_type == 'strip' else quantity

                    if remaining_by_batch_id[batch.id] < qty_to_deduct:
                        raise Exception(f"Insufficient stock for {product.product_name}")

                    # Check if effective selling rate is below purchase rate
                    raw_pp = float(batch.purchase_price or 0)
                    cf = product.conversion_factor or 1
                    unit_purchase_price = raw_pp if sale_type == 'strip' else (raw_pp / cf if cf > 1 else raw_pp)
                    effective_sale_rate = (actual_item_total / quantity) if quantity else 0.0
                    if unit_purchase_price > 0 and effective_sale_rate < unit_purchase_price - 0.005:
                        below_cost_warnings.append({
                            'product_name': product.product_name,
                            'batch_number': batch.batch_number,
                            'quantity': quantity,
                            'purchase_rate': round(unit_purchase_price, 2),
                            'sale_rate': round(effective_sale_rate, 2),
                            'loss_amount': round((unit_purchase_price - effective_sale_rate) * quantity, 2),
                        })

                    sale_items.append(SaleItem(
                        tenant=request.tenant,
                        sale_invoice=invoice,
                        product=product,
                        batch_number=batch.batch_number,
                        expiry_date=batch.expiry_date,
                        quantity=quantity,
                        unit_price=unit_price,
                        tax_percentage=tax_rate,
                        tax_amount=actual_tax_amount,
                        total_amount=actual_item_total,
                    ))
                    remaining_by_batch_id[batch.id] -= qty_to_deduct
                    batch.current_quantity = remaining_by_batch_id[batch.id]
                    changed_batches[batch.id] = batch

                if sale_items:
                    SaleItem.objects.bulk_create(sale_items)
                if changed_batches:
                    updated_at = timezone.now()
                    for batch in changed_batches.values():
                        batch.updated_at = updated_at
                    StockBatch.objects.bulk_update(
                        changed_batches.values(),
                        ['current_quantity', 'updated_at'],
                    )
                
                # Calculate next invoice number with FY format
                if not invoice_id and not data.get('invoice_number'):
                    prefix, separator, sequence = invoice.invoice_number.rpartition('-')
                    if separator and sequence.isdigit():
                        next_inv = f"{prefix}-{int(sequence) + 1:0{len(sequence)}d}"
                    else:
                        next_inv = generate_fy_invoice_number(request.tenant)
                else:
                    next_inv = generate_fy_invoice_number(request.tenant)

                # ── Invalidate caches after successful sale ──
                try:
                    invalidate_pos_cache(tenant_id)
                    from easypharma.views.reports import invalidate_stock_cache
                    invalidate_stock_cache(tenant_id)
                except Exception:
                    pass  # Cache invalidation failure should never break the sale flow

                if below_cost_warnings:
                    logger.warning(
                        'Below-purchase-rate sale saved tenant=%s invoice=%s items=%s',
                        tenant_id,
                        invoice.invoice_number,
                        below_cost_warnings,
                    )

                return JsonResponse({
                    'success': True, 
                    'invoice_id': invoice.id, 
                    'invoice_number': invoice.invoice_number,
                    'next_invoice_number': next_inv,
                    'below_cost_warnings': below_cost_warnings,
                })
        except IntegrityError:
            logger.exception('POS sale failed due to a database integrity conflict for tenant=%s', tenant_id)
            return JsonResponse({
                'success': False,
                'error': 'This bill could not be saved because its number conflicts with another sale. Please retry.',
            }, status=409)
        except Exception as e:
            return JsonResponse({'success': False, 'error': str(e)})

class PrintInvoiceView(LoginRequiredMixin, View):

    @staticmethod
    def normalize_doctor_name(name):
        normalized = (name or '').strip().casefold()
        for prefix in ('doctor ', 'dr.', 'dr '):
            if normalized.startswith(prefix):
                return normalized[len(prefix):].strip()
        return normalized

    @classmethod
    def get_doctor_print_details(cls, invoice, tenant):
        raw_doctor_name = (invoice.doctor_name or '').strip()
        is_self_sale = not raw_doctor_name or raw_doctor_name.casefold() == 'self'
        doctor_display_name = raw_doctor_name or 'SELF'
        doctor_qualification = ''

        if not is_self_sale:
            if not raw_doctor_name.casefold().startswith(('dr.', 'dr ', 'doctor ')):
                doctor_display_name = f'Dr. {raw_doctor_name}'

            doctor_name_key = cls.normalize_doctor_name(raw_doctor_name)
            for doctor_name, qualification in DoctorModel.objects.filter(
                tenant=tenant
            ).values_list('name', 'qualification'):
                if cls.normalize_doctor_name(doctor_name) == doctor_name_key:
                    doctor_qualification = (qualification or '').strip()
                    break

        return doctor_display_name, doctor_qualification

    def get(self, request, invoice_id):
        if not request.tenant:
            raise Http404

        # sirf apni pharmacy ka bill
        invoice = get_object_or_404(
            SaleInvoice.objects.prefetch_related('items', 'items__product'),
            id=invoice_id,
            tenant=request.tenant,
        )
        tenant = request.tenant

        ps, _ = PrintSetup.objects.get_or_create(tenant=tenant)
        total_qty = sum(item.quantity for item in invoice.items.all())
        doctor_display_name, doctor_qualification = self.get_doctor_print_details(invoice, tenant)

        # Paper size ke hisab se template aur width select karo
        if ps.paper_size in ['A4', 'A5']:
            W = 55
            template = 'sales/print_invoice_a4.html'
            bill_text = self.generate_bill_text(
                invoice, ps, W, doctor_display_name, doctor_qualification
            )
            

        elif ps.paper_size in ['4x6', '8x4']:
            template = 'sales/print_invoice_dotmatrix.html'
            single = self.generate_dotmatrix_text(
                invoice, ps, doctor_display_name, doctor_qualification
            )
            count = 1 if ps.print_single_copy else 2
            bill_text = "\n\x0c".join([single] * count)  # har copy naye page se

        elif ps.paper_size in ['80mm', '58mm']:
            W = 32 if ps.paper_size == '58mm' else 42
            template = 'sales/print_invoice_thermal.html'
            bill_text = self.generate_bill_text(
                invoice, ps, W, doctor_display_name, doctor_qualification
            )

        else:
            W = 55
            template = 'sales/print_invoice_a4.html'
            bill_text = self.generate_bill_text(
                invoice, ps, W, doctor_display_name, doctor_qualification
            )

        # Print button ke liye sirf bill text (bina preview)
        if request.GET.get('json') and template.endswith('dotmatrix.html'):
            return JsonResponse({'bill_text': bill_text})

        copies = ['ORIGINAL'] if ps.print_single_copy else ['ORIGINAL', 'DUPLICATE']

        return render(request, template, {
            'invoice': invoice,
            'ps': ps,
            'bill_text': bill_text,
            'copies': copies,  
            'total_qty': total_qty,
            'doctor_display_name': doctor_display_name,
            'doctor_qualification': doctor_qualification,
        })

    def generate_dotmatrix_text(self, invoice, ps, doctor_display_name, doctor_qualification=''):
        """LX-310, 6x4 form, condensed font. Pehli line (firm name) bade font mein chhapti hai."""
        import textwrap

        W = 80
        tenant = invoice.tenant
        dash = " " + "-" * W

        def center(text):
            return (" " + text.center(W)).rstrip()[:W + 1]

        def two(left, right, width=W):
            room = width - len(right) - 1
            return " " + f"{left[:room]:<{room}} {right}"

        # 47 = bade font (10 CPI) mein beech ki jagah
        lines = [(" " + tenant.pharmacy_name.upper().center(47)).rstrip()]
        if tenant.address:
            for part in textwrap.wrap(tenant.address.upper(), W):
                lines.append(center(part))
        if tenant.phone:
            lines.append(center(f"Ph. {tenant.phone}"))
        if ps.show_dl_details and tenant.license_number:
            dl = f"DL.No. {tenant.license_number}"
            if getattr(tenant, 'food_lic', ''):
                dl += f"  Food Lic. {tenant.food_lic}"
            lines.append(center(dl))
        if ps.show_gst_details and getattr(tenant, 'gst_number', ''):
            lines.append(center(f"GSTIN {tenant.gst_number}"))
        for extra in (ps.custom_header or '').splitlines():
            lines.append(center(extra))

        # Footer mein "Subject to ..." wali line ho to wahi neeche chhapegi
        footer_lines = (ps.custom_footer or '').strip().splitlines()
        own_line = next((t.strip() for t in footer_lines if t.strip().lower().startswith('subject to')), '')
        footer = "\n".join(t for t in footer_lines if t.strip() and t.strip() != own_line)
        composition = 'COMPOSITION' in footer.upper()
        tax = float(invoice.tax_amount or 0)
        title = "Bill of Supply" if composition or tax == 0 else "Tax Invoice"

        doctor = doctor_display_name or invoice.doctor_name or 'SELF'
        if doctor_qualification:
            doctor += f" ({doctor_qualification})"
        right = [
            title,
            f"Cash Memo No. {invoice.invoice_number}",
            f"Cash Memo Dt. {invoice.created_at.strftime('%d/%m/%Y')}",
        ]
        right_width = max(map(len, right))
        left = [
            f"Patient : {(invoice.patient_name or 'CASH CUSTOMER').upper()}",
            f"          {(invoice.patient_address or '').upper()}",
            f"Doctor  : {doctor.upper()}",
        ]
        for l, r in zip(left, right):
            lines.append(two(l, f"{r:<{right_width}}"))

        def row(sr, name, pkg, mfg, batch, exp, qty, amount):
            return (f" {sr:>2} {name:<31}{pkg[:7]:<8}{mfg[:5]:<6}{batch[:10]:<11}"
                    f"{exp:<6}{qty:>4}{amount:>10}")

        lines.append(dash)
        lines.append(row("Sr", "Name of Product", "Pkg.", "Mfg.", "Batch No", "Exp.", "Qty", "Amount"))
        lines.append(dash)

        items = invoice.items.all()
        for sr, item in enumerate(items, 1):
            product = item.product
            names = textwrap.wrap((product.product_name or '').upper(), 30) or ['']
            company = product.compny_name
            mfg = ((company.sht_name or company.company_name or '') if company else '').upper()
            packing = str(getattr(product, 'product_packing', None)
                          or getattr(product, 'packing', None) or '')
            exp = item.expiry_date.strftime('%m/%y') if item.expiry_date else ''
            lines.append(row(sr, names[0], packing, mfg, item.batch_number or '', exp,
                             item.quantity, f"{float(item.total_amount):.2f}"))
            for more in names[1:]:
                lines.append("    " + more)

        # chhota bill ho to bhi total neeche rahe
        for _ in range(6 - len(items)):
            lines.append("")

        net = float(invoice.total_amount)
        discount = float(invoice.discount_amount or 0)
        gross = f"Gross: {net + discount:.2f}"
        if discount > 0:
            gross += f"   Disc: {discount:.2f}"
        if title == "Tax Invoice":
            gross += f"   (GST incl.: {tax:.2f})"

        lines.append(dash)
        lines.append(two(gross, f"Net: {net:>10.2f}"))
        lines.append(" GET WELL SOON......")
        for i, text in enumerate(footer.splitlines()):
            prefix = "Remark : " if i == 0 else "         "
            lines.append(" " + (prefix + text)[:W])

        city = getattr(tenant, 'city', None)
        jurisdiction = f"Subject to {str(city).upper()} Jurisdiction" if city else ""
        jurisdiction = own_line or jurisdiction
        sign = "PHARMACIST" if ps.show_pharmacist_signature else ""
        lines.append(two(jurisdiction, sign).rstrip())

        return "\n".join(lines)

    def generate_bill_text(self, invoice, ps, W, doctor_display_name=None, doctor_qualification=''):
        import textwrap
        lines = []
        if W != 49:  # dot matrix par upar khali line nahi
            lines.append(" ")
        invoice_date = invoice.created_at.strftime('%d/%m/%Y')
        # === HEADER ===
        def heading(text):  # dot matrix par beech mein
            text = text.upper()[:W]
            return " " + (text.center(W).rstrip() if W == 49 else text)

        lines.append(heading(invoice.tenant.pharmacy_name))
        if W == 49:
            lines.append("")  # naam aur address ke beech gap
        if invoice.tenant.address:
            lines.append(heading(invoice.tenant.address))

        # DL number
        if ps.show_dl_details and invoice.tenant.license_number:
            lines.append(" " + f"DL: {invoice.tenant.license_number}  Ph: {invoice.tenant.phone or ''}"[:W])
            lines.append(" " + f"Food License: {invoice.tenant.food_lic or ''}"[:W])
        # GST number
        if ps.show_gst_details and hasattr(invoice.tenant, 'gst_number') and invoice.tenant.gst_number:
            lines.append(" " + f"GST: {invoice.tenant.gst_number}"[:W])

        # Custom header
        if ps.custom_header:
            for ch_line in ps.custom_header.splitlines():
                lines.append(" " + ch_line[:W])

        lines.append(" " + f"{'CASH MEMO: ' + invoice.invoice_number + '  Dt: ' + invoice_date:>{W}}")
        lines.append(" " + "-" * W)

        # === PATIENT ===
        lines.append(" " + f"Pt  : {invoice.patient_name or 'CASH CUSTOMER'}"[:W])
        if invoice.patient_address:
            lines.append(" " + f"Addr: {invoice.patient_address}"[:W])
        doctor_line = f"Ref. Doctor: {doctor_display_name or invoice.doctor_name or 'SELF'}"
        if doctor_qualification:
            doctor_line += f", {doctor_qualification}"
        lines.append(" " + doctor_line[:W])
        lines.append(" " + "-" * W)

        table_start = len(lines)
        # === ITEMS HEADER ===
        # W=65: product(28) + mfg(6) + batch(9) + exp(6) + qty(4) + value(10) = 63 + 2 space = 65
        # W=55: product(22) + mfg(5) + batch(8) + exp(6) + qty(4) + value(10) = 55
        if W == 49:
            lines.append(" " +
                f"{'PRODUCT':<16}"
                f"{'MFG':<6}"
                f"{'BATCH':<10}"
                f"{'EXP':<5}"
                f"{'QT':>3}"
                f"{'VALUE':>8}"
            )
        elif W >= 61:
            lines.append(" " +
                f"{'PRODUCT':<24}"
                f"{'MFG':<6}"
                f"{'BATCH':<9}"
                f"{'EXP':<6}"
                f"{'QT':>4}"
                f"{'VALUE':>10}"
            )
        else:
            lines.append(" " +
                f"{'PRODUCT':<22}"
                f"{'MFG':<5}"
                f"{'BATCH':<8}"
                f"{'EXP':<6}"
                f"{'QT':>4}"
                f"{'VALUE':>10}"
            )
        lines.append(" " + "-" * W)

        # === ITEMS ===
        total_qty = 0
        for item in invoice.items.all():
            total_qty += item.quantity

            if W >= 61:
                product_name = (item.product.product_name or "")[:23].upper()
            else:
                product_name = (item.product.product_name or "")[:21].upper()

            company_abbr = ""
            if item.product.compny_name:
                if item.product.compny_name.sht_name:
                    company_abbr = item.product.compny_name.sht_name[:6].upper()
                elif item.product.compny_name.company_name:
                    company_abbr = item.product.compny_name.company_name[:6].upper()

            batch = (item.batch_number or "")[:9]
            exp = item.expiry_date.strftime("%m/%y") if item.expiry_date else ""

            if W == 49:
                # lamba naam kaatne ke bajay agli line par
                name = (item.product.product_name or "").upper()
                parts = textwrap.wrap(name, 15, break_on_hyphens=False) or [""]
                lines.append(" " +
                    f"{parts[0]:<16}"
                    f"{company_abbr[:5]:<6}"
                    f"{batch:<10}"
                    f"{exp:<5}"
                    f"{item.quantity:>3}"
                    f"{float(item.total_amount):>8.2f}"
                )
                for more in textwrap.wrap(" ".join(parts[1:]), 46):
                    lines.append("  " + more)
            elif W >= 61:
                lines.append(" " +
                    f"{product_name:<24}"
                    f"{company_abbr:<6}"
                    f"{batch:<9}"
                    f"{exp:<6}"
                    f"{item.quantity:>4}"
                    f"{float(item.total_amount):>10.2f}"
                )
            else:
                lines.append(" " +
                    f"{product_name:<22}"
                    f"{company_abbr:<5}"
                    f"{batch:<8}"
                    f"{exp:<6}"
                    f"{item.quantity:>4}"
                    f"{float(item.total_amount):>10.2f}"
                )

        lines.append(" " + "-" * W)

        # === FOOTER ===
        lines.append(" " + f"Items: {invoice.items.count()}  Qty: {total_qty}")
        lines.append(" " + "-" * W)

        # Amounts
        gross_sub_total = float(invoice.sub_total)
        gross_tax_amount = float(invoice.tax_amount)
        discount = float(invoice.discount_amount or 0.0)
        
        # Check if saved as net or gross
        is_net_saved = False
        net_payable_estimated = (gross_sub_total + gross_tax_amount) - discount
        if abs(float(invoice.total_amount) - net_payable_estimated) >= abs(float(invoice.total_amount) - (gross_sub_total + gross_tax_amount)):
            is_net_saved = True
            
        if is_net_saved and discount > 0:
            net_total = gross_sub_total + gross_tax_amount
            original_gross = net_total + discount
            original_sub_total = gross_sub_total * (original_gross / net_total) if net_total > 0 else 0.0
            original_tax_amount = gross_tax_amount * (original_gross / net_total) if net_total > 0 else 0.0
            net_sub_total = gross_sub_total
            net_tax_amount = gross_tax_amount
        else:
            original_sub_total = gross_sub_total
            original_tax_amount = gross_tax_amount
            original_gross = original_sub_total + original_tax_amount
            if discount > 0:
                net_sub_total = original_sub_total - (original_sub_total * (discount / original_gross) if original_gross > 0 else 0.0)
                net_tax_amount = original_tax_amount - (original_tax_amount * (discount / original_gross) if original_gross > 0 else 0.0)
            else:
                net_sub_total = original_sub_total
                net_tax_amount = original_tax_amount

        if discount > 0:
            lines.append(" " + f"{'Gross Total:':<20}{original_gross:>10.2f}")
            lines.append(" " + f"{'Discount   :':<20}{discount:>10.2f}")
            lines.append(" " + "-" * W)
            lines.append(" " + f"{'Taxable Amt:':<20}{net_sub_total:>10.2f}")
            lines.append(" " + f"{'GST Amount :':<20}{net_tax_amount:>10.2f}")
        else:
            lines.append(" " + f"{'Sub Total  :':<20}{net_sub_total:>10.2f}")
            lines.append(" " + f"{'GST Amount :':<20}{net_tax_amount:>10.2f}")

        round_off = float(invoice.total_amount) - (net_sub_total + net_tax_amount)
        if abs(round_off) >= 0.01:
            lines.append(" " + f"{'Round Off  :':<20}{round_off:>+10.2f}")

        lines.append(" " + f"{'NET AMOUNT :':<20}{invoice.total_amount:>10.2f}")
        lines.append(" " + "-" * W)

        # product aur total wala hissa 1 space right (dashed lines wahi rahengi)
        if W == 49:
            for i in range(table_start, len(lines)):
                if not lines[i].lstrip().startswith("--"):
                    lines[i] = " " + lines[i]

        # Signature (dot matrix me text se)
        if ps.show_pharmacist_signature:
            lines.append("")
            lines.append(" " + " " * 30 + "Pharmacist Signature")
            # lines.append(" " + " " * 35 + "____________________")

        # Custom footer
        if ps.custom_footer:
            lines.append("")
            for cf_line in ps.custom_footer.splitlines():
                lines.append(" " + cf_line[:W])

        # Jurisdiction
        city = getattr(invoice.tenant, 'city', None)
        if city:
            lines.append("")
            lines.append(f" Subject to Jurisdiction of {city}"[:W])

        lines.append(" " + "-" * W)

        return "\n".join(lines)
    
    
class PrintInvoiceDirectView(LoginRequiredMixin, View):

    def get(self, request, invoice_id):
        import ctypes
        from django.http import JsonResponse
        from django.shortcuts import get_object_or_404
        from easypharma.models.print_setup import PrintSetup

        invoice = get_object_or_404(
            SaleInvoice.objects.prefetch_related('items', 'items__product'),
            id=invoice_id
        )

        if not invoice.tenant and request.tenant:
            invoice.tenant = request.tenant
        tenant = invoice.tenant or request.tenant

        ps, _ = PrintSetup.objects.get_or_create(tenant=tenant)

        if ps.paper_size == 'A5':
            return JsonResponse({
                'success': False,
                'error': 'A5 printing uses the browser print dialog.',
            })
        
        printer_view = PrintInvoiceView()
        doctor_display_name, doctor_qualification = printer_view.get_doctor_print_details(
            invoice, tenant
        )
        
        if ps.paper_size == 'A4':
            W = 55
            single = printer_view.generate_bill_text(
                invoice, ps, W, doctor_display_name, doctor_qualification
            )
            bill_text = single
        elif ps.paper_size in ['4x6', '8x4']:
            W = 65
            single = printer_view.generate_bill_text(
                invoice, ps, W, doctor_display_name, doctor_qualification
            )
            if ps.print_single_copy:
                bill_text = single
            else:
                bill_text = single + "\n\n" + single
        elif ps.paper_size in ['80mm', '58mm']:
            W = 32 if ps.paper_size == '58mm' else 42
            bill_text = printer_view.generate_bill_text(
                invoice, ps, W, doctor_display_name, doctor_qualification
            )
        else:
            W = 55
            bill_text = printer_view.generate_bill_text(
                invoice, ps, W, doctor_display_name, doctor_qualification
            )

        # Feed paper a bit and reset printer (for dot matrix standard)
        bill_text += "\n\n\n\n\x1b@"

        try:
            winspool = ctypes.WinDLL('winspool.drv')
            
            buffer_size = ctypes.c_uint32(0)
            try:
                winspool.GetDefaultPrinterW(None, ctypes.byref(buffer_size))
            except:
                pass
                
            if buffer_size.value == 0:
                return JsonResponse({'success': False, 'error': 'No default printer configured.'})
                
            buffer = ctypes.create_unicode_buffer(buffer_size.value)
            if not winspool.GetDefaultPrinterW(buffer, ctypes.byref(buffer_size)):
                return JsonResponse({'success': False, 'error': 'Failed to get default printer name.'})
                
            printer_name = buffer.value
            
            hPrinter = ctypes.c_void_p()
            if not winspool.OpenPrinterW(printer_name, ctypes.byref(hPrinter), None):
                return JsonResponse({'success': False, 'error': f'Failed to open printer: {printer_name}'})
                
            try:
                class DOC_INFO_1(ctypes.Structure):
                    _fields_ = [
                        ("pDocName", ctypes.c_wchar_p),
                        ("pOutputFile", ctypes.c_wchar_p),
                        ("pDatatype", ctypes.c_wchar_p),
                    ]
                
                doc_info = DOC_INFO_1()
                doc_info.pDocName = f"Invoice {invoice.invoice_number}"
                doc_info.pOutputFile = None
                doc_info.pDatatype = "RAW"
                
                if winspool.StartDocPrinterW(hPrinter, 1, ctypes.byref(doc_info)) <= 0:
                    return JsonResponse({'success': False, 'error': 'Failed to start document.'})
                
                try:
                    if not winspool.StartPagePrinter(hPrinter):
                        return JsonResponse({'success': False, 'error': 'Failed to start page.'})
                    
                    try:
                        bytes_written = ctypes.c_uint32()
                        data_bytes = bill_text.encode('cp437', errors='replace')
                        if not winspool.WritePrinter(hPrinter, data_bytes, len(data_bytes), ctypes.byref(bytes_written)):
                            return JsonResponse({'success': False, 'error': 'Failed to write data.'})
                    finally:
                        winspool.EndPagePrinter(hPrinter)
                finally:
                    winspool.EndDocPrinter(hPrinter)
            finally:
                winspool.ClosePrinter(hPrinter)
                
            return JsonResponse({'success': True, 'printer': printer_name})
        except Exception as e:
            return JsonResponse({'success': False, 'error': str(e)})



class SaleListView(LoginRequiredMixin, View):
    template_name = 'sales/list.html'
    PAGE_SIZE = 20

    def get(self, request):
        qs = SaleInvoice.objects.filter(tenant=request.tenant).order_by('-id')

        # ── Filters ──────────────────────────────────────────────
        q = request.GET.get('q', '').strip()
        date_from = request.GET.get('date_from', '').strip()
        date_to   = request.GET.get('date_to', '').strip()
        payment   = request.GET.get('payment', '').strip()

        if q:
            qs = qs.filter(
                Q(patient_name__icontains=q) |
                Q(patient_phone__icontains=q) |
                Q(invoice_number__icontains=q) |
                Q(doctor_name__icontains=q)
            )
        if date_from:
            qs = qs.filter(created_at__date__gte=date_from)
        if date_to:
            qs = qs.filter(created_at__date__lte=date_to)
        if payment:
            qs = qs.filter(payment_mode=payment)

        # ── Totals for filtered set ───────────────────────────────
        from django.db.models import Sum as DbSum
        totals = qs.aggregate(
            total_revenue=DbSum('total_amount'),
            total_tax=DbSum('tax_amount')
        )

        # ── Pagination ───────────────────────────────────────────
        from django.core.paginator import Paginator
        paginator = Paginator(qs, self.PAGE_SIZE)
        page_num  = request.GET.get('page', 1)
        page_obj  = paginator.get_page(page_num)

        return render(request, self.template_name, {
            'invoices':  page_obj,
            'page_obj':  page_obj,
            'paginator': paginator,
            # preserve filters in pagination links
            'q':          q,
            'date_from':  date_from,
            'date_to':    date_to,
            'payment':    payment,
            'total_revenue': totals['total_revenue'] or 0,
            'total_tax':     totals['total_tax'] or 0,
        })

    def delete(self, request, invoice_id):
        try:
            with transaction.atomic():
                invoice = SaleInvoice.objects.get(id=invoice_id, tenant=request.tenant)
                
                setup = GeneralSetup.objects.filter(tenant=request.tenant).first()
                sale_type = setup.sale_type if setup else 'unit'
                
                # REVERT STOCK: Add back the sold quantities
                for item in invoice.items.all():
                    from easypharma.models.stock import StockBatch
                    batch = StockBatch.objects.filter(
                        tenant=request.tenant, 
                        product=item.product,
                        batch_number=item.batch_number
                    ).first()
                    
                    if batch:
                        cf = item.product.conversion_factor or 1
                        qty_to_restore = item.quantity * cf if sale_type == 'strip' else item.quantity
                        batch.current_quantity += qty_to_restore
                        batch.save()
                
                invoice.delete()
                invalidate_pos_cache(request.tenant.id)
                return JsonResponse({'success': True})
        except Exception as e:
            return JsonResponse({'success': False, 'error': str(e)})



class ProductSearchAPI(LoginRequiredMixin,View):

    CACHE_TIMEOUT = 300  # 5 minutes TTL — caches tenant batch-wise stock efficiently

    @staticmethod
    def _cache_key(tenant_id, query):
        # Include version so invalidate_pos_cache() busts all search entries at once
        version = _pos_search_version(tenant_id)
        clean_query = query.lower().strip().replace(' ', '_')
        return f'pos_search:{tenant_id}:v{version}:{clean_query}'

    def get(self, request):
        query = request.GET.get('q', '').strip()
        tenant_batches_only = request.GET.get('tenant_batches') == '1'
        limit_str = request.GET.get('limit')
        limit = None
        if limit_str:
            try:
                limit = int(limit_str)
            except ValueError:
                limit = None
        
        # Enforce safe default limit to prevent server overload and tablet freeze
        if limit is None:
            limit = 35 if query else (50000 if tenant_batches_only else 25)
        elif query:
            limit = min(limit, 50)
        else:
            limit = min(limit, 50000)

        tenant_id = request.tenant.id
        
        # Include limit in cache key if limiting
        lim_part = f":lim{limit}"
        tb_part = ":tb1" if tenant_batches_only else ""
        cache_key = f"{self._cache_key(tenant_id, query)}{lim_part}{tb_part}"

        nocache = request.GET.get('nocache') == '1'
        if not nocache:
            # ── Cache hit: return instantly without touching DB ──
            cached = cache.get(cache_key)
            if cached is not None:
                return JsonResponse(cached, safe=False)

        setup = GeneralSetup.objects.filter(tenant_id=tenant_id).only('sale_type').first()
        sale_type = setup.sale_type if setup else 'unit'

        from easypharma.models.stock import StockBatch
        from django.db.models import Exists, OuterRef, Prefetch

        if tenant_batches_only or (not query and limit >= 500):
            # Fast-path for offline POS & localstorage catalog preload:
            # Fetch ALL active batch products for this tenant directly
            batch_pids = StockBatch.objects.filter(
                tenant=request.tenant,
                current_quantity__gt=0
            ).values_list('product_id', flat=True).distinct()

            products_qs = Products.objects.filter(id__in=batch_pids).select_related(
                'product_tax', 'product_content', 'compny_name', 'product_schedule'
            ).prefetch_related(
                Prefetch(
                    'batches',
                    queryset=StockBatch.objects.filter(
                        tenant=request.tenant,
                        current_quantity__gt=0
                    ).only(
                        'id', 'product_id', 'batch_number', 'expiry_date', 'current_quantity', 'sale_price', 'mrp', 'purchase_price'
                    ).order_by('expiry_date')
                )
            ).order_by('product_name')
        else:
            active_batches = StockBatch.objects.filter(
                tenant=request.tenant,
                product=OuterRef('pk'),
                current_quantity__gt=0
            )
            
            tenant_filter = Q(tenant=request.tenant) | Q(tenant__isnull=True)
            qs = Products.objects.filter(tenant_filter)

            if query:
                qs = qs.filter(
                    Q(product_name__icontains=query) |
                    Q(product_content__content_name__icontains=query) |
                    Q(compny_name__company_name__icontains=query)
                )
            else:
                # If no search query, load products with active batch-wise stock for the tenant
                qs = qs.filter(Exists(active_batches))

            products_qs = qs.annotate(
                has_stock=Exists(active_batches)
            ).order_by('-has_stock', 'product_name').select_related(
                'product_tax', 'product_content', 'compny_name', 'product_schedule'
            ).prefetch_related(
                Prefetch(
                    'batches',
                    queryset=StockBatch.objects.filter(
                        tenant=request.tenant,
                        current_quantity__gt=0
                    ).only(
                        'id', 'product_id', 'batch_number', 'expiry_date', 'current_quantity', 'sale_price', 'mrp', 'purchase_price'
                    ).order_by('expiry_date')
                )
            ).only(
                'id', 'product_name', 'product_packing', 'conversion_factor',
                'product_content__content_name', 'product_schedule__schedule_name',
                'compny_name__company_name', 'product_tax__tax_rate'
            )

        products = products_qs[:limit]
        data = []
        for p in products:
            batches = list(p.batches.all())
            cf = p.conversion_factor or 1
            
            if not batches:
                # Still return the product but flag as out of stock so UI can show substitute button
                data.append({
                    'id': p.id,
                    'name': p.product_name,
                    'packing': p.product_packing,
                    'content': p.product_content.content_name if p.product_content else None,
                    'company': p.compny_name.company_name if p.compny_name else None,
                    'tax_rate': p.product_tax.tax_rate if p.product_tax else 0,
                    'conversion_factor': 1 if sale_type == 'strip' else cf,
                    'out_of_stock': True,
                    'batches': []
                })
                continue
                
            batch_list = []
            for batch in batches:
                raw_pp = float(batch.purchase_price or 0.0)
                if sale_type == 'strip':
                    unit_price = float(batch.mrp) if batch.mrp else float(batch.sale_price or 0.0)
                    unit_purchase_price = round(raw_pp, 2)
                    if cf > 1:
                        strips = batch.current_quantity // cf
                        stock_qty = strips if strips > 0 else batch.current_quantity
                    else:
                        stock_qty = batch.current_quantity
                else:
                    if cf > 1:
                        if batch.mrp:
                            unit_price = round(float(batch.mrp) / cf, 2)
                        elif batch.sale_price:
                            unit_price = float(batch.sale_price)
                        else:
                            unit_price = 0.0
                        unit_purchase_price = round(raw_pp / cf, 2)
                    else:
                        unit_price = float(batch.mrp) if batch.mrp else float(batch.sale_price or 0.0)
                        unit_purchase_price = round(raw_pp, 2)
                    stock_qty = batch.current_quantity
                
                batch_list.append({
                    'batch_id': batch.id,
                    'batch_no': batch.batch_number,
                    'expiry': batch.expiry_date.strftime('%m/%y') if batch.expiry_date else 'N/A',
                    'stock': stock_qty,
                    'price': unit_price,
                    'purchase_price': unit_purchase_price,
                    'mrp_pack': float(batch.mrp) if batch.mrp else 0.0
                })
            
            data.append({
                'id': p.id,
                'name': p.product_name,
                'packing': p.product_packing,
                'content': p.product_content.content_name if p.product_content else None,
                'schedule': p.product_schedule.schedule_name if p.product_schedule else None,
                'company': p.compny_name.company_name if p.compny_name else None,
                'tax_rate': p.product_tax.tax_rate if p.product_tax else 0,
                'conversion_factor': 1 if sale_type == 'strip' else cf,
                'out_of_stock': False,
                'batches': batch_list
            })

        # ── Store in cache for next identical/same-case query ──
        cache.set(cache_key, data, self.CACHE_TIMEOUT)
        response = JsonResponse(data, safe=False)
        response['Cache-Control'] = 'private, max-age=30, stale-while-revalidate=60'
        return response


import re

def parse_and_normalize_composition(comp_name):
    """
    Parses a composition string like:
    'Paracetamol 500mg + Ibuprofen 200mg'
    into a set of normalized tuples:
    {('paracetamol', 500.0, 'mg'), ('ibuprofen', 200.0, 'mg')}
    """
    if not comp_name:
        return set()
    
    comp_name = comp_name.lower().strip()
    # Split by +, /, or ,
    parts = re.split(r'\s*[\+,\/]\s*', comp_name)
    normalized = set()
    
    for part in parts:
        part = part.strip()
        if not part:
            continue
        # Extract name and quantity
        match = re.search(r'([a-z\s\-]+?)\s*(\d+(?:\.\d+)?)\s*(mg|mcg|g|ml|%|pct)?\b', part)
        if match:
            salt_name = match.group(1).strip()
            try:
                qty = float(match.group(2))
            except ValueError:
                qty = 0.0
            unit = match.group(3) or ''
            normalized.add((salt_name, qty, unit))
        else:
            # Fallback if no numeric quantity
            normalized.add((part, 0.0, ''))
    return normalized

def calculate_similarity_score(set1, set2):
    """
    Calculates similarity between two normalized composition sets.
    1.0 = Exact match (same ingredients, quantities, and units)
    0.8 = Same ingredients but different strengths (e.g. Paracetamol 650mg vs 500mg)
    0.5 = Partial match (e.g. only 1 out of 2 ingredients match)
    0.0 = No match
    """
    if not set1 or not set2:
        return 0.0
        
    names1 = {item[0] for item in set1}
    names2 = {item[0] for item in set2}
    
    # If the set of active ingredient names matches exactly
    if names1 == names2:
        # Check if strengths are exact
        if set1 == set2:
            return 1.0
        else:
            return 0.8  # Same ingredients, different strength
            
    # Partial matches (intersection of ingredients)
    intersect = names1.intersection(names2)
    if intersect:
        return (len(intersect) / max(len(names1), len(names2))) * 0.6
        
    return 0.0


class SubstituteSearchAPI(LoginRequiredMixin,View):
    """Returns smart AI-matched in-stock drug substitutes with profit margin calculation."""
    def get(self, request):
        product_id = request.GET.get('product_id')
        sale_type = request.GET.get('sale_type', 'strip')
        if not product_id:
            return JsonResponse([], safe=False)
        
        from easypharma.models.stock import StockBatch
        from easypharma.models.Items import ProductContent
        try:
            source = Products.objects.select_related('product_content').get(
                id=product_id, tenant=request.tenant
            )
        except Products.DoesNotExist:
            return JsonResponse([], safe=False)
        
        if not source.product_content or not source.product_content.content_name:
            return JsonResponse([], safe=False)
        
        # Get all ProductContents for the tenant
        all_contents = ProductContent.objects.filter(tenant=request.tenant)
        source_set = parse_and_normalize_composition(source.product_content.content_name)
        
        matched_content_ids = []
        similarity_scores = {}
        
        for c in all_contents:
            if not c.content_name:
                continue
            c_set = parse_and_normalize_composition(c.content_name)
            score = calculate_similarity_score(source_set, c_set)
            if score >= 0.5:  # At least 50% match
                matched_content_ids.append(c.id)
                similarity_scores[c.id] = score

        from django.db.models import Prefetch
        
        # Find other products with similar content that have stock
        subs = Products.objects.filter(
            tenant=request.tenant,
            product_content_id__in=matched_content_ids,
        ).exclude(id=source.id).select_related(
            'product_tax', 'product_content', 'compny_name'
        ).prefetch_related(
            Prefetch(
                'batches',
                queryset=StockBatch.objects.filter(current_quantity__gt=0).order_by('expiry_date')
            )
        )
        
        data = []
        for p in subs:
            batches = list(p.batches.all())
            if not batches:
                continue
            
            # Calculate average margin or use first batch's margin
            first_batch = batches[0]
            mrp = float(first_batch.mrp) if first_batch.mrp else 0.0
            purchase_price = float(first_batch.purchase_price) if first_batch.purchase_price else 0.0
            margin = ((mrp - purchase_price) / mrp * 100) if mrp > 0 else 0.0
            
            score = similarity_scores.get(p.product_content_id, 0.5)
            match_label = "Exact Match" if score == 1.0 else ("Alt Strength" if score == 0.8 else "Partial Match")

            batch_list = []
            for batch in batches:
                cf = p.conversion_factor or 1
                raw_pp = float(batch.purchase_price or 0.0)
                if sale_type == 'strip':
                    unit_price = float(batch.mrp) if batch.mrp else float(batch.sale_price or 0.0)
                    unit_purchase_price = round(raw_pp, 2)
                    stock_qty = int(batch.current_quantity / cf) if cf > 1 else batch.current_quantity
                else:
                    if cf > 1:
                        if batch.mrp:
                            unit_price = round(float(batch.mrp) / cf, 2)
                        elif batch.sale_price:
                            unit_price = float(batch.sale_price)
                        else:
                            unit_price = 0.0
                        unit_purchase_price = round(raw_pp / cf, 2)
                    else:
                        unit_price = float(batch.mrp) if batch.mrp else float(batch.sale_price or 0.0)
                        unit_purchase_price = round(raw_pp, 2)
                    stock_qty = batch.current_quantity
                batch_list.append({
                    'batch_id': batch.id,
                    'batch_no': batch.batch_number,
                    'expiry': batch.expiry_date.strftime('%m/%y'),
                    'stock': stock_qty,
                    'price': unit_price,
                    'purchase_price': unit_purchase_price,
                })
            
            data.append({
                'id': p.id,
                'name': p.product_name,
                'packing': p.product_packing,
                'company': p.compny_name.company_name if p.compny_name else '—',
                'content': p.product_content.content_name if p.product_content else '—',
                'tax_rate': p.product_tax.tax_rate if p.product_tax else 0,
                'conversion_factor': 1 if sale_type == 'strip' else p.conversion_factor,
                'similarity_score': score,
                'match_label': match_label,
                'margin': round(margin, 1),
                'batches': batch_list,
            })
        
        # Sort by similarity score descending (highest matches first), then margin descending
        data = sorted(data, key=lambda x: (-x['similarity_score'], -x['margin']))
        
        return JsonResponse(data, safe=False)



from django.core.cache import cache
import hashlib

class SalesReturnListView(LoginRequiredMixin, View):
    template_name = 'sales/sales_return_list.html'

    def get(self, request):
        search_query = request.GET.get('search', '').strip()
        start_date = request.GET.get('start_date', '')
        end_date = request.GET.get('end_date', '')
        quick_filter = request.GET.get('quick_filter', '')
        page_number = request.GET.get('page', '1')

        base_qs = SalesReturn.objects.filter(tenant=request.tenant)

        today = timezone.localdate()
        if quick_filter == 'today':
            start_date = today.strftime('%Y-%m-%d')
            end_date = today.strftime('%Y-%m-%d')
        elif quick_filter == 'yesterday':
            yesterday = today - timedelta(days=1)
            start_date = yesterday.strftime('%Y-%m-%d')
            end_date = yesterday.strftime('%Y-%m-%d')
        elif quick_filter == 'this_month':
            start_date = today.replace(day=1).strftime('%Y-%m-%d')
            end_date = today.strftime('%Y-%m-%d')

        returns_qs = base_qs.select_related('sale_invoice', 'sale_invoice__customer').prefetch_related(
            'return_items', 'return_items__sale_item__product'
        )
        
        if search_query:
            returns_qs = returns_qs.filter(
                Q(return_inv_no__icontains=search_query) |
                Q(customer_name__icontains=search_query) |
                Q(sale_invoice__patient_name__icontains=search_query) |
                Q(sale_invoice__patient_phone__icontains=search_query) |
                Q(sale_invoice__invoice_number__icontains=search_query)
            )
            
        if start_date:
            returns_qs = returns_qs.filter(return_at__date__gte=start_date)
        if end_date:
            returns_qs = returns_qs.filter(return_at__date__lte=end_date)
            
        returns_qs = returns_qs.order_by('-return_at')
        
        # Calculate summary statistics for header cards
        all_tenant_returns = base_qs
        total_returns_count = all_tenant_returns.count()
        total_refund_amount = all_tenant_returns.aggregate(total=Sum('return_amount'))['total'] or Decimal('0.00')
        today_returns_amount = all_tenant_returns.filter(return_at__date=today).aggregate(total=Sum('return_amount'))['total'] or Decimal('0.00')
        today_returns_count = all_tenant_returns.filter(return_at__date=today).count()
        total_items_returned = all_tenant_returns.aggregate(total=Sum('return_qty'))['total'] or 0

        from django.core.paginator import Paginator
        paginator = Paginator(returns_qs, 15)
        page_obj = paginator.get_page(page_number)
        
        context = {
            'returns': page_obj,
            'page_obj': page_obj,
            'search_query': search_query,
            'start_date': start_date,
            'end_date': end_date,
            'quick_filter': quick_filter,
            'total_returns_count': total_returns_count,
            'total_refund_amount': total_refund_amount,
            'today_returns_amount': today_returns_amount,
            'today_returns_count': today_returns_count,
            'total_items_returned': total_items_returned,
        }

        return render(request, self.template_name, context)


def _return_stock_quantity(sale_item, quantity, sale_type):
    conversion_factor = sale_item.product.conversion_factor or 1
    return quantity * conversion_factor if sale_type == 'strip' else quantity


class SalesReturnView(LoginRequiredMixin,View):
    template_name = 'sales/sales_return.html'

    def get(self, request, return_id=None):
        customers = Customer.objects.filter(tenant=request.tenant).order_by('name')
        customer_id = request.GET.get('customer_id')
        customer_name = request.GET.get('customer_name', '').strip()
        invoice_id = request.GET.get('invoice_id')
        if not return_id:
            return_id = request.GET.get('return_id')
        selected_return = None
        selected_return_items = []

        context = {
            'customers': customers,
            'selected_customer': None,
            'selected_customer_name': None,
            'invoices': [],
            'selected_invoice': None,
            'sale_items': [],
            'selected_return': None,
            'selected_return_items': [],
        }
        
        if customer_id:
            try:
                customer = Customer.objects.get(id=customer_id, tenant=request.tenant)
                context['selected_customer'] = customer
                context['selected_customer_name'] = customer.name
                invoice_customer_filter = Q(customer=customer) | Q(patient_name__iexact=customer.name)
                if customer.phone:
                    invoice_customer_filter |= Q(patient_phone__icontains=customer.phone)
                context['invoices'] = SaleInvoice.objects.filter(
                    tenant=request.tenant
                ).filter(invoice_customer_filter).order_by('-created_at')
            except Customer.DoesNotExist:
                messages.error(request, 'Customer not found.')
        elif customer_name:
            context['selected_customer_name'] = customer_name
            context['invoices'] = SaleInvoice.objects.filter(
                tenant=request.tenant
            ).filter(
                Q(patient_name__iexact=customer_name) |
                Q(patient_name__icontains=customer_name) |
                Q(patient_phone__icontains=customer_name)
            ).order_by('-created_at')
            if not context['invoices']:
                messages.error(request, 'No invoices found for this customer name.')
        
        if invoice_id:
            try:
                invoice = SaleInvoice.objects.get(id=invoice_id, tenant=request.tenant)
                context['selected_invoice'] = invoice
                context['sale_items'] = invoice.items.all().select_related('product')
                for sale_item in context['sale_items']:
                    already_returned = SalesReturnItem.objects.filter(
                        sale_item=sale_item,
                        sales_return__tenant=request.tenant
                    ).aggregate(total=Sum('returned_quantity'))['total'] or 0
                    sale_item.max_return_quantity = max(0, sale_item.quantity - already_returned)
            except SaleInvoice.DoesNotExist:
                messages.error(request, 'Invoice not found.')

        if return_id:
            try:
                selected_return = SalesReturn.objects.get(id=return_id, tenant=request.tenant)
                context['selected_return'] = selected_return
                context['selected_invoice'] = selected_return.sale_invoice
                context['selected_return_items'] = selected_return.return_items.select_related('sale_item__product').all()
                for return_item in context['selected_return_items']:
                    returned_elsewhere = SalesReturnItem.objects.filter(
                        sale_item=return_item.sale_item,
                        sales_return__tenant=request.tenant
                    ).exclude(sales_return=selected_return).aggregate(
                        total=Sum('returned_quantity')
                    )['total'] or 0
                    return_item.max_return_quantity = max(
                        0, return_item.sale_item.quantity - returned_elsewhere
                    )
                if selected_return.sale_invoice.customer:
                    context['selected_customer'] = selected_return.sale_invoice.customer
                    context['selected_customer_name'] = (
                        selected_return.customer_name or selected_return.sale_invoice.customer.name
                    )
                    context['invoices'] = SaleInvoice.objects.filter(
                        tenant=request.tenant
                    ).filter(
                        Q(customer=selected_return.sale_invoice.customer) |
                        Q(patient_name__iexact=selected_return.sale_invoice.customer.name)
                    ).order_by('-created_at')
                else:
                    cust_name = selected_return.sale_invoice.patient_name or ''
                    context['selected_customer_name'] = selected_return.customer_name or cust_name
                    context['invoices'] = SaleInvoice.objects.filter(
                        tenant=request.tenant
                    ).filter(
                        Q(patient_name__iexact=cust_name) |
                        Q(patient_name__icontains=cust_name)
                    ).order_by('-created_at')
            except SalesReturn.DoesNotExist:
                messages.error(request, 'Return record not found.')

        return render(request, self.template_name, context)

    def post(self, request, return_id=None):
        action = request.POST.get('action')
        if not return_id:
            return_id = request.POST.get('return_id')
        
        setup = GeneralSetup.objects.filter(tenant=request.tenant).first()
        sale_type = setup.sale_type if setup else 'unit'

        
        if action == 'select_customer':
            customer_id = request.POST.get('customer_id')
            customer_name = request.POST.get('customer_name', '').strip()
            if customer_id:
                return redirect(f"{request.path}?customer_id={customer_id}&tab=invoice")
            if customer_name:
                customer = Customer.objects.filter(
                    tenant=request.tenant
                ).filter(
                    Q(name__iexact=customer_name) |
                    Q(name__icontains=customer_name) |
                    Q(phone__icontains=customer_name)
                ).first()
                if customer:
                    return redirect(f"{request.path}?customer_id={customer.id}&tab=invoice")
                return redirect(f"{request.path}?customer_name={quote_plus(customer_name)}&tab=invoice")
            messages.error(request, 'Please select a valid customer from the list.')
            return redirect('pos_returns')
        
        elif action == 'select_invoice':
            customer_id = request.POST.get('customer_id')
            customer_name = request.POST.get('customer_name', '').strip()
            invoice_id = request.POST.get('invoice_id')
            if invoice_id:
                if customer_id:
                    return redirect(f"{request.path}?customer_id={customer_id}&invoice_id={invoice_id}&tab=invoice")
                if customer_name:
                    return redirect(f"{request.path}?customer_name={quote_plus(customer_name)}&invoice_id={invoice_id}&tab=invoice")
                return redirect(f"{request.path}?invoice_id={invoice_id}&tab=invoice")
            else:
                messages.error(request, 'Please select an invoice.')
                if customer_id:
                    return redirect(f"{request.path}?customer_id={customer_id}&tab=invoice")
                if customer_name:
                    return redirect(f"{request.path}?customer_name={quote_plus(customer_name)}&tab=invoice")
                return redirect('pos_returns')
        
        elif action == 'process_return':
            invoice_id = request.POST.get('invoice_id')
            return_items = request.POST.getlist('return_items[]')
            return_quantities = request.POST.getlist('return_quantities[]')
            return_reasons = request.POST.getlist('return_reasons[]')
            
            if not invoice_id:
                messages.error(request, 'Invoice not found.')
                return redirect('pos_returns')
            
            invoice = get_object_or_404(SaleInvoice, id=invoice_id, tenant=request.tenant)
            
            if not return_items:
                messages.error(request, 'Kripya wapas lene ke liye kam se kam 1 medicine select karein.')
                return redirect(request.META.get('HTTP_REFERER') or 'pos_returns_create')
            
            try:
                with transaction.atomic():
                    prepared_items = []
                    seen_item_ids = set()
                    total_returned_qty = 0
                    total_return_amount = Decimal('0')
                    
                    for i, item_id in enumerate(return_items):
                        if not item_id or item_id in seen_item_ids:
                            continue
                        seen_item_ids.add(item_id)
                        
                        try:
                            sale_item = SaleItem.objects.select_for_update().get(
                                id=item_id,
                                sale_invoice=invoice,
                                tenant=request.tenant
                            )
                        except SaleItem.DoesNotExist:
                            continue

                        qty_str = return_quantities[i] if i < len(return_quantities) else '0'
                        try:
                            qty_to_return = int(qty_str)
                        except (ValueError, TypeError):
                            qty_to_return = 0

                        reason = return_reasons[i] if i < len(return_reasons) else ''
                        if qty_to_return < 0:
                            raise ValueError('Wapsi quantity negative (-) nahi ho sakti.')
                        if qty_to_return == 0:
                            continue

                        already_returned = SalesReturnItem.objects.filter(
                            sale_item=sale_item,
                            sales_return__tenant=request.tenant
                        ).aggregate(total=Sum('returned_quantity'))['total'] or 0
                        
                        max_allowed = sale_item.quantity - already_returned
                        if qty_to_return > max_allowed:
                            raise ValueError(
                                f"'{sale_item.product.product_name}' ki wapsi quantity ({qty_to_return}) bechi gayi quantity se zyada hai. Maximum wapas ho sakti hai: {max(0, max_allowed)}"
                            )

                        batch = StockBatch.objects.select_for_update().filter(
                            tenant=request.tenant,
                            product=sale_item.product,
                            batch_number__iexact=sale_item.batch_number
                        ).first()
                        if not batch:
                            batch = StockBatch.objects.select_for_update().filter(
                                tenant=request.tenant,
                                product=sale_item.product
                            ).first()
                        if not batch:
                            batch = StockBatch.objects.create(
                                tenant=request.tenant,
                                product=sale_item.product,
                                batch_number=sale_item.batch_number or 'DEFAULT',
                                mrp=sale_item.unit_price,
                                rate=sale_item.unit_price,
                                current_quantity=0
                            )

                        prepared_items.append((sale_item, qty_to_return, reason, batch))
                        total_returned_qty += qty_to_return
                        total_return_amount += Decimal(str(qty_to_return)) * sale_item.unit_price

                    if not prepared_items:
                        raise ValueError('Kripya kam se kam ek medicine ki quantity 1 ya usse zyada enter karein.')

                    return_record = SalesReturn.objects.create(
                        tenant=request.tenant,
                        sale_invoice=invoice,
                        customer_name=invoice.customer.name if invoice.customer else invoice.patient_name,
                        return_qty=0,
                        return_amount=Decimal('0')
                    )

                    for sale_item, qty_to_return, reason, batch in prepared_items:
                        SalesReturnItem.objects.create(
                            tenant=request.tenant,
                            sales_return=return_record,
                            sale_item=sale_item,
                            returned_quantity=qty_to_return,
                            return_reason=reason
                        )
                        batch.current_quantity = F('current_quantity') + _return_stock_quantity(
                            sale_item, qty_to_return, sale_type
                        )
                        batch.save(update_fields=['current_quantity'])
                    
                    return_record.return_qty = total_returned_qty
                    return_record.return_amount = total_return_amount
                    return_record.save()
                    
                    try:
                        from easypharma.views.reports import invalidate_daily_sale_cache, invalidate_stock_cache
                        invalidate_daily_sale_cache(request.tenant.id, date_str=str(return_record.return_at.date()))
                        invalidate_stock_cache(request.tenant.id)
                    except Exception:
                        pass
                    
                    messages.success(request, f"Sales Return safaltapoorvak save ho gaya! Bill #{return_record.return_inv_no} | Total Refund: ₹{total_return_amount:.2f}")
            except ValueError as e:
                messages.error(request, str(e))
                return redirect(request.META.get('HTTP_REFERER') or 'pos_returns_create')
            except Exception as e:
                import traceback
                traceback.print_exc()
                messages.error(request, f"Return process karte waqt error aaya: {e}")
                return redirect(request.META.get('HTTP_REFERER') or 'pos_returns_create')
            
            return redirect('pos_returns')

        elif action == 'quick_return':
            product_ids = request.POST.getlist('product_id[]')
            batch_numbers = request.POST.getlist('batch_number[]')
            return_qtys = request.POST.getlist('return_qty[]')
            sale_item_ids = request.POST.getlist('sale_item_id[]')
            patient_name = request.POST.get('patient_name', '').strip()

            if not product_ids:
                messages.error(request, 'No items provided for return.')
                return redirect('pos_returns')
            if len(product_ids) != len(return_qtys):
                messages.error(request, 'Return item and quantity data did not match.')
                return redirect('pos_returns')

            try:
                with transaction.atomic():
                    invoice_map = {}
                    pending_return_qty = {}
                    
                    for i, prod_id in enumerate(product_ids):
                        qty = int(return_qtys[i])
                        if qty <= 0:
                            raise ValueError('Return quantity must be greater than zero.')
                        batch = batch_numbers[i] if i < len(batch_numbers) else ''
                        specific_item_id = sale_item_ids[i] if i < len(sale_item_ids) and sale_item_ids[i] else None

                        if specific_item_id:
                            sale_item_ids_to_lock = list(
                                SaleItem.objects.filter(
                                    id=specific_item_id,
                                    tenant=request.tenant
                                ).values_list('id', flat=True)
                            )
                        else:
                            qs = SaleItem.objects.filter(
                                sale_invoice__tenant=request.tenant,
                                tenant=request.tenant,
                                product_id=prod_id
                            ).order_by('-sale_invoice__created_at')

                            if batch:
                                qs = qs.filter(batch_number__iexact=batch)

                            if patient_name:
                                patient_qs = qs.filter(
                                    Q(sale_invoice__patient_name__icontains=patient_name) |
                                    Q(sale_invoice__customer__name__icontains=patient_name)
                                )
                                if patient_qs.exists():
                                    qs = patient_qs

                            sale_item_ids_to_lock = list(qs.values_list('id', flat=True))

                        # Lock rows WITHOUT outer joins (PostgreSQL compatible)
                        # select_for_update() must NOT have select_related with nullable FK joins
                        SaleItem.objects.select_for_update().filter(
                            id__in=sale_item_ids_to_lock
                        )  # acquires locks; we iterate a fresh queryset below

                        # Re-fetch with select_related for actual processing (preserving order)
                        sale_items = SaleItem.objects.filter(
                            id__in=sale_item_ids_to_lock
                        ).select_related('sale_invoice', 'product').order_by(
                            '-sale_invoice__created_at' if not specific_item_id else 'id'
                        )

                        remaining_qty = qty
                        for candidate in sale_items:
                            already_returned = SalesReturnItem.objects.filter(
                                sale_item=candidate,
                                sales_return__tenant=request.tenant
                            ).aggregate(total=Sum('returned_quantity'))['total'] or 0
                            candidate_remaining = (
                                candidate.quantity
                                - already_returned
                                - pending_return_qty.get(candidate.id, 0)
                            )
                            if candidate_remaining <= 0:
                                continue
                            quantity_from_sale = min(remaining_qty, candidate_remaining)
                            stock_batch = StockBatch.objects.select_for_update().filter(
                                tenant=request.tenant,
                                product=candidate.product,
                                batch_number__iexact=candidate.batch_number
                            ).first()
                            if not stock_batch:
                                stock_batch = StockBatch.objects.select_for_update().filter(
                                    tenant=request.tenant,
                                    product=candidate.product
                                ).first()
                            if not stock_batch:
                                raise ValueError(
                                    f'Stock batch {candidate.batch_number or "(blank)"} was not found for {candidate.product.product_name}.'
                                )
                            pending_return_qty[candidate.id] = (
                                pending_return_qty.get(candidate.id, 0) + quantity_from_sale
                            )
                            invoice_map.setdefault(candidate.sale_invoice, []).append({
                                'sale_item': candidate,
                                'qty': quantity_from_sale,
                                'stock_batch': stock_batch
                            })
                            remaining_qty -= quantity_from_sale
                            if remaining_qty == 0:
                                break

                        if remaining_qty:
                            prod_obj = Products.objects.filter(id=prod_id).first()
                            pname = prod_obj.product_name if prod_obj else f'Product #{prod_id}'
                            raise ValueError(
                                f"'{pname}' ki wapsi save nahi ho saki: Is medicine/batch ({batch or 'Any'}) ka koi unreturned sale record nahi mila. Kripya Return by Invoice se bill number select karke wapas karein."
                            )
                    
                    total_amount_returned = Decimal('0')
                    
                    for inv, items in invoice_map.items():
                        return_record = SalesReturn.objects.create(
                            tenant=request.tenant,
                            sale_invoice=inv,
                            customer_name=patient_name or (
                                inv.customer.name if inv.customer else inv.patient_name
                            ),
                            return_qty=0,
                            return_amount=Decimal('0')
                        )
                        
                        inv_return_qty = 0
                        inv_return_amount = Decimal('0')
                        
                        for item_data in items:
                            sale_item = item_data['sale_item']
                            qty = item_data['qty']
                            
                            SalesReturnItem.objects.create(
                                tenant=request.tenant,
                                sales_return=return_record,
                                sale_item=sale_item,
                                returned_quantity=qty,
                                return_reason='Quick POS Return'
                            )
                            
                            stock_batch = item_data['stock_batch']
                            stock_batch.current_quantity = F('current_quantity') + _return_stock_quantity(
                                sale_item, qty, sale_type
                            )
                            stock_batch.save(update_fields=['current_quantity'])
                            
                            inv_return_qty += qty
                            item_refund = Decimal(str(qty)) * sale_item.unit_price
                            inv_return_amount += item_refund
                            total_amount_returned += item_refund
                            
                        return_record.return_qty = inv_return_qty
                        return_record.return_amount = inv_return_amount

                        return_record.save()
                        
                        try:
                            from easypharma.views.reports import invalidate_daily_sale_cache, invalidate_stock_cache
                            invalidate_daily_sale_cache(request.tenant.id, date_str=str(return_record.return_at.date()))
                            invalidate_stock_cache(request.tenant.id)
                        except Exception:
                            pass
                            
                    messages.success(request, f"Return processed successfully! Total refunded: ₹{total_amount_returned:.2f}")
            except ValueError as ve:
                messages.error(request, str(ve))
            except Exception as e:
                import traceback
                traceback.print_exc()
                messages.error(request, f"Unable to process quick return: {e}")
            return redirect('pos_returns')

        elif action == 'update_return':
            return_id = request.POST.get('return_id')
            return_item_ids = request.POST.getlist('return_item_ids[]')
            return_quantities = request.POST.getlist('return_quantities[]')
            return_reasons = request.POST.getlist('return_reasons[]')

            if not return_id:
                messages.error(request, 'Return record not found.')
                return redirect('pos_returns')

            return_record_deleted = False
            try:
                with transaction.atomic():
                    return_record = SalesReturn.objects.select_for_update().get(id=return_id, tenant=request.tenant)
                    if len(return_item_ids) != len(return_quantities):
                        raise ValueError('Return item and quantity data did not match.')
                    if len(return_item_ids) != len(set(return_item_ids)):
                        raise ValueError('A returned item was submitted more than once.')
                    total_returned_qty = 0
                    total_return_amount = Decimal('0')

                    for i, item_id in enumerate(return_item_ids):
                        item = SalesReturnItem.objects.select_for_update().get(id=item_id, sales_return=return_record)
                        new_qty = int(return_quantities[i])
                        reason = return_reasons[i] if i < len(return_reasons) else ''
                        delta_qty = new_qty - item.returned_quantity

                        already_returned_elsewhere = SalesReturnItem.objects.filter(
                            sale_item=item.sale_item,
                            sales_return__tenant=request.tenant
                        ).exclude(sales_return=return_record).aggregate(
                            total=Sum('returned_quantity')
                        )['total'] or 0
                        if new_qty < 0 or new_qty > item.sale_item.quantity - already_returned_elsewhere:
                            raise ValueError('Invalid return quantity.')

                        batch = StockBatch.objects.select_for_update().filter(
                            tenant=request.tenant,
                            product=item.sale_item.product,
                            batch_number__iexact=item.sale_item.batch_number
                        ).first()
                        if not batch:
                            raise ValueError(
                                f'Stock batch {item.sale_item.batch_number or "(blank)"} was not found for {item.sale_item.product.product_name}.'
                            )
                        stock_delta = _return_stock_quantity(item.sale_item, delta_qty, sale_type)
                        if stock_delta < 0 and batch.current_quantity < -stock_delta:
                            raise ValueError('Cannot reduce the return because the returned stock has already been sold or removed.')
                        batch.current_quantity = F('current_quantity') + stock_delta
                        batch.save(update_fields=['current_quantity'])

                        if new_qty == 0:
                            item.delete()
                        else:
                            item.returned_quantity = new_qty
                            item.return_reason = reason
                            item.save()
                            total_returned_qty += new_qty
                            total_return_amount += Decimal(str(new_qty)) * item.sale_item.unit_price

                    if total_returned_qty == 0:
                        return_date = return_record.return_at.date()
                        return_record.delete()
                        return_record_deleted = True
                        messages.success(request, 'Return record deleted because there are no returned items.')
                    else:
                        return_record.return_qty = total_returned_qty
                        return_record.return_amount = total_return_amount
                        return_record.save()
                        return_record_deleted = False
                        messages.success(request, f"Return updated ({return_record.return_inv_no}). {total_returned_qty} items | ₹{total_return_amount} returned.")

                    try:
                        from easypharma.views.reports import invalidate_daily_sale_cache, invalidate_stock_cache
                        invalidate_daily_sale_cache(request.tenant.id, date_str=str(return_record.return_at.date()))
                        invalidate_stock_cache(request.tenant.id)
                    except Exception:
                        pass
            except ValueError as e:
                messages.error(request, str(e))
            except Exception as e:
                import traceback
                traceback.print_exc()
                messages.error(request, f"Unable to update return: {e}")

            if return_id and not return_record_deleted:
                return redirect('pos_returns_edit', return_id=return_id)
            return redirect('pos_returns')

        elif action == 'delete_return':
            return_id = request.POST.get('return_id')
            if not return_id:
                messages.error(request, 'Return record not found.')
                return redirect('pos_returns')
            try:
                with transaction.atomic():
                    return_record = SalesReturn.objects.select_for_update().get(id=return_id, tenant=request.tenant)
                    return_date = return_record.return_at.date()
                    for item in return_record.return_items.select_related('sale_item'):
                        batch = StockBatch.objects.select_for_update().filter(
                            tenant=request.tenant,
                            product=item.sale_item.product,
                            batch_number__iexact=item.sale_item.batch_number
                        ).first()
                        stock_quantity = _return_stock_quantity(
                            item.sale_item, item.returned_quantity, sale_type
                        )
                        if not batch or batch.current_quantity < stock_quantity:
                            raise ValueError('Cannot delete the return because the returned stock has already been sold or removed.')
                        batch.current_quantity = F('current_quantity') - stock_quantity
                        batch.save(update_fields=['current_quantity'])
                    return_record.delete()
                    try:
                        from easypharma.views.reports import invalidate_daily_sale_cache, invalidate_stock_cache
                        invalidate_daily_sale_cache(request.tenant.id, date_str=str(return_date))
                        invalidate_stock_cache(request.tenant.id)
                    except Exception:
                        pass
                    messages.success(request, 'Return record deleted successfully.')
            except ValueError as e:
                messages.error(request, str(e))
            except Exception as e:
                import traceback
                traceback.print_exc()
                messages.error(request, f"Unable to delete return: {e}")

            return redirect('pos_returns')

        return redirect('pos_returns')


class CustomerInvoicesAPIView(LoginRequiredMixin, View):
    def get(self, request):
        tenant = request.tenant
        customer_id = request.GET.get('customer_id')
        customer_name = request.GET.get('customer_name', '').strip()
        search_query = request.GET.get('search', '').strip() or request.GET.get('q', '').strip()
        invoice_query = request.GET.get('invoice_number', '').strip()

        term = search_query or invoice_query or customer_name

        invoices_qs = SaleInvoice.objects.filter(tenant=tenant)
        customer_info = {}

        if customer_id:
            try:
                customer = Customer.objects.get(id=customer_id, tenant=tenant)
                customer_info = {'id': customer.id, 'name': customer.name, 'phone': customer.phone or ''}
                invoices_qs = invoices_qs.filter(
                    Q(customer=customer) |
                    Q(patient_name__iexact=customer.name) |
                    (Q(patient_phone__icontains=customer.phone) if customer.phone else Q())
                )
            except Customer.DoesNotExist:
                return JsonResponse({'success': False, 'error': 'Customer not found'}, status=404)
        elif term:
            invoice_matches = invoices_qs.filter(invoice_number__icontains=term)
            if invoice_matches.exists():
                invoices_qs = invoice_matches
                first_inv = invoice_matches.first()
                customer_info = {
                    'id': first_inv.customer_id,
                    'name': first_inv.patient_name or (first_inv.customer.name if first_inv.customer else 'Walk-in'),
                    'phone': first_inv.patient_phone or (first_inv.customer.phone if first_inv.customer else '')
                }
            else:
                customer = Customer.objects.filter(tenant=tenant).filter(
                    Q(name__iexact=term) | Q(phone__iexact=term) |
                    Q(name__icontains=term) | Q(phone__icontains=term)
                ).first()
                if customer:
                    customer_info = {'id': customer.id, 'name': customer.name, 'phone': customer.phone or ''}
                    invoices_qs = invoices_qs.filter(
                        Q(customer=customer) |
                        Q(patient_name__iexact=customer.name) |
                        (Q(patient_phone__icontains=customer.phone) if customer.phone else Q())
                    )
                else:
                    customer_info = {'id': None, 'name': term, 'phone': ''}
                    invoices_qs = invoices_qs.filter(
                        Q(patient_name__iexact=term) |
                        Q(patient_name__icontains=term) |
                        Q(patient_phone__icontains=term)
                    )
        else:
            return JsonResponse({'success': False, 'error': 'Customer ID, name, or invoice number required'}, status=400)

        invoices_qs = invoices_qs.prefetch_related('items').order_by('-created_at')[:50]

        invoices_data = []
        for inv in invoices_qs:
            invoices_data.append({
                'id': inv.id,
                'invoice_number': inv.invoice_number,
                'date': inv.created_at.strftime('%b %d, %Y'),
                'total_amount': float(inv.total_amount or 0),
                'patient_name': inv.patient_name or (inv.customer.name if inv.customer else 'Walk-in'),
                'items_count': inv.items.count(),
            })

        return JsonResponse({
            'success': True,
            'customer': customer_info,
            'invoices': invoices_data
        })


class InvoiceItemsAPIView(LoginRequiredMixin, View):
    def get(self, request):
        tenant = request.tenant
        invoice_id = request.GET.get('invoice_id')
        if not invoice_id:
            return JsonResponse({'success': False, 'error': 'Invoice ID required'}, status=400)

        try:
            invoice = SaleInvoice.objects.prefetch_related('items__product').get(id=invoice_id, tenant=tenant)
        except SaleInvoice.DoesNotExist:
            return JsonResponse({'success': False, 'error': 'Invoice not found'}, status=404)

        items_data = []
        for item in invoice.items.all():
            already_returned = SalesReturnItem.objects.filter(
                sale_item=item,
                sales_return__tenant=tenant
            ).aggregate(total=Sum('returned_quantity'))['total'] or 0
            items_data.append({
                'id': item.id,
                'product_name': item.product.product_name,
                'packing': item.product.product_packing or '',
                'batch_number': item.batch_number or 'N/A',
                'expiry_date': item.expiry_date.strftime('%b %Y') if item.expiry_date else '—',
                'quantity': item.quantity,
                'already_returned': already_returned,
                'max_return_quantity': max(0, item.quantity - already_returned),
                'unit_price': float(item.unit_price or 0),
                'total_amount': float(item.total_amount or 0)
            })

        return JsonResponse({
            'success': True,
            'invoice': {
                'id': invoice.id,
                'invoice_number': invoice.invoice_number,
                'date': invoice.created_at.strftime('%b %d, %Y %I:%M %p'),
                'customer_name': invoice.patient_name or (invoice.customer.name if invoice.customer else 'Walk-in'),
                'total_amount': float(invoice.total_amount or 0),
                'payment_mode': invoice.payment_mode or 'Cash'
            },
            'items': items_data
        })


class SalesReturnDeleteView(LoginRequiredMixin, View):
    def post(self, request, return_id):
        tenant = request.tenant
        setup = GeneralSetup.objects.filter(tenant=tenant).first()
        sale_type = setup.sale_type if setup else 'unit'

        try:
            with transaction.atomic():
                return_record = SalesReturn.objects.select_for_update().get(id=return_id, tenant=tenant)
                return_date = return_record.return_at.date()
                inv_no = return_record.return_inv_no
                for item in return_record.return_items.select_related('sale_item'):
                    batch = StockBatch.objects.select_for_update().filter(
                        tenant=tenant,
                        product=item.sale_item.product,
                        batch_number__iexact=item.sale_item.batch_number
                    ).first()
                    stock_quantity = _return_stock_quantity(
                        item.sale_item, item.returned_quantity, sale_type
                    )
                    if not batch or batch.current_quantity < stock_quantity:
                        raise ValueError('Cannot delete the return because the returned stock has already been sold or removed.')
                    batch.current_quantity = F('current_quantity') - stock_quantity
                    batch.save(update_fields=['current_quantity'])
                return_record.delete()
                try:
                    from easypharma.views.reports import invalidate_daily_sale_cache, invalidate_stock_cache
                    invalidate_daily_sale_cache(tenant.id, date_str=str(return_date))
                    invalidate_stock_cache(tenant.id)
                except Exception:
                    pass
                messages.success(request, f'Return record {inv_no} deleted successfully.')
        except ValueError as e:
            messages.error(request, str(e))
        except Exception as e:
            messages.error(request, f"Unable to delete return: {e}")

        return redirect('pos_returns')


class SalesReturnDetailAPIView(LoginRequiredMixin, View):
    def get(self, request, return_id):
        tenant = request.tenant
        try:
            ret = SalesReturn.objects.select_related(
                'sale_invoice', 'sale_invoice__customer'
            ).prefetch_related(
                'return_items__sale_item__product'
            ).get(id=return_id, tenant=tenant)
        except SalesReturn.DoesNotExist:
            return JsonResponse({'success': False, 'error': 'Return record not found'}, status=404)

        items = []
        for item in ret.return_items.all():
            items.append({
                'product_name': item.sale_item.product.product_name,
                'batch_number': item.sale_item.batch_number or 'N/A',
                'returned_qty': item.returned_quantity,
                'unit_price': float(item.sale_item.unit_price),
                'line_total': float(Decimal(str(item.returned_quantity)) * item.sale_item.unit_price),
                'reason': item.return_reason or '—'
            })

        return JsonResponse({
            'success': True,
            'return_data': {
                'id': ret.id,
                'return_inv_no': ret.return_inv_no,
                'invoice_number': ret.sale_invoice.invoice_number if ret.sale_invoice else 'N/A',
                'invoice_id': ret.sale_invoice_id,
                'customer_name': ret.customer_name or (ret.sale_invoice.customer.name if ret.sale_invoice and ret.sale_invoice.customer else ret.sale_invoice.patient_name if ret.sale_invoice else 'Walk-in'),
                'return_qty': ret.return_qty,
                'return_amount': float(ret.return_amount),
                'return_at': ret.return_at.strftime('%d %b %Y, %I:%M %p'),
                'items': items
            }
        })


class ProductSalesHistoryAPIView(LoginRequiredMixin, View):
    def get(self, request):
        tenant = request.tenant
        product_id = request.GET.get('product_id')
        if not product_id:
            return JsonResponse({'success': False, 'error': 'Product ID is required'}, status=400)

        limit_param = request.GET.get('limit', '5')
        try:
            limit = None if limit_param == 'all' else int(limit_param)
        except ValueError:
            limit = 5

        offset_param = request.GET.get('offset', '0')
        try:
            offset = int(offset_param)
        except ValueError:
            offset = 0

        qs = SaleItem.objects.filter(
            product_id=product_id,
            sale_invoice__tenant=tenant
        ).select_related('sale_invoice', 'sale_invoice__customer', 'product').order_by('-sale_invoice__created_at')

        total_count = qs.count()
        items = qs[offset:offset+limit] if limit is not None else qs[offset:]

        sales_data = []
        for item in items:
            returned_qty = SalesReturnItem.objects.filter(
                sale_item=item,
                sales_return__tenant=tenant
            ).aggregate(total=Sum('returned_quantity'))['total'] or 0

            available_qty = max(0, item.quantity - returned_qty)
            inv = item.sale_invoice
            cust_name = inv.patient_name or (inv.customer.name if inv.customer else 'Walk-in Customer')
            phone = inv.patient_phone or (inv.customer.phone if inv.customer and inv.customer.phone else '')

            sales_data.append({
                'sale_item_id': item.id,
                'invoice_id': inv.id,
                'invoice_number': inv.invoice_number,
                'patient_name': cust_name,
                'patient_phone': phone,
                'date': inv.created_at.strftime('%d %b %Y, %I:%M %p'),
                'batch_number': item.batch_number or 'N/A',
                'sold_qty': item.quantity,
                'returned_qty': returned_qty,
                'available_qty': available_qty,
                'unit_price': float(item.unit_price),
                'total_amount': float(item.total_amount),
            })

        has_more = total_count > (offset + limit) if limit is not None else False
        remaining_count = max(0, total_count - (offset + limit)) if limit is not None else 0

        prod_obj = Products.objects.filter(id=product_id).first()
        prod_name = prod_obj.product_name if prod_obj else f'Product #{product_id}'

        return JsonResponse({
            'success': True,
            'product': {
                'id': product_id,
                'name': prod_name
            },
            'total_count': total_count,
            'has_more': has_more,
            'remaining_count': remaining_count,
            'sales': sales_data
        })



class PatientWiseSales(LoginRequiredMixin,View):
    template_name = "sales/patient_wise_sales.html"

    def get(self, request):
        return render(request, self.template_name)


class PatientWiseSalesAPI(LoginRequiredMixin,View):
    def get(self, request):
        patient_name = request.GET.get('patient_name', '').strip()
        if not patient_name:
            return JsonResponse({'error': 'Patient name is required'}, status=400)
        
        sales = SaleInvoice.objects.filter(
            tenant=request.tenant,
            patient_name__icontains=patient_name
        ).order_by('-created_at')
        
        data = []
        for sale in sales:
            items = []
            for item in sale.items.all().select_related('product'):
                items.append({
                    'product_name': item.product.product_name,
                    'batch_number': item.batch_number,
                    'expiry_date': item.expiry_date.strftime('%Y-%m-%d') if item.expiry_date else '',
                    'quantity': item.quantity,
                    'unit_price': float(item.unit_price),
                    'total': float(item.total_amount)
                })
            data.append({
                'invoice_number': sale.invoice_number,
                'date': sale.created_at.strftime('%Y-%m-%d %H:%M'),
                'doctor_name': sale.doctor_name,
                'payment_mode': sale.payment_mode,
                'total_amount': float(sale.total_amount),
                'items': items
            })
        
        return JsonResponse(data, safe=False)


class PrescriptionReminderView(LoginRequiredMixin,View):
    template_name = "sales/prescription_reminders.html"

    def get(self, request):
        reminders = PrescriptionReminder.objects.filter(tenant=request.tenant).order_by('reminder_date')
        customers = SaleInvoice.objects.filter(tenant=request.tenant).exclude(patient_name__isnull=True).exclude(
                    patient_name='').values_list('patient_name',flat=True).distinct().order_by('patient_name')

        inv_items = SaleItem.objects.filter(sale_invoice__tenant=request.tenant).select_related('sale_invoice', 'product')
        reminders = PrescriptionReminder.objects.filter(tenant=request.tenant).order_by('reminder_date')

        
        return render(request, self.template_name, {
            'reminders': reminders,
            'customers': customers,
            'inv_items': inv_items,
            'today': timezone.now().date()   # for status badge
        })
    
    def post(self, request):
        patient_name = request.POST.get('customer_id')
        patient_phone = request.POST.get('patient_phone', '').strip()
        prescription_date = request.POST.get('prescription_date')
        reminder_date = request.POST.get('reminder_date')
        notes = request.POST.get('notes', '').strip()
        
        if not (patient_name and prescription_date and reminder_date):
            messages.error(request, 'Customer, prescription date, and reminder date are required.')
            return redirect('prescription_reminders')
        
        try:
            reminder = PrescriptionReminder.objects.create(
                tenant=request.tenant,
                patient_name=patient_name,
                patient_phone=patient_phone,
                prescription_date=prescription_date,
                reminder_date=reminder_date,
                notes=notes
            )
            messages.success(request, f"Reminder set for {patient_name} on {reminder.reminder_date}.")
        except Customer.DoesNotExist:
            messages.error(request, 'Customer not found.')
        except Exception as e:
            messages.error(request, f"Error creating reminder: {e}")
        
        return redirect('prescription_reminders')
    
class PrescriptionReminderDeleteView(LoginRequiredMixin,View):

    def post(self, request, reminder_id):

        try:
            reminder = PrescriptionReminder.objects.get(
                id=reminder_id,
                tenant=request.tenant
            )

            reminder.delete()

            return JsonResponse({
                'success': True
            })

        except PrescriptionReminder.DoesNotExist:

            return JsonResponse({
                'success': False,
                'error': 'Reminder not found'
            })

# ==================== NEW AJAX VIEW ====================
def get_customer_invoices(request):

    patient_name = request.GET.get('patient_name')

    items = SaleItem.objects.filter(
        sale_invoice__tenant=request.tenant,
        sale_invoice__patient_name=patient_name
    ).select_related(
        'sale_invoice',
        'product'
    )

    data = []

    for item in items:
        data.append({
            'id': item.id,
            'product_name': item.product.product_name,
            'invoice_number': item.sale_invoice.invoice_number,
        })

    # Retrieve latest patient phone number from SaleInvoice or Customer models
    phone_number = ""
    latest_invoice = SaleInvoice.objects.filter(
        tenant=request.tenant,
        patient_name=patient_name
    ).exclude(
        patient_phone=''
    ).exclude(
        patient_phone__isnull=True
    ).order_by('-created_at').first()

    if latest_invoice:
        phone_number = latest_invoice.patient_phone
    elif patient_name:
        from easypharma.models.sales import Customer
        cust = Customer.objects.filter(tenant=request.tenant, name=patient_name).exclude(phone='').exclude(phone__isnull=True).first()
        if cust:
            phone_number = cust.phone

    return JsonResponse({
        'products': data,
        'phone_number': phone_number
    })


from easypharma.models.prescription_scan_log import PrescriptionScanLog
from easypharma.utility.prescription_service import extract_prescription_data
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import csrf_exempt

@method_decorator(csrf_exempt, name='dispatch')
class PrescriptionScanAPI(LoginRequiredMixin, View):
    def post(self, request):
        if not request.tenant:
            return JsonResponse({'success': False, 'error': 'No Pharmacy detected!'})
            
        # 1. Check daily limit
        today_start = timezone.now().replace(hour=0, minute=0, second=0, microsecond=0)
        scans_today = PrescriptionScanLog.objects.filter(
            tenant=request.tenant,
            created_at__gte=today_start
        ).count()
        
        limit = request.tenant.max_daily_scans
        if scans_today >= limit:
            return JsonResponse({
                'success': False, 
                'error': f'Daily prescription scan limit of {limit} reached! Please upgrade your subscription plan.'
            })
            
        # 2. Get uploaded file
        prescription_file = request.FILES.get('prescription_image')
        if not prescription_file:
            return JsonResponse({'success': False, 'error': 'No prescription image file uploaded.'})
            
        # 3. Call service to parse image
        try:
            parsed_data = extract_prescription_data(prescription_file)
        except ValueError as ve:
            return JsonResponse({'success': False, 'error': str(ve)})
        except Exception as e:
            logger.error(f"AI Prescription Scan failed internally: {str(e)}", exc_info=True)
            return JsonResponse({'success': False, 'error': 'AI Scanner could not read this prescription at the moment. Please ensure the photo is clear and try again.'})
            
        # 4. Success: Log the scan
        PrescriptionScanLog.objects.create(
            tenant=request.tenant,
            user=request.user
        )
        
        # 5. Match extracted medicines with database Products and Stock batches
        setup = GeneralSetup.objects.filter(tenant=request.tenant).first()
        sale_type = setup.sale_type if setup else 'unit'
        
        extracted_items = parsed_data.get('medicines', [])
        matched_results = []
        
        for item in extracted_items:
            name = (item.get('name') or '').strip()
            dosage = (item.get('dosage') or '').strip()
            try:
                qty = int(item.get('qty') or 10)
            except (ValueError, TypeError):
                qty = 10
                
            # Smart token-based database matching
            clean_search = re.sub(r'(\d+)', r' \1 ', name.lower())
            clean_search = re.sub(r'[-/(),]', ' ', clean_search)
            tokens = [t.strip() for t in clean_search.split() if t.strip()]
            
            matched_products = []
            if tokens:
                brand_token = tokens[0]
                candidates = Products.objects.filter(
                    tenant=request.tenant
                ).filter(
                    Q(product_name__istartswith=brand_token) | Q(product_name__icontains=name)
                ).select_related('product_tax', 'product_content', 'compny_name')[:50]
                
                candidate_scores = []
                for p in candidates:
                    p_name_lower = p.product_name.lower()
                    score = 0
                    
                    # 1. Prefix matches brand name (e.g. starts with "pan")
                    if p_name_lower.startswith(brand_token):
                        score += 100
                        
                    # 2. Contains the clean extracted name as a whole substring
                    if name.lower() in p_name_lower:
                        score += 50
                        
                    # 3. Individual token matching overlap count
                    for token in tokens:
                        if token in p_name_lower:
                            score += 10
                            
                    # 4. Length penalty (prefer closer matches over bloated names)
                    score -= len(p.product_name) * 0.1
                    
                    candidate_scores.append((score, p))
                
                # Sort by score descending
                candidate_scores.sort(key=lambda x: x[0], reverse=True)
                matched_products = [x[1] for x in candidate_scores[:5]]
            
            if not matched_products and name:
                # Try generic salt matching if brand name doesn't match
                matched_products = list(Products.objects.filter(
                    tenant=request.tenant,
                    product_content__content_name__icontains=name
                ).select_related('product_tax', 'product_content', 'compny_name')[:5])
                
            if matched_products:
                from django.db.models import prefetch_related_objects, Prefetch
                prefetch_related_objects(
                    matched_products,
                    Prefetch(
                        'batches',
                        queryset=StockBatch.objects.filter(current_quantity__gt=0).order_by('expiry_date')
                    )
                )
                
            product_matches = []
            for p in matched_products:
                # Get active batches (FEFO)
                batches = list(p.batches.all())
                
                batch_list = []
                for batch in batches:
                    cf = p.conversion_factor or 1
                    if sale_type == 'strip':
                        unit_price = float(batch.mrp) if batch.mrp else float(batch.sale_price or 0.0)
                        stock_qty = int(batch.current_quantity / cf) if cf > 1 else batch.current_quantity
                    else:
                        if cf > 1:
                            if batch.mrp:
                                unit_price = round(float(batch.mrp) / cf, 2)
                            elif batch.sale_price:
                                unit_price = float(batch.sale_price)
                            else:
                                unit_price = 0.0
                        else:
                            unit_price = float(batch.mrp) if batch.mrp else float(batch.sale_price or 0.0)
                        stock_qty = batch.current_quantity
                        
                    batch_list.append({
                        'batch_id': batch.id,
                        'batch_no': batch.batch_number,
                        'expiry': batch.expiry_date.strftime('%m/%y') if batch.expiry_date else '',
                        'stock': stock_qty,
                        'price': unit_price,
                        'mrp_pack': float(batch.mrp) if batch.mrp else 0.0
                    })
                    
                product_matches.append({
                    'id': p.id,
                    'name': p.product_name,
                    'packing': p.product_packing,
                    'content': p.product_content.content_name if p.product_content else None,
                    'company': p.compny_name.company_name if p.compny_name else None,
                    'tax_rate': p.product_tax.tax_rate if p.product_tax else 0,
                    'conversion_factor': 1 if sale_type == 'strip' else p.conversion_factor,
                    'batches': batch_list
                })
                
            matched_results.append({
                'scanned_name': f"{name} {dosage}".strip(),
                'scanned_qty': qty,
                'matches': product_matches,
                'best_match': product_matches[0] if product_matches else None
            })
            
        return JsonResponse({
            'success': True,
            'patient_name': parsed_data.get('patient_name'),
            'patient_phone': parsed_data.get('patient_phone'),
            'doctor_name': parsed_data.get('doctor_name'),
            'results': matched_results,
            'scans_today': scans_today + 1,
            'max_scans': limit
        })
