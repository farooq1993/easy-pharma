from decimal import Decimal
from collections import defaultdict
from urllib.parse import urlencode

from django.views import View
from django.contrib import messages
from django.shortcuts import render, redirect, get_object_or_404
from django.http import JsonResponse
from django.urls import reverse
from django.db import transaction
from django.db.models import Sum, Q, F, Count, DecimalField, Value
from django.utils.timezone import now
import json
from django.contrib.auth.mixins import LoginRequiredMixin

from easypharma.models.purchase_invoice import Supplier, PurchaseInvoice
from easypharma.models.sales import Customer, SaleInvoice
from easypharma.models.accounting import (
    SupplierLedger, SupplierPayment, ExpiryReturn, ExpiryReturnItem, 
    CustomerLedger, CustomerPayment, ExpenseCategory, Expense
)
from easypharma.models.stock import StockBatch


def _parse_ledger_account_id(account_id):
    if not account_id:
        return None, None
    raw = str(account_id).strip().lower()
    for prefix, party_type in (('customer', 'customer'), ('supplier', 'supplier')):
        for sep in ('_', ':', '-'):
            full_prefix = f'{prefix}{sep}'
            if raw.startswith(full_prefix):
                return party_type, raw[len(full_prefix):].strip()
    return None, None


def _build_payment_lookup(payments):
    by_id = {}
    by_exact = defaultdict(list)
    by_ref_amt = defaultdict(list)
    by_date_amt = defaultdict(list)
    for payment in payments:
        by_id[payment.id] = payment
        amt = Decimal(str(payment.amount or 0)).quantize(Decimal('0.01'))
        ref = (payment.reference_number or '').strip()
        by_exact[(ref, payment.payment_date, amt)].append(payment)
        by_ref_amt[(ref, amt)].append(payment)
        by_date_amt[(payment.payment_date, amt)].append(payment)
    return by_id, by_exact, by_ref_amt, by_date_amt


def _match_payment_for_ledger_entry(entry, lookup, consumed_ids, amt_field):
    by_id, by_exact, by_ref_amt, by_date_amt = lookup
    ref = (entry.reference_number or '').strip()
    amt = Decimal(str(getattr(entry, amt_field, 0) or 0)).quantize(Decimal('0.01'))

    def _first_unconsumed(candidates):
        for cand in candidates:
            if cand.id not in consumed_ids:
                return cand
        return None

    matched = None
    if ref.upper().startswith('PAY-') and ref[4:].isdigit():
        candidate = by_id.get(int(ref[4:]))
        if candidate and candidate.id not in consumed_ids and not (candidate.reference_number or '').strip():
            matched = candidate

    if not matched:
        matched = _first_unconsumed(by_exact.get((ref, entry.date, amt), ()))
    if not matched and ref:
        matched = _first_unconsumed(by_ref_amt.get((ref, amt), ()))
    if not matched:
        matched = _first_unconsumed(by_date_amt.get((entry.date, amt), ()))

    if matched:
        consumed_ids.add(matched.id)
        return matched.id
    return None


def _find_matching_payment_ledger_entry(ledger_model, party_kwargs, old_ref, old_date, old_amount, amt_field):
    amt = Decimal(str(old_amount or 0)).quantize(Decimal('0.01'))
    base_qs = ledger_model.objects.filter(
        **party_kwargs,
        transaction_type='Payment',
        reference_number=old_ref,
    ).order_by('id')
    exact_match = base_qs.filter(date=old_date, **{amt_field: amt}).first()
    if exact_match:
        return exact_match
    return base_qs.first()


def _apply_invoice_payment_allocations(invoice_model, tenant, allocations, direction=1):
    for adj in allocations:
        inv_id = adj.get('id')
        adj_amt = Decimal(str(adj.get('amount') or 0))
        if not inv_id or adj_amt <= 0:
            continue
        try:
            inv = invoice_model.objects.select_for_update().get(id=inv_id, tenant=tenant)
        except invoice_model.DoesNotExist:
            if direction > 0:
                raise
            continue
        current_paid = Decimal(str(inv.paid_amount or 0))
        inv.paid_amount = max(Decimal('0.00'), current_paid + (direction * adj_amt))
        inv.save(update_fields=['paid_amount'])


class SupplierLedgerView(LoginRequiredMixin, View):
    template_name = 'accounting/ledger.html'

    def get(self, request):
        suppliers = Supplier.objects.filter(tenant=request.tenant).order_by('name')
        customers = Customer.objects.filter(tenant=request.tenant).order_by('name')
        
        account_id = request.GET.get('account_id')
        start_date = request.GET.get('start_date')
        end_date = request.GET.get('end_date')
        
        # Fallback to direct query parameters
        if not account_id:
            raw_supplier_id = request.GET.get('supplier_id')
            raw_customer_id = request.GET.get('customer_id')
            if raw_customer_id:
                account_id = f"customer_{raw_customer_id}"
            elif raw_supplier_id:
                account_id = f"supplier_{raw_supplier_id}"

        ledger_entries = []
        running_balance = 0
        selected_account = None
        account_type = None

        if account_id:
            parsed_type, parsed_id = _parse_ledger_account_id(account_id)
            
            if parsed_type == 'customer':
                account_type = 'customer'
                selected_account = get_object_or_404(Customer, id=parsed_id, tenant=request.tenant)
                
                # Opening balance for customer (debit - credit)
                opening_balance = 0
                if start_date:
                    prior_entries = CustomerLedger.objects.filter(
                        tenant=request.tenant,
                        customer=selected_account,
                        date__lt=start_date
                    )
                    for entry in prior_entries:
                        opening_balance += entry.debit - entry.credit
                
                running_balance = opening_balance

                # Fetch entries within range
                entries = CustomerLedger.objects.filter(
                    tenant=request.tenant,
                    customer=selected_account
                )
                if start_date:
                    entries = entries.filter(date__gte=start_date)
                if end_date:
                    entries = entries.filter(date__lte=end_date)
                entries = list(entries.order_by('date', 'id'))

                payments = list(
                    CustomerPayment.objects.filter(
                        tenant=request.tenant, customer=selected_account
                    ).order_by('id')
                )
                payment_lookup = _build_payment_lookup(payments)
                consumed_payment_ids = set()
                sale_id_by_inv = {
                    inv.invoice_number: inv.id
                    for inv in SaleInvoice.objects.filter(
                        tenant=request.tenant, customer=selected_account
                    ).order_by('id').only('id', 'invoice_number')
                }

                if start_date and opening_balance != 0:
                    ledger_entries.append({
                        'id': None,
                        'date': start_date,
                        'date_iso': start_date,
                        'transaction_type': 'Opening Balance',
                        'reference_number': '-',
                        'debit': 0,
                        'credit': 0,
                        'balance': opening_balance,
                        'remarks': 'Brought Forward',
                        'payment_id': None,
                        'edit_url': None,
                    })

                for entry in entries:
                    running_balance += entry.debit - entry.credit
                    payment_id = None
                    edit_url = None
                    if entry.transaction_type == 'Payment':
                        payment_id = _match_payment_for_ledger_entry(
                            entry, payment_lookup, consumed_payment_ids, 'credit'
                        )
                    elif entry.transaction_type == 'Sale' and entry.reference_number:
                        inv_id = sale_id_by_inv.get(entry.reference_number)
                        if inv_id:
                            edit_url = reverse('pos_edit', args=[inv_id])

                    ledger_entries.append({
                        'id': entry.id,
                        'date': entry.date,
                        'date_iso': entry.date.strftime('%Y-%m-%d') if entry.date else '',
                        'transaction_type': entry.transaction_type,
                        'reference_number': entry.reference_number,
                        'debit': entry.debit,
                        'credit': entry.credit,
                        'balance': running_balance,
                        'remarks': entry.remarks,
                        'payment_id': payment_id,
                        'edit_url': edit_url,
                    })

            elif parsed_type == 'supplier':
                account_type = 'supplier'
                selected_account = get_object_or_404(Supplier, id=parsed_id, tenant=request.tenant)
                
                # Opening balance for supplier (credit - debit)
                opening_balance = 0
                if start_date:
                    prior_entries = SupplierLedger.objects.filter(
                        tenant=request.tenant,
                        supplier=selected_account,
                        date__lt=start_date
                    )
                    for entry in prior_entries:
                        opening_balance += entry.credit - entry.debit
                
                running_balance = opening_balance

                # Fetch entries within range
                entries = SupplierLedger.objects.filter(
                    tenant=request.tenant,
                    supplier=selected_account
                )
                if start_date:
                    entries = entries.filter(date__gte=start_date)
                if end_date:
                    entries = entries.filter(date__lte=end_date)
                entries = list(entries.order_by('date', 'id'))

                payments = list(
                    SupplierPayment.objects.filter(
                        tenant=request.tenant, supplier=selected_account
                    ).order_by('id')
                )
                payment_lookup = _build_payment_lookup(payments)
                consumed_payment_ids = set()
                purchase_id_by_inv = {
                    inv.invoice_number: inv.id
                    for inv in PurchaseInvoice.objects.filter(
                        tenant=request.tenant, supplier=selected_account
                    ).order_by('id').only('id', 'invoice_number')
                }

                if start_date and opening_balance != 0:
                    ledger_entries.append({
                        'id': None,
                        'date': start_date,
                        'date_iso': start_date,
                        'transaction_type': 'Opening Balance',
                        'reference_number': '-',
                        'debit': 0,
                        'credit': 0,
                        'balance': opening_balance,
                        'remarks': 'Brought Forward',
                        'payment_id': None,
                        'edit_url': None,
                    })

                for entry in entries:
                    running_balance += entry.credit - entry.debit
                    payment_id = None
                    edit_url = None
                    if entry.transaction_type == 'Payment':
                        payment_id = _match_payment_for_ledger_entry(
                            entry, payment_lookup, consumed_payment_ids, 'debit'
                        )
                    elif entry.transaction_type == 'Purchase' and entry.reference_number:
                        inv_id = purchase_id_by_inv.get(entry.reference_number)
                        if inv_id:
                            edit_url = reverse('purchase_edit', args=[inv_id])

                    ledger_entries.append({
                        'id': entry.id,
                        'date': entry.date,
                        'date_iso': entry.date.strftime('%Y-%m-%d') if entry.date else '',
                        'transaction_type': entry.transaction_type,
                        'reference_number': entry.reference_number,
                        'debit': entry.debit,
                        'credit': entry.credit,
                        'balance': running_balance,
                        'remarks': entry.remarks,
                        'is_adjusted': getattr(entry, 'is_adjusted', False),
                        'payment_id': payment_id,
                        'edit_url': edit_url,
                    })

        return render(request, self.template_name, {
            'account_id': account_id,
            'account_type': account_type,
            'suppliers': suppliers,
            'customers': customers,
            'selected_account': selected_account,
            'ledger_entries': ledger_entries,
            'closing_balance': running_balance,
            'start_date': start_date,
            'end_date': end_date,
            'total_debit': sum(float(e['debit']) for e in ledger_entries if e['transaction_type'] != 'Opening Balance'),
            'total_credit': sum(float(e['credit']) for e in ledger_entries if e['transaction_type'] != 'Opening Balance'),
        })

    def post(self, request):
        jv_id = (request.POST.get('jv_id') or '').strip()
        account_id = request.POST.get('account_id')
        entry_date = request.POST.get('date')
        entry_type = request.POST.get('entry_type')
        amount = request.POST.get('amount')
        reference_number = request.POST.get('reference_number')
        remarks = request.POST.get('remarks')
        start_date = (request.POST.get('start_date') or '').strip()
        end_date = (request.POST.get('end_date') or '').strip()

        def _ledger_redirect_url():
            params = {'account_id': account_id}
            if start_date:
                params['start_date'] = start_date
            if end_date:
                params['end_date'] = end_date
            return f"{reverse('supplier_ledger')}?{urlencode(params)}"

        if not account_id or not entry_date or not amount or not entry_type:
            messages.error(request, "Missing required fields for JV entry.")
            return redirect(_ledger_redirect_url() if account_id else 'supplier_ledger')

        try:
            amount_dec = Decimal(str(amount))
            if amount_dec <= 0:
                raise ValueError("Amount must be greater than zero.")
            debit_val = amount_dec if entry_type == 'Debit' else Decimal('0.00')
            credit_val = amount_dec if entry_type != 'Debit' else Decimal('0.00')

            parsed_type, parsed_id = _parse_ledger_account_id(account_id)

            if parsed_type == 'customer':
                customer = get_object_or_404(Customer, id=parsed_id, tenant=request.tenant)
                if jv_id:
                    entry = get_object_or_404(
                        CustomerLedger,
                        id=jv_id,
                        tenant=request.tenant,
                        customer=customer,
                        transaction_type='JV',
                    )
                    entry.date = entry_date
                    entry.reference_number = reference_number or ''
                    entry.debit = debit_val
                    entry.credit = credit_val
                    entry.remarks = remarks or ''
                    entry.save(update_fields=['date', 'reference_number', 'debit', 'credit', 'remarks'])
                    messages.success(request, f"Journal Voucher (JV) entry updated successfully for customer {customer.name}!")
                else:
                    CustomerLedger.objects.create(
                        tenant=request.tenant,
                        customer=customer,
                        date=entry_date,
                        transaction_type='JV',
                        reference_number=reference_number or '',
                        debit=debit_val,
                        credit=credit_val,
                        remarks=remarks or ''
                    )
                    messages.success(request, f"Journal Voucher (JV) entry of Rs. {amount} added successfully for customer {customer.name}!")
            elif parsed_type == 'supplier':
                supplier = get_object_or_404(Supplier, id=parsed_id, tenant=request.tenant)
                if jv_id:
                    entry = get_object_or_404(
                        SupplierLedger,
                        id=jv_id,
                        tenant=request.tenant,
                        supplier=supplier,
                        transaction_type='JV',
                    )
                    entry.date = entry_date
                    entry.reference_number = reference_number or ''
                    entry.debit = debit_val
                    entry.credit = credit_val
                    entry.remarks = remarks or ''
                    entry.save(update_fields=['date', 'reference_number', 'debit', 'credit', 'remarks'])
                    messages.success(request, f"Journal Voucher (JV) entry updated successfully for supplier {supplier.name}!")
                else:
                    SupplierLedger.objects.create(
                        tenant=request.tenant,
                        supplier=supplier,
                        date=entry_date,
                        transaction_type='JV',
                        reference_number=reference_number or '',
                        debit=debit_val,
                        credit=credit_val,
                        remarks=remarks or ''
                    )
                    messages.success(request, f"Journal Voucher (JV) entry of Rs. {amount} added successfully for supplier {supplier.name}!")
            else:
                messages.error(request, "Invalid account selected for JV entry.")
                return redirect('supplier_ledger')
        except Exception as e:
            messages.error(request, f"Failed to save JV entry: {str(e)}")
            
        return redirect(_ledger_redirect_url())

class SupplierPaymentView(View):
    template_name = 'accounting/supplier_payment.html'

    def get(self, request):
        suppliers = Supplier.objects.filter(tenant=request.tenant)
        payments = SupplierPayment.objects.filter(tenant=request.tenant).select_related('supplier').order_by('-payment_date')
        return render(request, self.template_name, {
            'suppliers': suppliers,
            'payments': payments,
            'today': now().date()
        })

    def post(self, request):
        try:
            data = json.loads(request.body)
            with transaction.atomic():
                supplier = get_object_or_404(Supplier, id=data['supplier_id'], tenant=request.tenant)
                payment_id = data.get('payment_id')
                payment_amount = Decimal(str(data['amount']))
                if payment_amount <= 0:
                    return JsonResponse({'success': False, 'error': 'Payment amount must be greater than zero.'}, status=400)

                adjusted_invoices = data.get('adjusted_invoices', [])
                total_allocated = sum(Decimal(str(adj.get('amount') or 0)) for adj in adjusted_invoices)
                if total_allocated > payment_amount:
                    return JsonResponse({'success': False, 'error': 'Allocated amount cannot exceed total payment amount.'}, status=400)

                payment = None
                ledger_entry = None
                if payment_id:
                    payment = get_object_or_404(SupplierPayment.objects.select_for_update(), id=payment_id, tenant=request.tenant)
                    old_ref = payment.reference_number or f"PAY-{payment.id}"
                    ledger_entry = _find_matching_payment_ledger_entry(
                        SupplierLedger,
                        {'tenant': request.tenant, 'supplier': payment.supplier},
                        old_ref,
                        payment.payment_date,
                        payment.amount,
                        'debit',
                    )
                    if payment.payment_details and 'adjusted_invoices' in payment.payment_details:
                        _apply_invoice_payment_allocations(
                            PurchaseInvoice, request.tenant, payment.payment_details['adjusted_invoices'], direction=-1
                        )

                payment_details = dict(data.get('payment_details') or {})
                payment_details['adjusted_invoices'] = adjusted_invoices

                if payment:
                    payment.supplier = supplier
                    payment.payment_date = data['payment_date']
                    payment.amount = payment_amount
                    payment.payment_mode = data['payment_mode']
                    payment.reference_number = data.get('reference_number', '')
                    payment.payment_details = payment_details
                    payment.remarks = data.get('remarks', '')
                    payment.save()
                else:
                    payment = SupplierPayment.objects.create(
                        tenant=request.tenant,
                        supplier=supplier,
                        payment_date=data['payment_date'],
                        amount=payment_amount,
                        payment_mode=data['payment_mode'],
                        reference_number=data.get('reference_number', ''),
                        payment_details=payment_details,
                        remarks=data.get('remarks', '')
                    )

                _apply_invoice_payment_allocations(PurchaseInvoice, request.tenant, adjusted_invoices, direction=1)

                new_ref = payment.reference_number or f"PAY-{payment.id}"
                new_remarks = (data.get('remarks') or '').strip() or f"Payment via {data['payment_mode']}"
                if ledger_entry:
                    ledger_entry.supplier = supplier
                    ledger_entry.date = data['payment_date']
                    ledger_entry.reference_number = new_ref
                    ledger_entry.debit = payment_amount
                    ledger_entry.credit = Decimal('0.00')
                    ledger_entry.is_adjusted = len(adjusted_invoices) > 0
                    ledger_entry.remarks = new_remarks
                    ledger_entry.save(update_fields=['supplier', 'date', 'reference_number', 'debit', 'credit', 'is_adjusted', 'remarks'])
                else:
                    SupplierLedger.objects.create(
                        tenant=request.tenant,
                        supplier=supplier,
                        date=data['payment_date'],
                        transaction_type='Payment',
                        reference_number=new_ref,
                        debit=payment_amount,
                        credit=0,
                        is_adjusted=len(adjusted_invoices) > 0,
                        remarks=new_remarks,
                    )

            return JsonResponse({'success': True, 'payment_id': payment.id})
        except Exception as e:
            return JsonResponse({'success': False, 'error': str(e)}, status=400)

class SupplierCreditBillsView(View):
    def get(self, request):
        supplier_id = request.GET.get('supplier_id')
        if not supplier_id:
            return JsonResponse([], safe=False)
            
        # Get all Credit invoices for this supplier where paid_amount < total_amount
        from django.db.models import F
        invoices = PurchaseInvoice.objects.filter(
            tenant=request.tenant,
            supplier_id=supplier_id,
            payment_mode='Credit',
            total_amount__gt=F('paid_amount')
        ).order_by('purchase_date')
        
        data = []
        for inv in invoices:
            data.append({
                'id': inv.id,
                'invoice_number': inv.invoice_number,
                'purchase_date': inv.purchase_date.strftime('%Y-%m-%d') if inv.purchase_date else '',
                'total_amount': float(inv.total_amount),
                'paid_amount': float(inv.paid_amount),
                'balance': float(inv.total_amount - inv.paid_amount)
            })
            
        return JsonResponse(data, safe=False)

class SupplierUnadjustedReturnsView(View):
    def get(self, request):
        supplier_id = request.GET.get('supplier_id')
        if not supplier_id:
            return JsonResponse([], safe=False)
            
        returns = ExpiryReturn.objects.filter(
            tenant=request.tenant,
            supplier_id=supplier_id
        ).order_by('return_date')
        
        data = []
        for ret in returns:
            allocated = 0.0
            if ret.return_details and 'adjusted_invoices' in ret.return_details:
                allocated = sum(float(adj['amount']) for adj in ret.return_details['adjusted_invoices'])
            
            balance = float(ret.total_amount) - allocated
            if balance > 0:
                data.append({
                    'id': ret.id,
                    'return_date': ret.return_date.strftime('%Y-%m-%d'),
                    'total_amount': float(ret.total_amount),
                    'allocated': allocated,
                    'balance': balance,
                    'reference': f"RET-{ret.id}"
                })
                
        return JsonResponse(data, safe=False)

class ExpiryReturnView(View):
    template_name = 'accounting/expiry_return.html'

    def get(self, request):
        suppliers = Supplier.objects.filter(tenant=request.tenant)
        returns = ExpiryReturn.objects.filter(tenant=request.tenant).order_by('-return_date')
        return render(request, self.template_name, {
            'suppliers': suppliers,
            'returns': returns,
            'today': now().date()
        })

    def post(self, request):
        try:
            data = json.loads(request.body)
            with transaction.atomic():
                supplier = get_object_or_404(Supplier, id=data['supplier_id'], tenant=request.tenant)
                return_id = data.get('return_id')

                expiry_return = None
                if return_id:
                    expiry_return = get_object_or_404(ExpiryReturn, id=return_id, tenant=request.tenant)
                    # Revert previous adjustments
                    if expiry_return.return_details and 'adjusted_invoices' in expiry_return.return_details:
                        for adj in expiry_return.return_details['adjusted_invoices']:
                            try:
                                inv = PurchaseInvoice.objects.get(id=adj['id'], tenant=request.tenant)
                                inv.paid_amount = float(inv.paid_amount) - float(adj['amount'])
                                inv.save()
                            except PurchaseInvoice.DoesNotExist:
                                pass
                    # Revert previous stock quantities
                    for item in expiry_return.items.all():
                        try:
                            batch = StockBatch.objects.get(
                                tenant=request.tenant, product=item.product, batch_number=item.batch_number
                            )
                            batch.current_quantity += int(item.quantity) * batch.product.conversion_factor
                            batch.save()
                        except StockBatch.DoesNotExist:
                            pass
                    # Delete old items and ledger
                    expiry_return.items.all().delete()
                    ref = f"RET-{expiry_return.id}"
                    SupplierLedger.objects.filter(
                        tenant=request.tenant, supplier=supplier, transaction_type='Return', reference_number=ref
                    ).delete()
                
                adjusted_invoices = data.get('adjusted_invoices', [])
                return_details = {'adjusted_invoices': adjusted_invoices}

                if expiry_return:
                    expiry_return.return_date = data['return_date']
                    expiry_return.total_amount = data['total_amount']
                    expiry_return.return_details = return_details
                    expiry_return.remarks = data.get('remarks', '')
                    expiry_return.save()
                else:
                    expiry_return = ExpiryReturn.objects.create(
                        tenant=request.tenant,
                        supplier=supplier,
                        return_date=data['return_date'],
                        total_amount=data['total_amount'],
                        return_details=return_details,
                        remarks=data.get('remarks', '')
                    )
                
                for item in data['items']:
                    batch = StockBatch.objects.get(id=item['batch_id'], tenant=request.tenant)
                    
                    # Decrease stock
                    batch.current_quantity -= int(item['quantity']) * batch.product.conversion_factor
                    if batch.current_quantity < 0:
                        batch.current_quantity = 0
                    batch.save()
                    
                    ExpiryReturnItem.objects.create(
                        tenant=request.tenant,
                        expiry_return=expiry_return,
                        product=batch.product,
                        batch_number=batch.batch_number,
                        quantity=item['quantity'],
                        rate=item['rate'],
                        amount=item['amount']
                    )

                # Process adjustments
                for adj in adjusted_invoices:
                    inv = PurchaseInvoice.objects.get(id=adj['id'], tenant=request.tenant)
                    adj_amt = float(adj['amount'])
                    inv.paid_amount = float(inv.paid_amount) + adj_amt
                    inv.save()

                SupplierLedger.objects.create(
                    tenant=request.tenant,
                    supplier=supplier,
                    date=data['return_date'],
                    transaction_type='Return',
                    reference_number=f"RET-{expiry_return.id}",
                    debit=data['total_amount'],
                    credit=0,
                    is_adjusted=len(adjusted_invoices) > 0,
                    remarks="Expiry Return"
                )

            return JsonResponse({'success': True})
        except Exception as e:
            return JsonResponse({'success': False, 'error': str(e)})

class StockBatchAutocomplete(View):
    def get(self, request):
        query = request.GET.get('q', '')
        supplier_id = request.GET.get('supplier_id')
        
        batches = StockBatch.objects.filter(tenant=request.tenant, current_quantity__gt=0)
        if query:
            batches = batches.filter(product__product_name__icontains=query)
            
        data = []
        for b in batches[:15]:
            data.append({
                'id': b.id,
                'product_name': b.product.product_name,
                'batch_number': b.batch_number,
                'expiry_date': b.expiry_date.strftime('%Y-%m-%d') if b.expiry_date else '',
                'purchase_price': float(b.purchase_price),
                'available_qty': b.current_quantity // b.product.conversion_factor
            })
        return JsonResponse(data, safe=False)

class DeleteSupplierPaymentView(View):
    def post(self, request, pk):
        try:
            with transaction.atomic():
                payment = get_object_or_404(SupplierPayment.objects.select_for_update(), id=pk, tenant=request.tenant)
                
                if payment.payment_details and 'adjusted_invoices' in payment.payment_details:
                    _apply_invoice_payment_allocations(
                        PurchaseInvoice, request.tenant, payment.payment_details['adjusted_invoices'], direction=-1
                    )
                
                ref = payment.reference_number or f"PAY-{payment.id}"
                ledger_entry = _find_matching_payment_ledger_entry(
                    SupplierLedger,
                    {'tenant': request.tenant, 'supplier': payment.supplier},
                    ref,
                    payment.payment_date,
                    payment.amount,
                    'debit',
                )
                if ledger_entry:
                    ledger_entry.delete()
                
                payment.delete()
                return JsonResponse({'success': True})
        except Exception as e:
            return JsonResponse({'success': False, 'error': str(e)})

class DeleteExpiryReturnView(View):
    def post(self, request, pk):
        try:
            with transaction.atomic():
                expiry_return = get_object_or_404(ExpiryReturn, id=pk, tenant=request.tenant)
                
                # Revert adjustments if they exist
                if expiry_return.return_details and 'adjusted_invoices' in expiry_return.return_details:
                    for adj in expiry_return.return_details['adjusted_invoices']:
                        try:
                            inv = PurchaseInvoice.objects.get(id=adj['id'], tenant=request.tenant)
                            inv.paid_amount = float(inv.paid_amount) - float(adj['amount'])
                            inv.save()
                        except PurchaseInvoice.DoesNotExist:
                            pass

                # Revert stock quantities
                for item in expiry_return.items.all():
                    try:
                        batch = StockBatch.objects.get(
                            tenant=request.tenant, 
                            product=item.product, 
                            batch_number=item.batch_number
                        )
                        batch.current_quantity += int(item.quantity) * batch.product.conversion_factor
                        batch.save()
                    except StockBatch.DoesNotExist:
                        pass
                
                # Find and delete the ledger entry
                ref = f"RET-{expiry_return.id}"
                SupplierLedger.objects.filter(
                    tenant=request.tenant,
                    supplier=expiry_return.supplier,
                    transaction_type='Return',
                    reference_number=ref
                ).delete()
                
                expiry_return.delete()
                return JsonResponse({'success': True})
        except Exception as e:
            return JsonResponse({'success': False, 'error': str(e)})


class CustomerPaymentView(View):
    template_name = 'accounting/customer_payment.html'

    def get(self, request):
        from django.db.models import Sum
        from django.db.models.functions import Coalesce

        payments = CustomerPayment.objects.filter(tenant=request.tenant).select_related('customer').order_by('-payment_date')
        
        customers = Customer.objects.filter(tenant=request.tenant).annotate(
            total_debit=Coalesce(Sum('ledger_entries__debit'), 0.0, output_field=models.DecimalField()),
            total_credit=Coalesce(Sum('ledger_entries__credit'), 0.0, output_field=models.DecimalField())
        ).order_by('name')
        
        for c in customers:
            c.current_balance = float(c.total_debit - c.total_credit)

        return render(request, self.template_name, {
            'customers': customers,
            'payments': payments,
        })

    def post(self, request):
        try:
            data = json.loads(request.body)
            with transaction.atomic():
                customer = get_object_or_404(Customer, id=data['customer_id'], tenant=request.tenant)
                payment_id = data.get('payment_id')
                payment_amount = Decimal(str(data['amount']))
                if payment_amount <= 0:
                    return JsonResponse({'success': False, 'error': 'Payment amount must be greater than zero.'}, status=400)

                adjusted_invoices = data.get('adjusted_invoices', [])
                total_allocated = sum(Decimal(str(adj.get('amount') or 0)) for adj in adjusted_invoices)
                if total_allocated > payment_amount:
                    return JsonResponse({'success': False, 'error': 'Allocated amount cannot exceed total payment amount.'}, status=400)

                payment = None
                ledger_entry = None
                if payment_id:
                    payment = get_object_or_404(CustomerPayment.objects.select_for_update(), id=payment_id, tenant=request.tenant)
                    old_ref = payment.reference_number or f"PAY-{payment.id}"
                    ledger_entry = _find_matching_payment_ledger_entry(
                        CustomerLedger,
                        {'tenant': request.tenant, 'customer': payment.customer},
                        old_ref,
                        payment.payment_date,
                        payment.amount,
                        'credit',
                    )
                    if payment.payment_details and 'adjusted_invoices' in payment.payment_details:
                        _apply_invoice_payment_allocations(
                            SaleInvoice, request.tenant, payment.payment_details['adjusted_invoices'], direction=-1
                        )

                payment_details = dict(data.get('payment_details') or {})
                payment_details['adjusted_invoices'] = adjusted_invoices

                if payment:
                    payment.customer = customer
                    payment.payment_date = data['payment_date']
                    payment.amount = payment_amount
                    payment.payment_mode = data['payment_mode']
                    payment.reference_number = data.get('reference_number', '')
                    payment.payment_details = payment_details
                    payment.remarks = data.get('remarks', '')
                    payment.save()
                else:
                    payment = CustomerPayment.objects.create(
                        tenant=request.tenant,
                        customer=customer,
                        payment_date=data['payment_date'],
                        amount=payment_amount,
                        payment_mode=data['payment_mode'],
                        reference_number=data.get('reference_number', ''),
                        payment_details=payment_details,
                        remarks=data.get('remarks', '')
                    )

                _apply_invoice_payment_allocations(SaleInvoice, request.tenant, adjusted_invoices, direction=1)

                new_ref = payment.reference_number or f"PAY-{payment.id}"
                new_remarks = (data.get('remarks') or '').strip() or f"Payment received via {data['payment_mode']}"
                if ledger_entry:
                    ledger_entry.customer = customer
                    ledger_entry.date = data['payment_date']
                    ledger_entry.reference_number = new_ref
                    ledger_entry.debit = Decimal('0.00')
                    ledger_entry.credit = payment_amount
                    ledger_entry.remarks = new_remarks
                    ledger_entry.save(update_fields=['customer', 'date', 'reference_number', 'debit', 'credit', 'remarks'])
                else:
                    CustomerLedger.objects.create(
                        tenant=request.tenant,
                        customer=customer,
                        date=data['payment_date'],
                        transaction_type='Payment',
                        reference_number=new_ref,
                        debit=0,
                        credit=payment_amount,
                        remarks=new_remarks,
                    )

            return JsonResponse({'success': True, 'payment_id': payment.id})
        except Exception as e:
            return JsonResponse({'success': False, 'error': str(e)}, status=400)


class DeleteCustomerPaymentView(View):
    def post(self, request, pk):
        try:
            with transaction.atomic():
                payment = get_object_or_404(CustomerPayment.objects.select_for_update(), id=pk, tenant=request.tenant)
                if payment.payment_details and 'adjusted_invoices' in payment.payment_details:
                    _apply_invoice_payment_allocations(
                        SaleInvoice, request.tenant, payment.payment_details['adjusted_invoices'], direction=-1
                    )
                
                ref_num = payment.reference_number or f"PAY-{payment.id}"
                ledger_entry = _find_matching_payment_ledger_entry(
                    CustomerLedger,
                    {'tenant': request.tenant, 'customer': payment.customer},
                    ref_num,
                    payment.payment_date,
                    payment.amount,
                    'credit',
                )
                if ledger_entry:
                    ledger_entry.delete()

                payment.delete()
            return JsonResponse({'success': True})
        except Exception as e:
            return JsonResponse({'success': False, 'error': str(e)})


class CustomerCreditBillsView(View):
    def get(self, request):
        customer_id = request.GET.get('customer_id')
        if not customer_id:
            return JsonResponse([], safe=False)
            
        # Get all invoices for this customer where paid_amount < total_amount and payment_mode is Credit
        from django.db.models import F
        from easypharma.models.sales import SaleInvoice
        invoices = SaleInvoice.objects.filter(
            tenant=request.tenant,
            customer_id=customer_id,
            payment_mode='Credit',
            total_amount__gt=F('paid_amount')
        ).order_by('created_at')
        
        data = []
        for inv in invoices:
            data.append({
                'id': inv.id,
                'invoice_number': inv.invoice_number,
                'created_at': inv.created_at.strftime('%Y-%m-%d') if inv.created_at else '',
                'total_amount': float(inv.total_amount),
                'paid_amount': float(inv.paid_amount),
                'balance': float(inv.total_amount - inv.paid_amount)
            })
            
        return JsonResponse(data, safe=False)


class PrintCustomerPaymentReceiptView(LoginRequiredMixin, View):
    def get(self, request, pk):
        from easypharma.models.print_setup import PrintSetup
        payment = get_object_or_404(CustomerPayment, id=pk, tenant=request.tenant)
        ps, _ = PrintSetup.objects.get_or_create(tenant=request.tenant)
        
        # Get adjusted invoices if any
        adjusted_invoices = []
        if payment.payment_details and 'adjusted_invoices' in payment.payment_details:
            from easypharma.models.sales import SaleInvoice
            for adj in payment.payment_details['adjusted_invoices']:
                try:
                    inv = SaleInvoice.objects.get(id=adj['id'], tenant=request.tenant)
                    adjusted_invoices.append({
                        'invoice_number': inv.invoice_number,
                        'date': inv.created_at.strftime('%Y-%m-%d') if inv.created_at else '',
                        'amount': adj['amount']
                    })
                except SaleInvoice.DoesNotExist:
                    pass

        return render(request, 'accounting/print_payment_receipt.html', {
            'payment': payment,
            'ps': ps,
            'adjusted_invoices': adjusted_invoices,
        })


class LedgerPaymentDetailAPIView(LoginRequiredMixin, View):
    """Return payment fields plus editable credit bills (re-adding this payment's allocations)."""

    def get(self, request, account_type, pk):
        account_type = (account_type or '').strip().lower()
        if account_type == 'supplier':
            payment = get_object_or_404(
                SupplierPayment.objects.select_related('supplier'),
                id=pk,
                tenant=request.tenant,
            )
            party_field = 'supplier'
            party = payment.supplier
            invoice_model = PurchaseInvoice
            date_field = 'purchase_date'
            order_fields = ('purchase_date', 'id')
        elif account_type == 'customer':
            payment = get_object_or_404(
                CustomerPayment.objects.select_related('customer'),
                id=pk,
                tenant=request.tenant,
            )
            party_field = 'customer'
            party = payment.customer
            invoice_model = SaleInvoice
            date_field = 'created_at'
            order_fields = ('created_at', 'id')
        else:
            return JsonResponse({'success': False, 'error': 'Invalid account type'}, status=400)

        payment_details = payment.payment_details or {}
        prior_allocations = {}
        for adj in payment_details.get('adjusted_invoices', []) or []:
            try:
                inv_id = int(adj['id'])
                prior_allocations[inv_id] = prior_allocations.get(inv_id, Decimal('0.00')) + Decimal(str(adj.get('amount') or 0))
            except (KeyError, TypeError, ValueError):
                continue

        bill_filter = Q(payment_mode='Credit', total_amount__gt=F('paid_amount'))
        if prior_allocations:
            bill_filter |= Q(id__in=list(prior_allocations.keys()))

        invoices = invoice_model.objects.filter(
            tenant=request.tenant,
            **{party_field: party},
        ).filter(bill_filter).order_by(*order_fields)

        credit_bills = []
        for inv in invoices:
            inv_total = Decimal(str(inv.total_amount or 0))
            inv_paid = Decimal(str(inv.paid_amount or 0))
            prior_amt = prior_allocations.get(inv.id, Decimal('0.00'))
            effective_paid = max(Decimal('0.00'), inv_paid - prior_amt)
            editable_balance = max(Decimal('0.00'), inv_total - effective_paid)
            dt = getattr(inv, date_field, None)
            credit_bills.append({
                'id': inv.id,
                'invoice_number': inv.invoice_number,
                'date': dt.strftime('%Y-%m-%d') if dt else '',
                'total_amount': float(inv_total),
                'paid_amount': float(effective_paid),
                'balance': float(editable_balance),
                'allocated_amount': float(prior_amt),
            })

        return JsonResponse({
            'success': True,
            'payment': {
                'id': payment.id,
                'account_type': account_type,
                'party_id': party.id,
                'party_name': party.name,
                'payment_date': payment.payment_date.strftime('%Y-%m-%d') if payment.payment_date else '',
                'amount': float(payment.amount),
                'payment_mode': payment.payment_mode,
                'reference_number': payment.reference_number or '',
                'remarks': payment.remarks or '',
                'payment_details': payment_details,
                'save_url': reverse('supplier_payment' if account_type == 'supplier' else 'customer_payment'),
            },
            'credit_bills': credit_bills,
        })


class SupplierOutstandingView(LoginRequiredMixin, View):
    template_name = 'accounting/supplier_outstanding.html'

    def dispatch(self, request, *args, **kwargs):
        from easypharma.permissions import has_module_permission
        if not has_module_permission(request.user, 'accounting'):
            messages.error(request, "Access denied. You do not have permission to access the Accounting module.")
            return redirect('home')
        return super().dispatch(request, *args, **kwargs)

    def get(self, request):
        from django.core.paginator import Paginator

        supplier_id = request.GET.get('supplier_id', 'all').strip()
        search_query = request.GET.get('q', '').strip()
        view_type = request.GET.get('view_type', 'summary').strip().lower()
        status_filter = request.GET.get('status', 'outstanding').strip().lower()
        start_date = request.GET.get('start_date', '').strip()
        end_date = request.GET.get('end_date', '').strip()
        export = request.GET.get('export', '').strip().lower()

        page = request.GET.get('page', 1)
        page_size_str = request.GET.get('page_size', '25').strip()
        try:
            page_size = int(page_size_str)
            if page_size not in [10, 25, 50, 100]:
                page_size = 25
        except (ValueError, TypeError):
            page_size = 25

        from django.db.models import F, Q

        # Fetch only suppliers who have pending outstanding balance
        outstanding_supplier_ids = PurchaseInvoice.objects.filter(
            tenant=request.tenant,
            payment_mode='Credit',
            total_amount__gt=F('paid_amount')
        ).values_list('supplier_id', flat=True).distinct()

        all_pending_suppliers = Supplier.objects.filter(
            tenant=request.tenant,
            id__in=outstanding_supplier_ids
        ).order_by('name')

        suppliers = all_pending_suppliers
        if search_query:
            suppliers = suppliers.filter(
                Q(name__icontains=search_query) |
                Q(phone__icontains=search_query) |
                Q(gst_number__icontains=search_query)
            )

        selected_supplier = None
        if supplier_id and supplier_id != 'all':
            if str(supplier_id).isdigit():
                try:
                    selected_supplier = Supplier.objects.get(id=int(supplier_id), tenant=request.tenant)
                except (Supplier.DoesNotExist, ValueError):
                    selected_supplier = None
            else:
                selected_supplier = Supplier.objects.filter(
                    tenant=request.tenant,
                    name__iexact=str(supplier_id).strip()
                ).first()
                if not selected_supplier:
                    # partial search
                    suppliers = suppliers.filter(
                        Q(name__icontains=supplier_id) | Q(phone__icontains=supplier_id)
                    )

        if selected_supplier and not suppliers.filter(id=selected_supplier.id).exists():
            suppliers = (suppliers | Supplier.objects.filter(id=selected_supplier.id)).order_by('name')

        today = now().date()

        if view_type == 'details':
            # Detailed bill-wise breakdown
            invoices_qs = PurchaseInvoice.objects.filter(tenant=request.tenant).select_related('supplier')
            if selected_supplier:
                invoices_qs = invoices_qs.filter(supplier=selected_supplier)
            if search_query:
                invoices_qs = invoices_qs.filter(
                    Q(supplier__name__icontains=search_query) |
                    Q(supplier__phone__icontains=search_query) |
                    Q(invoice_number__icontains=search_query) |
                    Q(voucher_number__icontains=search_query)
                )
            if start_date:
                invoices_qs = invoices_qs.filter(purchase_date__gte=start_date)
            if end_date:
                invoices_qs = invoices_qs.filter(purchase_date__lte=end_date)
            
            from django.db.models import F
            if status_filter == 'outstanding':
                # Cash bills are fully paid upon purchase, so outstanding only applies to Credit bills with remaining balance
                invoices_qs = invoices_qs.filter(payment_mode='Credit', total_amount__gt=F('paid_amount'))

            invoices_qs = invoices_qs.order_by('-purchase_date', '-id')

            bills = []
            grand_total_amount = 0.0
            grand_total_paid = 0.0
            grand_total_outstanding = 0.0

            for inv in invoices_qs:
                tot = float(inv.total_amount or 0)
                is_cash = (inv.payment_mode == 'Cash')

                if is_cash:
                    # Cash invoices are 100% paid at purchase
                    paid = tot
                    bal = 0.0
                    status_text = 'Paid'
                    status_badge = 'bg-success'
                else:
                    # Credit invoices
                    paid = float(inv.paid_amount or 0)
                    bal = max(0.0, float(tot - paid))
                    if paid <= 0.001:
                        status_text = 'Unpaid'
                        status_badge = 'bg-danger'
                    elif bal <= 0.001:
                        status_text = 'Paid'
                        status_badge = 'bg-success'
                    else:
                        status_text = 'Partially Paid'
                        status_badge = 'bg-warning text-dark'

                days = (today - inv.purchase_date).days if inv.purchase_date else 0

                bills.append({
                    'id': inv.id,
                    'purchase_date': inv.purchase_date,
                    'invoice_number': inv.invoice_number,
                    'voucher_number': inv.voucher_number or '—',
                    'supplier_id': inv.supplier.id if inv.supplier else None,
                    'supplier_name': inv.supplier.name if inv.supplier else 'Unknown',
                    'supplier_phone': inv.supplier.phone if inv.supplier else '',
                    'payment_mode': inv.payment_mode,
                    'total_amount': tot,
                    'paid_amount': paid,
                    'outstanding': bal,
                    'days': days,
                    'status_text': status_text,
                    'status_badge': status_badge,
                })
                grand_total_amount += tot
                grand_total_paid += paid
                grand_total_outstanding += bal

            # CSV Export
            if export == 'csv':
                import csv
                from django.http import HttpResponse
                response = HttpResponse(content_type='text/csv')
                filename = f"Supplier_Outstanding_Details_{today.strftime('%Y%m%d')}.csv"
                response['Content-Disposition'] = f'attachment; filename="{filename}"'
                writer = csv.writer(response)
                writer.writerow(['EasyPharma - Supplier Outstanding Details Report'])
                writer.writerow([f'As on: {today.strftime("%d-%b-%Y")} | Supplier: {selected_supplier.name if selected_supplier else "All Suppliers"} | Status: {status_filter.capitalize()}'])
                writer.writerow([])
                writer.writerow(['#', 'Date', 'Supplier Name', 'Invoice No', 'Voucher No', 'Payment Mode', 'Total Amount (Rs.)', 'Paid Amount (Rs.)', 'Outstanding Balance (Rs.)', 'Ageing (Days)', 'Status'])
                for idx, b in enumerate(bills, 1):
                    writer.writerow([
                        idx,
                        b['purchase_date'].strftime('%Y-%m-%d') if b['purchase_date'] else '',
                        b['supplier_name'],
                        b['invoice_number'],
                        b['voucher_number'],
                        b['payment_mode'],
                        f"{b['total_amount']:.2f}",
                        f"{b['paid_amount']:.2f}",
                        f"{b['outstanding']:.2f}",
                        b['days'],
                        b['status_text']
                    ])
                writer.writerow([])
                writer.writerow(['Total', '', '', '', '', '', f"{grand_total_amount:.2f}", f"{grand_total_paid:.2f}", f"{grand_total_outstanding:.2f}", '', ''])
                return response

            # Pagination for Details
            paginator = Paginator(bills, page_size)
            page_obj = paginator.get_page(page)

            context = {
                'suppliers': suppliers,
                'all_pending_suppliers': all_pending_suppliers,
                'supplier_id': supplier_id,
                'search_query': search_query,
                'selected_supplier': selected_supplier,
                'view_type': 'details',
                'status_filter': status_filter,
                'start_date': start_date,
                'end_date': end_date,
                'bills': page_obj,
                'page_obj': page_obj,
                'paginator': paginator,
                'page_size': page_size,
                'total_bills_count': len(bills),
                'grand_total_amount': grand_total_amount,
                'grand_total_paid': grand_total_paid,
                'grand_total_outstanding': grand_total_outstanding,
                'unique_suppliers_count': len(set(b['supplier_name'] for b in bills if b['outstanding'] > 0.001)),
            }
            return render(request, self.template_name, context)

        else:
            # Summary View - High performance single aggregated query
            from django.db.models import Sum, Count, Q, F, DecimalField, Value
            from django.db.models.functions import Coalesce

            invoices_qs = PurchaseInvoice.objects.filter(tenant=request.tenant)
            if start_date:
                invoices_qs = invoices_qs.filter(purchase_date__gte=start_date)
            if end_date:
                invoices_qs = invoices_qs.filter(purchase_date__lte=end_date)
            if selected_supplier:
                invoices_qs = invoices_qs.filter(supplier=selected_supplier)

            # Aggregate per supplier in ONE single query
            # Cash invoices are 100% paid upon purchase; Credit invoices check remaining balance
            supplier_stats = invoices_qs.values('supplier_id').annotate(
                total_invoices=Count('id'),
                pending_invoices=Count('id', filter=Q(payment_mode='Credit', total_amount__gt=F('paid_amount'))),
                total_amt=Coalesce(Sum('total_amount'), Value(0, output_field=DecimalField())),
                cash_paid=Coalesce(Sum('total_amount', filter=Q(payment_mode='Cash')), Value(0, output_field=DecimalField())),
                credit_paid=Coalesce(Sum('paid_amount', filter=Q(payment_mode='Credit')), Value(0, output_field=DecimalField())),
            )
            stats_map = {item['supplier_id']: item for item in supplier_stats}

            target_suppliers = [selected_supplier] if selected_supplier else list(suppliers)
            summary_list = []
            grand_total_invoices = 0
            grand_total_pending_invoices = 0
            grand_total_amount = 0.0
            grand_total_paid = 0.0
            grand_total_outstanding = 0.0
            suppliers_with_balance_count = 0

            for sup in target_suppliers:
                if not sup:
                    continue
                stat = stats_map.get(sup.id)
                inv_count = stat['total_invoices'] if stat else 0
                pending_inv_count = stat['pending_invoices'] if stat else 0
                tot_amt = float(stat['total_amt']) if stat else 0.0
                cash_amt = float(stat['cash_paid']) if stat else 0.0
                credit_amt = float(stat['credit_paid']) if stat else 0.0
                paid_amt = cash_amt + credit_amt
                bal_amt = max(0.0, tot_amt - paid_amt)

                # Filter by status if requested
                if status_filter == 'outstanding' and bal_amt <= 0.001 and not selected_supplier:
                    continue
                elif status_filter == 'all' and inv_count == 0 and not selected_supplier:
                    continue

                if bal_amt > 0.001:
                    suppliers_with_balance_count += 1

                summary_list.append({
                    'supplier': sup,
                    'total_invoices': inv_count,
                    'pending_invoices': pending_inv_count,
                    'total_amount': tot_amt,
                    'paid_amount': paid_amt,
                    'outstanding': bal_amt,
                })

                grand_total_invoices += inv_count
                grand_total_pending_invoices += pending_inv_count
                grand_total_amount += tot_amt
                grand_total_paid += paid_amt
                grand_total_outstanding += bal_amt

            # CSV Export
            if export == 'csv':
                import csv
                from django.http import HttpResponse
                response = HttpResponse(content_type='text/csv')
                filename = f"Supplier_Outstanding_Summary_{today.strftime('%Y%m%d')}.csv"
                response['Content-Disposition'] = f'attachment; filename="{filename}"'
                writer = csv.writer(response)
                writer.writerow(['EasyPharma - Supplier Outstanding Summary Report'])
                writer.writerow([f'As on: {today.strftime("%d-%b-%Y")} | Supplier: {selected_supplier.name if selected_supplier else "All Suppliers"} | Status: {status_filter.capitalize()}'])
                writer.writerow([])
                writer.writerow(['#', 'Supplier Name', 'Phone', 'GST Number', 'Total Bills', 'Pending Bills', 'Total Purchases (Rs.)', 'Total Paid (Rs.)', 'Net Outstanding (Rs.)'])
                for idx, item in enumerate(summary_list, 1):
                    writer.writerow([
                        idx,
                        item['supplier'].name,
                        item['supplier'].phone or '',
                        item['supplier'].gst_number or '',
                        item['total_invoices'],
                        item['pending_invoices'],
                        f"{item['total_amount']:.2f}",
                        f"{item['paid_amount']:.2f}",
                        f"{item['outstanding']:.2f}"
                    ])
                writer.writerow([])
                writer.writerow(['Total', '', '', '', grand_total_invoices, grand_total_pending_invoices, f"{grand_total_amount:.2f}", f"{grand_total_paid:.2f}", f"{grand_total_outstanding:.2f}"])
                return response

            # Pagination for Summary
            paginator = Paginator(summary_list, page_size)
            page_obj = paginator.get_page(page)

            context = {
                'suppliers': suppliers,
                'all_pending_suppliers': all_pending_suppliers,
                'supplier_id': supplier_id,
                'search_query': search_query,
                'selected_supplier': selected_supplier,
                'view_type': 'summary',
                'status_filter': status_filter,
                'start_date': start_date,
                'end_date': end_date,
                'summary_list': page_obj,
                'page_obj': page_obj,
                'paginator': paginator,
                'page_size': page_size,
                'grand_total_invoices': grand_total_invoices,
                'grand_total_pending_invoices': grand_total_pending_invoices,
                'grand_total_amount': grand_total_amount,
                'grand_total_paid': grand_total_paid,
                'grand_total_outstanding': grand_total_outstanding,
                'suppliers_with_balance_count': suppliers_with_balance_count,
            }
            return render(request, self.template_name, context)


# ══════════════════════════════════════════════════════════════════════
# EXPENSE MANAGEMENT VIEWS
# ══════════════════════════════════════════════════════════════════════

DEFAULT_EXPENSE_CATEGORIES = [
    {'name': 'Shop Rent', 'icon': 'fa-building', 'description': 'Monthly shop / pharmacy rent'},
    {'name': 'Electricity & Power', 'icon': 'fa-bolt', 'description': 'Electricity bills, power backup'},
    {'name': 'Staff Salary & Wages', 'icon': 'fa-users', 'description': 'Salaries, overtime, pharmacist fees'},
    {'name': 'Tea & Refreshment', 'icon': 'fa-mug-hot', 'description': 'Daily tea, coffee, snacks, drinking water'},
    {'name': 'Shop Maintenance & Repairs', 'icon': 'fa-screwdriver-wrench', 'description': 'AC, refrigeration, furniture repairs'},
    {'name': 'Stationery & Printing', 'icon': 'fa-print', 'description': 'Billing rolls, registers, bags, printing'},
    {'name': 'Transportation & Delivery', 'icon': 'fa-truck', 'description': 'Courier, local delivery, petrol / conveyance'},
    {'name': 'Packaging & Carry Bags', 'icon': 'fa-box', 'description': 'Carry bags, envelopes, medicine pouches'},
    {'name': 'Internet & Software / Telecom', 'icon': 'fa-wifi', 'description': 'Broadband, mobile recharge, software subs'},
    {'name': 'Taxes, Licenses & Legal', 'icon': 'fa-file-invoice-dollar', 'description': 'Drug license renewal, trade tax, CA fees'},
    {'name': 'Miscellaneous & Daily Expenses', 'icon': 'fa-receipt', 'description': 'Other incidental pharmacy expenses'},
]

def seed_default_expense_categories(tenant):
    """Seed default expense categories for a tenant if none exist."""
    if not tenant:
        return
    if ExpenseCategory.objects.filter(tenant=tenant).count() == 0:
        for cat in DEFAULT_EXPENSE_CATEGORIES:
            ExpenseCategory.objects.create(
                tenant=tenant,
                name=cat['name'],
                icon=cat['icon'],
                description=cat['description'],
                is_active=True
            )


class ExpenseListView(LoginRequiredMixin, View):
    template_name = 'accounting/expenses.html'

    def get(self, request):
        seed_default_expense_categories(request.tenant)
        
        categories = ExpenseCategory.objects.filter(tenant=request.tenant, is_active=True).order_by('name')
        
        # Filters
        start_date = request.GET.get('start_date')
        end_date = request.GET.get('end_date')
        category_id = request.GET.get('category_id')
        payment_mode = request.GET.get('payment_mode')
        search_query = request.GET.get('q', '').strip()
        
        qs = Expense.objects.filter(tenant=request.tenant).select_related('category')
        
        # Default date filter: Current Month if no dates provided
        today = now().date()
        if not start_date and not end_date:
            start_date = today.replace(day=1).strftime('%Y-%m-%d')
            end_date = today.strftime('%Y-%m-%d')
        
        if start_date:
            qs = qs.filter(expense_date__gte=start_date)
        if end_date:
            qs = qs.filter(expense_date__lte=end_date)
        if category_id:
            qs = qs.filter(category_id=category_id)
        if payment_mode:
            qs = qs.filter(payment_mode=payment_mode)
        if search_query:
            qs = qs.filter(
                Q(title__icontains=search_query) |
                Q(paid_to__icontains=search_query) |
                Q(reference_number__icontains=search_query) |
                Q(notes__icontains=search_query) |
                Q(expense_number__icontains=search_query)
            )

        # Metrics
        today_total = Expense.objects.filter(tenant=request.tenant, expense_date=today).aggregate(Sum('amount'))['amount__sum'] or 0
        current_month_start = today.replace(day=1)
        month_total = Expense.objects.filter(tenant=request.tenant, expense_date__gte=current_month_start, expense_date__lte=today).aggregate(Sum('amount'))['amount__sum'] or 0
        filtered_total = qs.aggregate(Sum('amount'))['amount__sum'] or 0
        total_count = qs.count()

        # Category breakdown for the filtered period
        category_breakdown = []
        for cat in categories:
            cat_sum = qs.filter(category=cat).aggregate(Sum('amount'))['amount__sum'] or 0
            if cat_sum > 0:
                perc = (float(cat_sum) / float(filtered_total) * 100) if filtered_total > 0 else 0
                category_breakdown.append({
                    'category': cat,
                    'amount': cat_sum,
                    'percentage': round(perc, 1)
                })
        category_breakdown.sort(key=lambda x: x['amount'], reverse=True)

        # Pagination
        page = request.GET.get('page', 1)
        paginator = Paginator(qs, 25)
        page_obj = paginator.get_page(page)

        return render(request, self.template_name, {
            'expenses': page_obj,
            'page_obj': page_obj,
            'categories': categories,
            'payment_modes': Expense.PAYMENT_MODES,
            'start_date': start_date,
            'end_date': end_date,
            'category_id': category_id,
            'payment_mode': payment_mode,
            'search_query': search_query,
            'today_total': today_total,
            'month_total': month_total,
            'filtered_total': filtered_total,
            'total_count': total_count,
            'category_breakdown': category_breakdown,
            'today': today,
        })


class ExpenseCreateView(LoginRequiredMixin, View):
    def post(self, request):
        try:
            category_id = request.POST.get('category_id')
            title = request.POST.get('title', '').strip()
            expense_date = request.POST.get('expense_date') or now().date().strftime('%Y-%m-%d')
            amount = request.POST.get('amount')
            payment_mode = request.POST.get('payment_mode', 'Cash')
            paid_to = request.POST.get('paid_to', '').strip()
            reference_number = request.POST.get('reference_number', '').strip()
            notes = request.POST.get('notes', '').strip()

            if not title or not amount or float(amount) <= 0:
                if request.headers.get('x-requested-with') == 'XMLHttpRequest':
                    return JsonResponse({'success': False, 'error': 'Title and valid positive amount are required.'}, status=400)
                messages.error(request, 'Title and valid positive amount are required.')
                return redirect('expense_list')

            category = None
            if category_id:
                category = ExpenseCategory.objects.filter(id=category_id, tenant=request.tenant).first()

            exp = Expense.objects.create(
                tenant=request.tenant,
                category=category,
                title=title,
                expense_date=expense_date,
                amount=amount,
                payment_mode=payment_mode,
                paid_to=paid_to,
                reference_number=reference_number,
                notes=notes
            )

            if request.headers.get('x-requested-with') == 'XMLHttpRequest':
                return JsonResponse({
                    'success': True,
                    'message': f'Expense #{exp.expense_number} of ₹{exp.amount} recorded successfully!',
                    'id': exp.id,
                    'expense_number': exp.expense_number
                })

            messages.success(request, f'Expense #{exp.expense_number} of ₹{exp.amount} recorded successfully!')
            return redirect('expense_list')

        except Exception as e:
            if request.headers.get('x-requested-with') == 'XMLHttpRequest':
                return JsonResponse({'success': False, 'error': str(e)}, status=400)
            messages.error(request, f'Error saving expense: {str(e)}')
            return redirect('expense_list')


class ExpenseUpdateView(LoginRequiredMixin, View):
    def get(self, request, pk):
        exp = get_object_or_404(Expense, id=pk, tenant=request.tenant)
        return JsonResponse({
            'success': True,
            'id': exp.id,
            'expense_number': exp.expense_number,
            'category_id': exp.category_id or '',
            'title': exp.title,
            'expense_date': exp.expense_date.strftime('%Y-%m-%d') if exp.expense_date else '',
            'amount': float(exp.amount),
            'payment_mode': exp.payment_mode,
            'paid_to': exp.paid_to or '',
            'reference_number': exp.reference_number or '',
            'notes': exp.notes or ''
        })

    def post(self, request, pk):
        try:
            exp = get_object_or_404(Expense, id=pk, tenant=request.tenant)
            category_id = request.POST.get('category_id')
            title = request.POST.get('title', '').strip()
            expense_date = request.POST.get('expense_date') or exp.expense_date
            amount = request.POST.get('amount')
            payment_mode = request.POST.get('payment_mode', 'Cash')
            paid_to = request.POST.get('paid_to', '').strip()
            reference_number = request.POST.get('reference_number', '').strip()
            notes = request.POST.get('notes', '').strip()

            if not title or not amount or float(amount) <= 0:
                messages.error(request, 'Title and valid positive amount are required.')
                return redirect('expense_list')

            category = None
            if category_id:
                category = ExpenseCategory.objects.filter(id=category_id, tenant=request.tenant).first()

            exp.category = category
            exp.title = title
            exp.expense_date = expense_date
            exp.amount = amount
            exp.payment_mode = payment_mode
            exp.paid_to = paid_to
            exp.reference_number = reference_number
            exp.notes = notes
            exp.save()

            if request.headers.get('x-requested-with') == 'XMLHttpRequest':
                return JsonResponse({
                    'success': True,
                    'message': f'Expense #{exp.expense_number} updated successfully!'
                })

            messages.success(request, f'Expense #{exp.expense_number} updated successfully!')
            return redirect('expense_list')

        except Exception as e:
            if request.headers.get('x-requested-with') == 'XMLHttpRequest':
                return JsonResponse({'success': False, 'error': str(e)}, status=400)
            messages.error(request, f'Error updating expense: {str(e)}')
            return redirect('expense_list')


class ExpenseDeleteView(LoginRequiredMixin, View):
    def post(self, request, pk):
        try:
            exp = get_object_or_404(Expense, id=pk, tenant=request.tenant)
            num = exp.expense_number
            exp.delete()
            if request.headers.get('x-requested-with') == 'XMLHttpRequest':
                return JsonResponse({'success': True, 'message': f'Expense #{num} deleted successfully.'})
            messages.success(request, f'Expense #{num} deleted successfully.')
            return redirect('expense_list')
        except Exception as e:
            if request.headers.get('x-requested-with') == 'XMLHttpRequest':
                return JsonResponse({'success': False, 'error': str(e)}, status=400)
            messages.error(request, f'Error deleting expense: {str(e)}')
            return redirect('expense_list')


class ExpenseCategoryCreateView(LoginRequiredMixin, View):
    def post(self, request):
        try:
            name = request.POST.get('name', '').strip()
            icon = request.POST.get('icon', 'fa-receipt').strip()
            description = request.POST.get('description', '').strip()

            if not name:
                if request.headers.get('x-requested-with') == 'XMLHttpRequest':
                    return JsonResponse({'success': False, 'error': 'Category name is required.'}, status=400)
                messages.error(request, 'Category name is required.')
                return redirect('expense_list')

            cat, created = ExpenseCategory.objects.get_or_create(
                tenant=request.tenant,
                name__iexact=name,
                defaults={
                    'name': name,
                    'icon': icon or 'fa-receipt',
                    'description': description,
                    'is_active': True
                }
            )

            if request.headers.get('x-requested-with') == 'XMLHttpRequest':
                return JsonResponse({
                    'success': True,
                    'id': cat.id,
                    'name': cat.name,
                    'icon': cat.icon,
                    'created': created
                })

            messages.success(request, f'Category "{cat.name}" added successfully!')
            return redirect('expense_list')
        except Exception as e:
            if request.headers.get('x-requested-with') == 'XMLHttpRequest':
                return JsonResponse({'success': False, 'error': str(e)}, status=400)
            messages.error(request, f'Error adding category: {str(e)}')
            return redirect('expense_list')


class ExpenseExportCSVView(LoginRequiredMixin, View):
    def get(self, request):
        import csv
        from django.http import HttpResponse
        
        start_date = request.GET.get('start_date')
        end_date = request.GET.get('end_date')
        category_id = request.GET.get('category_id')
        payment_mode = request.GET.get('payment_mode')
        search_query = request.GET.get('q', '').strip()

        qs = Expense.objects.filter(tenant=request.tenant).select_related('category')
        if start_date:
            qs = qs.filter(expense_date__gte=start_date)
        if end_date:
            qs = qs.filter(expense_date__lte=end_date)
        if category_id:
            qs = qs.filter(category_id=category_id)
        if payment_mode:
            qs = qs.filter(payment_mode=payment_mode)
        if search_query:
            qs = qs.filter(
                Q(title__icontains=search_query) |
                Q(paid_to__icontains=search_query) |
                Q(reference_number__icontains=search_query) |
                Q(notes__icontains=search_query)
            )

        response = HttpResponse(content_type='text/csv')
        response['Content-Disposition'] = f'attachment; filename="Expenses_Report_{now().strftime("%Y%m%d_%H%M")}.csv"'

        writer = csv.writer(response)
        writer.writerow(['Voucher No.', 'Date', 'Category', 'Title / Particulars', 'Paid To', 'Payment Mode', 'Reference No.', 'Amount (Rs.)', 'Notes'])

        total_amt = 0
        for exp in qs:
            total_amt += float(exp.amount)
            writer.writerow([
                exp.expense_number or f'EXP-{exp.id}',
                exp.expense_date.strftime('%d-%m-%Y') if exp.expense_date else '',
                exp.category.name if exp.category else 'General',
                exp.title,
                exp.paid_to or '',
                exp.payment_mode,
                exp.reference_number or '',
                f'{float(exp.amount):.2f}',
                exp.notes or ''
            ])

        writer.writerow([])
        writer.writerow(['Total', '', '', '', '', '', '', f'{total_amt:.2f}', ''])
        return response

