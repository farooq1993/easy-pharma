from decimal import Decimal
from datetime import timedelta
from unittest.mock import Mock, patch

from django.contrib.auth import get_user_model
from django.contrib.messages.storage.fallback import FallbackStorage
from django.contrib.sessions.middleware import SessionMiddleware
from django.core.cache import cache
from django.test import RequestFactory, SimpleTestCase, TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.db import IntegrityError, connection, transaction
from django.utils import timezone

import json
from easypharma.models.Items import DrugCompany, ProductTax, Products
from easypharma.models.general_setup import GeneralSetup
from easypharma.models.purchase_invoice import (
    OpeningStock,
    OpeningStockItem,
    PurchaseInvoice,
    PurchaseItem,
    Supplier,
)
from easypharma.models.sales import Customer, SaleInvoice, SaleItem, SalesReturn, SalesReturnItem
from easypharma.models.doctor import DoctorModel
from easypharma.models.print_setup import PrintSetup
from easypharma.models.stock import StockBatch, StockDiscard
from easypharma.dashboard_cache import invalidate_dashboard_context
from easypharma.views.reports import DailySaleReportView, StockReportView, _stock_report_cache_version_key
from easypharma.views.utility import ExpiredStockView, StockMismatchView
from easypharma.views.purchase import (
    OpeningStockEntryView,
    PurchaseEntryView,
    UpdateStockBatchView,
)
from easypharma.views.master import AIProductAutoFillAPI
from easypharma.views.master import MasterCRUDView
from easypharma.views.sales import (SalesReturnView, SalesReturnListView, SalesReturnDeleteView,
                                   SalesReturnDetailAPIView, CustomerInvoicesAPIView,
                                   InvoiceItemsAPIView, ProductSalesHistoryAPIView, POSPatientSearchAPI, POSView,
                                   PrintInvoiceView, calculate_sale_summary)
from easypharma.middleware import RequestLoggingMiddleware
from tenants.models import Tenant


class DashboardCacheInvalidationTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username='dashboard-cache-owner',
            user_type='tenant_owner',
            password='secret123',
        )
        self.tenant = Tenant.objects.create(
            name='Dashboard Cache Tenant',
            subdomain='dashboard-cache',
            pharmacy_name='Dashboard Cache Pharmacy',
            owner=self.user,
        )

    def test_saving_sale_invalidates_cached_dashboard_after_commit(self):
        cache_key = f'dashboard_dynamic_context_v11:{self.tenant.id}:today'
        cache.set(cache_key, {'period_revenue': 0}, 60)

        with self.captureOnCommitCallbacks(execute=True):
            SaleInvoice.objects.create(
                tenant=self.tenant,
                invoice_number='DASH-0001',
                user=self.user,
                total_amount=Decimal('250.00'),
            )

        self.assertIsNone(cache.get(cache_key))

    def test_dashboard_cache_invalidation_clears_all_periods_for_tenant(self):
        cache_key = f'dashboard_dynamic_context_v11:{self.tenant.id}:month'
        cache.set(cache_key, {'period_revenue': 0}, 60)

        invalidate_dashboard_context(self.tenant.id)

        self.assertIsNone(cache.get(cache_key))


class DailySaleReportViewTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username='tester',
            user_type='tenant_owner',
            password='secret123',
        )
        self.tenant = Tenant.objects.create(
            name='Test Tenant',
            subdomain='testtenant',
            pharmacy_name='Test Pharmacy',
            address='Test Address',
            phone='1234567890',
            city='Test City',
            license_number='LIC-001',
            owner=self.user,
        )
        self.factory = RequestFactory()

    def test_invoice_summary_keeps_exact_total_without_forced_rupee_rounding(self):
        summary = calculate_sale_summary(2634.75, 131.74, 0)

        self.assertEqual(summary['sub_total'], Decimal('2634.75'))
        self.assertEqual(summary['tax_amount'], Decimal('131.74'))
        self.assertEqual(summary['total_amount'], Decimal('2766.49'))
        self.assertEqual(summary['round_off'], Decimal('0.00'))

    def test_daily_sale_report_subtracts_returns_from_total_amount(self):
        sale = SaleInvoice.objects.create(
            tenant=self.tenant,
            invoice_number='INV-0001',
            user=self.user,
            sub_total=Decimal('1000.00'),
            tax_amount=Decimal('0.00'),
            discount_amount=Decimal('0.00'),
            total_amount=Decimal('1000.00'),
        )
        SalesReturn.objects.create(
            tenant=self.tenant,
            sale_invoice=sale,
            return_qty=1,
            return_amount=Decimal('200.00'),
        )

        old_sale = SaleInvoice.objects.create(
            tenant=self.tenant,
            invoice_number='INV-0002',
            user=self.user,
            sub_total=Decimal('500.00'),
            tax_amount=Decimal('0.00'),
            discount_amount=Decimal('0.00'),
            total_amount=Decimal('500.00'),
        )
        SaleInvoice.objects.filter(id=old_sale.id).update(created_at=timezone.now() - timedelta(days=1))
        old_sale.refresh_from_db()
        old_return = SalesReturn.objects.create(
            tenant=self.tenant,
            sale_invoice=old_sale,
            return_qty=1,
            return_amount=Decimal('150.00'),
        )
        old_return.return_at = timezone.now() - timedelta(days=1)
        old_return.save(update_fields=['return_at'])

        request = self.factory.get('/')
        request.user = self.user
        request.tenant = self.tenant

        view = DailySaleReportView()
        context = view.get_report_context(request, sale.created_at.date(), 'all')

        self.assertEqual(context['daily_stats']['gross_total_amount'], Decimal('1000.00'))
        self.assertEqual(context['daily_stats']['total_return_amount'], Decimal('200.00'))
        self.assertEqual(context['daily_stats']['total_amount'], Decimal('800.00'))


class StockReportExpiredBatchTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username='expired-report-owner',
            user_type='tenant_owner',
            password='secret123',
        )
        self.tenant = Tenant.objects.create(
            name='Expired Report Tenant',
            subdomain='expiredreport',
            pharmacy_name='Expired Report Pharmacy',
            address='Test Address',
            phone='1234567890',
            city='Test City',
            license_number='LIC-EXPIRED-REPORT',
            owner=self.user,
        )
        product = Products.objects.create(
            tenant=self.tenant,
            product_name='Expired Report Medicine',
            product_hsn_code='3004',
            conversion_factor=150,
        )
        StockBatch.objects.create(
            tenant=self.tenant,
            product=product,
            batch_number='EXPIRED-REPORT-BATCH',
            expiry_date=timezone.localdate().replace(day=1) - timedelta(days=1),
            purchase_price=Decimal('10.00'),
            mrp=Decimal('60.00'),
            initial_quantity=30,
            current_quantity=30,
        )
        self.factory = RequestFactory()

    def test_expired_physical_stock_is_marked_not_saleable_in_html_and_csv(self):
        html_request = self.factory.get('/reports/stock/', {'search': 'Expired Report Medicine'})
        html_request.user = self.user
        html_request.tenant = self.tenant
        csv_request = self.factory.get(
            '/reports/stock/',
            {'search': 'Expired Report Medicine', 'csv': '1'},
        )
        csv_request.user = self.user
        csv_request.tenant = self.tenant

        with patch('easypharma.views.reports._stock_report_cache_enabled', return_value=False):
            html_response = StockReportView().get(html_request)
            csv_response = StockReportView().get(csv_request)

        self.assertContains(html_response, 'Expired - Not saleable in POS')
        self.assertContains(html_response, 'Physical Stock (Units)')
        self.assertContains(csv_response, 'Expired - Not saleable in POS')


class PrintInvoiceViewTests(TestCase):
    def test_a4_bill_prints_referring_doctor_qualification(self):
        user = get_user_model().objects.create_user(
            username='print-tester',
            user_type='tenant_owner',
            password='secret123',
        )
        tenant = Tenant.objects.create(
            name='Print Tenant',
            subdomain='printtenant',
            pharmacy_name='Print Pharmacy',
            owner=user,
        )
        DoctorModel.objects.create(
            tenant=tenant,
            name='Alan Doe',
            qualification='MBBS',
        )
        invoice = SaleInvoice.objects.create(
            tenant=tenant,
            invoice_number='INV-PRINT-001',
            user=user,
            doctor_name='DR. ALAN DOE',
        )

        request = RequestFactory().get(f'/pos/print/{invoice.id}/')
        request.user = user
        request.tenant = tenant
        response = PrintInvoiceView().get(request, invoice.id)
        printed_bill = response.content.decode()

        self.assertIn('Ref. Doctor :', printed_bill)
        self.assertIn('DR. ALAN DOE, MBBS', printed_bill)
        self.assertIn('ORDER SUMMARY', printed_bill)

    def test_a5_print_uses_one_copy_per_a5_sheet(self):
        user = get_user_model().objects.create_user(
            username='a5-print-tester',
            user_type='tenant_owner',
            password='secret123',
        )
        tenant = Tenant.objects.create(
            name='A5 Print Tenant',
            subdomain='a5printtenant',
            pharmacy_name='A5 Print Pharmacy',
            owner=user,
        )
        invoice = SaleInvoice.objects.create(
            tenant=tenant,
            invoice_number='INV-A5-001',
            user=user,
        )
        PrintSetup.objects.create(tenant=tenant, paper_size='A5')

        request = RequestFactory().get(f'/pos/print/{invoice.id}/')
        request.user = user
        request.tenant = tenant
        response = PrintInvoiceView().get(request, invoice.id)
        printed_bill = response.content.decode()

        self.assertIn('size: A5 portrait', printed_bill)
        self.assertIn('height: 210mm', printed_bill)
        self.assertIn('page-break-before: always', printed_bill)
        self.assertEqual(printed_bill.count('<div class="copy">'), 2)


class SalesReturnFlowTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username='return-tester',
            user_type='tenant_owner',
            password='secret123',
        )
        self.tenant = Tenant.objects.create(
            name='Return Test Tenant',
            subdomain='returntest',
            pharmacy_name='Return Test Pharmacy',
            address='Test Address',
            phone='1234567890',
            city='Test City',
            license_number='LIC-RETURN-001',
            owner=self.user,
        )
        self.factory = RequestFactory()
        self.setup = GeneralSetup.objects.create(tenant=self.tenant, sale_type='strip')
        self.product = Products.objects.create(
            tenant=self.tenant,
            product_name='Test Medicine',
            product_hsn_code='3004',
            conversion_factor=10,
        )
        self.batch = StockBatch.objects.create(
            tenant=self.tenant,
            product=self.product,
            batch_number='BATCH-1',
            expiry_date=timezone.localdate() + timedelta(days=365),
            purchase_price=Decimal('100.00'),
            mrp=Decimal('200.00'),
            initial_quantity=30,
            current_quantity=10,
        )
        self.invoice = SaleInvoice.objects.create(
            tenant=self.tenant,
            invoice_number='INV-RETURN-001',
            user=self.user,
            total_amount=Decimal('400.00'),
        )
        self.sale_item = SaleItem.objects.create(
            tenant=self.tenant,
            sale_invoice=self.invoice,
            product=self.product,
            batch_number=self.batch.batch_number,
            quantity=2,
            unit_price=Decimal('200.00'),
            total_amount=Decimal('400.00'),
        )

    def test_pos_page_renders_batch_selection_modal(self):
        request = self.factory.get('/pos/')
        request.tenant = self.tenant
        request.user = self.user

        response = POSView().get(request)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'batchSelectModal')
        self.assertContains(response, 'Select stock batch')
        self.assertContains(response, 'batchSelectList')

    def create_expired_pos_batch(self, product_name, batch_number):
        product = Products.objects.create(
            tenant=self.tenant,
            product_name=product_name,
            product_hsn_code='3004',
        )
        return StockBatch.objects.create(
            tenant=self.tenant,
            product=product,
            batch_number=batch_number,
            expiry_date=timezone.localdate().replace(day=1) - timedelta(days=1),
            purchase_price=Decimal('100.00'),
            mrp=Decimal('200.00'),
            initial_quantity=100,
            current_quantity=100,
        )

    def post_pos_sale(self, product, batch_id=None):
        item = {
            'product_id': product.id,
            'quantity': 1,
            'price': 100,
        }
        if batch_id is not None:
            item['batch_id'] = batch_id
        data = {
            'date': timezone.localdate().isoformat(),
            'patient_name': 'Test Patient',
            'patient_address': 'Test Address',
            'doctor_name': '',
            'payment_mode': 'Cash',
            'sub_total': 100,
            'tax_amount': 0,
            'discount_amount': 0,
            'total_amount': 100,
            'items': [item],
        }
        request = self.factory.post('/pos/', json.dumps(data), content_type='application/json')
        request.tenant = self.tenant
        request.user = self.user
        return POSView().post(request)

    def test_pos_sale_rejects_an_expired_batch(self):
        expired_batch = self.create_expired_pos_batch('Expired Test Medicine', 'BATCH-EXPIRED')
        response = self.post_pos_sale(expired_batch.product, expired_batch.id)
        result = json.loads(response.content)
        self.assertFalse(result['success'])
        self.assertIn('expired', result['error'].lower())
        expired_batch.refresh_from_db()
        self.assertEqual(expired_batch.current_quantity, 100)
        self.assertEqual(SaleInvoice.objects.filter(tenant=self.tenant).count(), 1)

    def test_pos_sale_without_batch_id_does_not_fallback_to_expired_stock(self):
        expired_batch = self.create_expired_pos_batch(
            'Expired Fallback Medicine',
            'BATCH-EXPIRED-FALLBACK',
        )
        response = self.post_pos_sale(expired_batch.product)
        result = json.loads(response.content)
        self.assertFalse(result['success'])
        self.assertIn('no stock available', result['error'].lower())
        expired_batch.refresh_from_db()
        self.assertEqual(expired_batch.current_quantity, 100)
        self.assertEqual(SaleInvoice.objects.filter(tenant=self.tenant).count(), 1)

    def post_return(self, data):
        request = self.factory.post('/pos/returns/create/', data)
        request.tenant = self.tenant
        request.user = self.user
        SessionMiddleware(lambda req: None).process_request(request)
        request.session.save()
        request._messages = FallbackStorage(request)
        return SalesReturnView().post(request)

    def test_opening_stock_updates_batch_once_in_physical_units(self):
        data = {
            'opening_stock_date': timezone.localdate().isoformat(),
            'sub_total': 260.80,
            'tax_amount': 13.04,
            'total_amount': 273.84,
            'items': [{
                'product_id': self.product.id,
                'batch_number': self.batch.batch_number,
                'expiry_date': '2028-01',
                'quantity': 5,
                'purchase_price': 52.16,
                'mrp': 65.20,
                'tax_percentage': 5,
                'total': 273.84,
            }],
        }
        request = self.factory.post(
            '/opening/stock/entry/',
            json.dumps(data),
            content_type='application/json',
        )
        request.tenant = self.tenant
        request.user = self.user

        response = OpeningStockEntryView().post(request)

        self.assertEqual(response.status_code, 200)
        self.batch.refresh_from_db()
        self.assertEqual(self.batch.current_quantity, 15)
        self.assertEqual(self.batch.initial_quantity, 35)
        self.assertEqual(OpeningStock.objects.filter(tenant=self.tenant).count(), 1)

    def test_invoice_return_enforces_remaining_quantity_and_converts_strip_stock(self):
        response = self.post_return({
            'action': 'process_return',
            'invoice_id': str(self.invoice.id),
            'return_items[]': [str(self.sale_item.id)],
            'return_quantities[]': ['1'],
            'return_reasons[]': [''],
        })
        self.assertEqual(response.status_code, 302)
        self.batch.refresh_from_db()
        self.assertEqual(self.batch.current_quantity, 20)

        self.post_return({
            'action': 'process_return',
            'invoice_id': str(self.invoice.id),
            'return_items[]': [str(self.sale_item.id)],
            'return_quantities[]': ['2'],
            'return_reasons[]': [''],
        })
        self.assertEqual(SalesReturn.objects.filter(tenant=self.tenant).count(), 1)
        self.batch.refresh_from_db()
        self.assertEqual(self.batch.current_quantity, 20)

    def test_edit_and_delete_reverse_strip_stock_with_conversion_factor(self):
        return_record = SalesReturn.objects.create(
            tenant=self.tenant,
            sale_invoice=self.invoice,
            return_qty=1,
            return_amount=Decimal('200.00'),
        )
        return_item = SalesReturnItem.objects.create(
            tenant=self.tenant,
            sales_return=return_record,
            sale_item=self.sale_item,
            returned_quantity=1,
        )
        StockBatch.objects.filter(id=self.batch.id).update(current_quantity=20)

        self.post_return({
            'action': 'update_return',
            'return_id': str(return_record.id),
            'return_item_ids[]': [str(return_item.id)],
            'return_quantities[]': ['2'],
            'return_reasons[]': [''],
        })
        self.batch.refresh_from_db()
        self.assertEqual(self.batch.current_quantity, 30)

        self.post_return({
            'action': 'delete_return',
            'return_id': str(return_record.id),
        })
        self.batch.refresh_from_db()
        self.assertEqual(self.batch.current_quantity, 10)
        self.assertFalse(SalesReturn.objects.filter(id=return_record.id).exists())

    def test_quick_return_rejects_products_without_matching_sales(self):
        self.sale_item.delete()
        response = self.post_return({
            'action': 'quick_return',
            'product_id[]': [str(self.product.id)],
            'batch_number[]': [self.batch.batch_number],
            'return_qty[]': ['1'],
        })
        self.assertEqual(response.status_code, 302)
        self.assertFalse(SalesReturn.objects.filter(tenant=self.tenant).exists())
        self.batch.refresh_from_db()
        self.assertEqual(self.batch.current_quantity, 10)

    def test_quick_return_success_creates_records_and_restores_stock(self):
        response = self.post_return({
            'action': 'quick_return',
            'product_id[]': [str(self.product.id)],
            'batch_number[]': [self.batch.batch_number],
            'return_qty[]': ['1'],
            'patient_name': 'Walk-in Customer',
        })
        self.assertEqual(response.status_code, 302)
        ret = SalesReturn.objects.filter(tenant=self.tenant).first()
        self.assertIsNotNone(ret)
        self.assertEqual(ret.return_qty, 1)
        self.assertEqual(ret.return_amount, Decimal('200.00'))
        self.batch.refresh_from_db()
        # initial was 10, returned 1 strip (conversion_factor=10) -> current_quantity = 20
        self.assertEqual(self.batch.current_quantity, 20)

    def test_quick_return_with_patient_name_fallback_to_unreturned_sales(self):
        response = self.post_return({
            'action': 'quick_return',
            'product_id[]': [str(self.product.id)],
            'batch_number[]': [self.batch.batch_number],
            'return_qty[]': ['1'],
            'patient_name': 'New Customer Name',
        })
        self.assertEqual(response.status_code, 302)
        ret = SalesReturn.objects.filter(tenant=self.tenant).first()
        self.assertIsNotNone(ret)
        self.assertEqual(ret.customer_name, 'New Customer Name')

    def test_customer_invoices_api_search_by_invoice_number(self):
        request = self.factory.get(f'/api/sales/customer-invoices/?search={self.invoice.invoice_number}')
        request.tenant = self.tenant
        request.user = self.user
        response = CustomerInvoicesAPIView().get(request)
        self.assertEqual(response.status_code, 200)
        data = json.loads(response.content)
        self.assertTrue(data['success'])
        self.assertEqual(len(data['invoices']), 1)
        self.assertEqual(data['invoices'][0]['invoice_number'], self.invoice.invoice_number)
        self.assertEqual(data['invoices'][0]['items_count'], 1)

    def test_invoice_items_api(self):
        request = self.factory.get(f'/api/sales/invoice-items/?invoice_id={self.invoice.id}')
        request.tenant = self.tenant
        request.user = self.user
        response = InvoiceItemsAPIView().get(request)
        self.assertEqual(response.status_code, 200)
        data = json.loads(response.content)
        self.assertTrue(data['success'])
        self.assertEqual(len(data['items']), 1)
        self.assertEqual(data['items'][0]['max_return_quantity'], 2)

    def test_sales_return_detail_api(self):
        return_record = SalesReturn.objects.create(
            tenant=self.tenant,
            sale_invoice=self.invoice,
            return_qty=1,
            return_amount=Decimal('200.00'),
        )
        SalesReturnItem.objects.create(
            tenant=self.tenant,
            sales_return=return_record,
            sale_item=self.sale_item,
            returned_quantity=1,
            return_reason='Test reason',
        )
        request = self.factory.get(f'/api/sales/returns/{return_record.id}/')
        request.tenant = self.tenant
        request.user = self.user
        response = SalesReturnDetailAPIView().get(request, return_id=return_record.id)
        self.assertEqual(response.status_code, 200)
        data = json.loads(response.content)
        self.assertTrue(data['success'])
        self.assertEqual(data['return_data']['return_inv_no'], return_record.return_inv_no)
        self.assertEqual(len(data['return_data']['items']), 1)

    def test_sales_return_delete_view_restores_inventory(self):
        return_record = SalesReturn.objects.create(
            tenant=self.tenant,
            sale_invoice=self.invoice,
            return_qty=1,
            return_amount=Decimal('200.00'),
        )
        SalesReturnItem.objects.create(
            tenant=self.tenant,
            sales_return=return_record,
            sale_item=self.sale_item,
            returned_quantity=1,
        )
        StockBatch.objects.filter(id=self.batch.id).update(current_quantity=20)

        request = self.factory.post(f'/pos/returns/delete/{return_record.id}/')
        request.tenant = self.tenant
        request.user = self.user
        SessionMiddleware(lambda req: None).process_request(request)
        request.session.save()
        request._messages = FallbackStorage(request)

        response = SalesReturnDeleteView().post(request, return_id=return_record.id)
        self.assertEqual(response.status_code, 302)
        self.assertFalse(SalesReturn.objects.filter(id=return_record.id).exists())
        self.batch.refresh_from_db()
        self.assertEqual(self.batch.current_quantity, 10)

    def test_sales_return_list_view_renders_successfully(self):
        SalesReturn.objects.create(
            tenant=self.tenant,
            sale_invoice=self.invoice,
            return_qty=1,
            return_amount=Decimal('200.00'),
        )
        request = self.factory.get('/pos/returns/')
        request.tenant = self.tenant
        request.user = self.user
        response = SalesReturnListView().get(request)
        self.assertEqual(response.status_code, 200)

    def test_product_sales_history_api_limits_to_five_and_has_more(self):
        # Create 6 sale invoices with items for this product
        for i in range(6):
            inv = SaleInvoice.objects.create(
                tenant=self.tenant,
                invoice_number=f'INV-HIST-{i}',
                patient_name=f'Patient {i}',
                user=self.user,
                total_amount=Decimal('200.00'),
            )
            SaleItem.objects.create(
                tenant=self.tenant,
                sale_invoice=inv,
                product=self.product,
                batch_number='BATCH-1',
                quantity=2,
                unit_price=Decimal('100.00'),
                total_amount=Decimal('200.00'),
            )

        # Default limit=5
        request = self.factory.get(f'/api/sales/product-sales-history/?product_id={self.product.id}')
        request.tenant = self.tenant
        request.user = self.user
        response = ProductSalesHistoryAPIView().get(request)
        self.assertEqual(response.status_code, 200)
        data = json.loads(response.content)
        self.assertTrue(data['success'])
        self.assertEqual(data['total_count'], 7)  # 1 initial + 6 new = 7
        self.assertEqual(len(data['sales']), 5)
        self.assertTrue(data['has_more'])
        self.assertEqual(data['remaining_count'], 2)

        request_all = self.factory.get(f'/api/sales/product-sales-history/?product_id={self.product.id}&limit=all')
        request_all.tenant = self.tenant
        request_all.user = self.user
        response_all = ProductSalesHistoryAPIView().get(request_all)
        data_all = json.loads(response_all.content)
        self.assertEqual(len(data_all['sales']), 7)
        self.assertFalse(data_all['has_more'])
        self.assertEqual(data_all['remaining_count'], 0)

    def test_pos_sale_bulk_loads_cart_data_and_saves_items(self):
        tax = ProductTax.objects.create(tenant=self.tenant, tax_rate=5)
        products_and_batches = [(self.product, self.batch)]
        for index in range(4):
            product = Products.objects.create(
                tenant=self.tenant,
                product_name=f'Bulk Sale Product {index}',
                product_hsn_code='3004',
                conversion_factor=10,
                product_tax=tax,
            )
            batch = StockBatch.objects.create(
                tenant=self.tenant,
                product=product,
                batch_number=f'BULK-{index}',
                expiry_date=timezone.localdate() + timedelta(days=365),
                purchase_price=Decimal('100.00'),
                mrp=Decimal('200.00'),
                initial_quantity=100,
                current_quantity=100,
            )
            products_and_batches.append((product, batch))

        self.product.product_tax = tax
        self.product.save(update_fields=['product_tax'])
        self.batch.current_quantity = 100
        self.batch.save(update_fields=['current_quantity'])

        data = {
            'date': timezone.localdate().isoformat(),
            'patient_name': 'Test Patient',
            'patient_address': 'Test Address',
            'doctor_name': '',
            'payment_mode': 'Cash',
            'sub_total': 500,
            'tax_amount': 0,
            'discount_amount': 0,
            'total_amount': 500,
            'items': [
                {
                    'product_id': product.id,
                    'batch_id': batch.id,
                    'quantity': 1,
                    'price': 100,
                }
                for product, batch in products_and_batches
            ],
        }
        request = self.factory.post('/pos/', json.dumps(data), content_type='application/json')
        request.tenant = self.tenant
        request.user = self.user

        with CaptureQueriesContext(connection) as queries:
            response = POSView().post(request)

        result = json.loads(response.content)
        self.assertTrue(result['success'], result.get('error'))
        self.assertEqual(SaleItem.objects.filter(sale_invoice_id=result['invoice_id']).count(), 5)
        for _, batch in products_and_batches:
            batch.refresh_from_db()
            self.assertEqual(batch.current_quantity, 90)

        product_selects = [
            query for query in queries
            if query['sql'].lstrip().upper().startswith('SELECT')
            and f'FROM "{Products._meta.db_table}"' in query['sql']
        ]
        batch_selects = [
            query for query in queries
            if query['sql'].lstrip().upper().startswith('SELECT')
            and f'FROM "{StockBatch._meta.db_table}"' in query['sql']
        ]
        self.assertEqual(len(product_selects), 1, [query['sql'] for query in product_selects])
        self.assertEqual(len(batch_selects), 1, [query['sql'] for query in batch_selects])

        invoice_prefix, separator, sequence = result['invoice_number'].rpartition('-')
        self.assertTrue(separator and sequence.isdigit())
        self.assertEqual(
            result['next_invoice_number'],
            f"{invoice_prefix}-{int(sequence) + 1:0{len(sequence)}d}",
        )

        edit_data = dict(data)
        edit_data.update({
            'invoice_id': result['invoice_id'],
            'sub_total': 200,
            'total_amount': 200,
            'items': [{
                'product_id': products_and_batches[0][0].id,
                'batch_id': products_and_batches[0][1].id,
                'quantity': 2,
                'price': 100,
            }],
        })
        edit_request = self.factory.post('/pos/', json.dumps(edit_data), content_type='application/json')
        edit_request.tenant = self.tenant
        edit_request.user = self.user
        edit_response = POSView().post(edit_request)
        edit_result = json.loads(edit_response.content)

        self.assertTrue(edit_result['success'], edit_result.get('error'))
        self.assertEqual(SaleItem.objects.filter(sale_invoice_id=result['invoice_id']).count(), 1)
        for index, (_, batch) in enumerate(products_and_batches):
            batch.refresh_from_db()
            self.assertEqual(batch.current_quantity, 80 if index == 0 else 100)


class POSPatientSearchTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username='patient-search-tester',
            user_type='tenant_owner',
            password='secret123',
        )
        self.tenant = Tenant.objects.create(
            name='Patient Search Tenant',
            subdomain='patientsearch',
            pharmacy_name='Patient Search Pharmacy',
            address='Test Address',
            owner=self.user,
        )
        self.factory = RequestFactory()
        cache.clear()

    def search(self, query):
        request = self.factory.get('/api/pos/patient-search/', {'q': query})
        request.tenant = self.tenant
        request.user = self.user
        return POSPatientSearchAPI().get(request)

    def get_patient_directory(self):
        request = self.factory.get(
            '/api/pos/patient-search/',
            {'directory': '1'},
        )
        request.tenant = self.tenant
        request.user = self.user
        return POSPatientSearchAPI().get(request)

    def test_suggests_only_saved_invoice_names_with_latest_details(self):
        older_invoice = SaleInvoice.objects.create(
            tenant=self.tenant,
            invoice_number='INV-PATIENT-OLD',
            patient_name='Patient Shah',
            patient_address='Old Address',
            patient_phone='1111111111',
            user=self.user,
        )
        SaleInvoice.objects.filter(id=older_invoice.id).update(
            created_at=timezone.now() - timedelta(days=1),
        )
        SaleInvoice.objects.create(
            tenant=self.tenant,
            invoice_number='INV-PATIENT-NEW',
            patient_name='Patient Shah',
            patient_address='New Address',
            patient_phone='2222222222',
            user=self.user,
        )
        Customer.objects.create(
            tenant=self.tenant,
            name='Patient Customer',
            phone='3333333333',
            address='Customer Address',
        )
        other_tenant = Tenant.objects.create(
            name='Other Patient Tenant',
            subdomain='otherpatient',
            pharmacy_name='Other Pharmacy',
            address='Other Address',
            owner=self.user,
        )
        SaleInvoice.objects.create(
            tenant=other_tenant,
            invoice_number='INV-PATIENT-OTHER',
            patient_name='Patient Hidden',
            user=self.user,
        )

        response = self.search('Pat')

        self.assertEqual(response.status_code, 200)
        patients = json.loads(response.content)['patients']
        patients_by_name = {patient['name']: patient for patient in patients}
        self.assertIn('Patient Shah', patients_by_name)
        self.assertEqual(patients_by_name['Patient Shah']['phone'], '2222222222')
        self.assertEqual(patients_by_name['Patient Shah']['address'], 'New Address')
        self.assertNotIn('Patient Customer', patients_by_name)
        self.assertNotIn('Patient Hidden', patients_by_name)

    def test_requires_two_characters_before_searching(self):
        response = self.search('P')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            json.loads(response.content),
            {'patients': [], 'has_more': False},
        )

    def test_directory_endpoint_returns_only_saved_patient_names(self):
        SaleInvoice.objects.create(
            tenant=self.tenant,
            invoice_number='INV-PATIENT-DIRECTORY',
            patient_name='Directory Patient',
            user=self.user,
        )

        response = self.get_patient_directory()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            json.loads(response.content),
            {'names': ['Directory Patient']},
        )

    def test_reuses_tenant_patient_directory_from_cache(self):
        SaleInvoice.objects.create(
            tenant=self.tenant,
            invoice_number='INV-PATIENT-CACHE',
            patient_name='Patient Cache',
            user=self.user,
        )

        with CaptureQueriesContext(connection) as cache_miss_queries:
            first_response = self.search('Pa')
        with CaptureQueriesContext(connection) as cache_hit_queries:
            second_response = self.search('Patient C')

        self.assertTrue(json.loads(first_response.content)['patients'])
        self.assertEqual(
            json.loads(second_response.content)['patients'][0]['name'],
            'Patient Cache',
        )
        self.assertGreater(len(cache_miss_queries), 0)
        self.assertEqual(len(cache_hit_queries), 0)

    def test_patient_search_reports_truncated_prefix_results(self):
        for index in range(11):
            SaleInvoice.objects.create(
                tenant=self.tenant,
                invoice_number=f'INV-PATIENT-LIMIT-{index}',
                patient_name=f'Patient {index}',
                user=self.user,
            )

        response = self.search('Pa')
        data = json.loads(response.content)

        self.assertEqual(len(data['patients']), 10)
        self.assertTrue(data['has_more'])

    def test_new_sale_patient_is_added_to_cached_directory(self):
        SaleInvoice.objects.create(
            tenant=self.tenant,
            invoice_number='INV-PATIENT-INITIAL',
            patient_name='Patient Initial',
            user=self.user,
        )
        self.search('Pa')

        with self.captureOnCommitCallbacks(execute=True):
            SaleInvoice.objects.create(
                tenant=self.tenant,
                invoice_number='INV-PATIENT-RATNA',
                patient_name='Ratna Patil',
                patient_phone='1234567890',
                patient_address='Test Address',
                user=self.user,
            )

        with CaptureQueriesContext(connection) as cache_hit_queries:
            response = self.search('Rat')

        self.assertEqual(
            json.loads(response.content)['patients'][0]['name'],
            'Ratna Patil',
        )
        self.assertEqual(len(cache_hit_queries), 0)


class AIProductAutoFillTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username='ai-autofill-tester',
            user_type='tenant_owner',
            password='secret123',
        )
        self.tenant = Tenant.objects.create(
            name='AI Auto-Fill Tenant',
            subdomain='aiautofill',
            pharmacy_name='AI Auto-Fill Pharmacy',
            address='Test Address',
            owner=self.user,
        )
        self.factory = RequestFactory()
        self.tax_5 = ProductTax.objects.create(
            tenant=self.tenant,
            tax_name='GST 5%',
            tax_rate=5,
        )

    def test_ai_twelve_percent_is_normalized_for_medicine_hsn_3004(self):
        ai_data = {
            'product_name': 'LYCODoc Plus Capsule',
            'packing': '15 Capsules / Strip',
            'conversion_factor': 15,
            'product_type': 'Capsule',
            'tax_rate': 12,
            'schedule': 'General',
            'content': 'Lycopene + Multivitamins',
            'company': 'Test Pharma',
            'hsn_code': '30049099',
        }
        ai_response = Mock()
        ai_response.status_code = 200
        ai_response.json.return_value = {
            'candidates': [{
                'content': {'parts': [{'text': json.dumps(ai_data)}]},
            }],
        }
        request = self.factory.post(
            '/api/products/ai-autofill/',
            json.dumps({'product_name': ai_data['product_name']}),
            content_type='application/json',
        )
        request.tenant = self.tenant
        request.user = self.user

        with patch(
            'easypharma.utility.purchase_ocr_service.get_gemini_api_keys',
            return_value=['test-api-key'],
        ), patch(
            'easypharma.views.master.requests.post',
            return_value=ai_response,
        ):
            response = AIProductAutoFillAPI().post(request)

        result = json.loads(response.content)
        self.assertTrue(result['success'], result.get('error'))
        self.assertEqual(result['data']['tax_id'], self.tax_5.id)
        self.assertIn('5%', result['data']['tax_name'])
        self.assertFalse(ProductTax.objects.filter(tenant=self.tenant, tax_rate=12).exists())


class ExpiredStockUtilityTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username='expired-stock-tester',
            user_type='tenant_owner',
            password='secret123',
        )
        self.tenant = Tenant.objects.create(
            name='Expired Stock Tenant',
            subdomain='expiredstock',
            pharmacy_name='Expired Stock Pharmacy',
            address='Test Address',
            phone='1234567890',
            city='Test City',
            license_number='LIC-EXPIRED-001',
            owner=self.user,
        )
        self.factory = RequestFactory()
        self.today = timezone.localdate()
        self.current_month_start = self.today.replace(day=1)
        self.product = Products.objects.create(
            tenant=self.tenant,
            product_name='Expired Medicine',
            product_hsn_code='3004',
            conversion_factor=10,
        )

    def create_batch(self, batch_number, expiry_date, quantity, mrp=Decimal('2000.00')):
        return StockBatch.objects.create(
            tenant=self.tenant,
            product=self.product,
            batch_number=batch_number,
            expiry_date=expiry_date,
            purchase_price=Decimal('1000.00'),
            mrp=mrp,
            initial_quantity=quantity,
            current_quantity=quantity,
        )

    def prepare_request(self, request):
        request.user = self.user
        request.tenant = self.tenant
        SessionMiddleware(lambda req: None).process_request(request)
        request.session.save()
        request._messages = FallbackStorage(request)
        return request

    def test_expired_list_uses_end_of_month_rule_and_shows_total_mrp_value(self):
        expired_batch = self.create_batch(
            'EXPIRED-1',
            self.current_month_start - timedelta(days=1),
            20,
        )
        self.create_batch('CURRENT-1', self.current_month_start, 5)

        request = self.prepare_request(self.factory.get('/utility/expired-stock/'))
        response = ExpiredStockView().get(request)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, expired_batch.batch_number)
        self.assertNotContains(response, 'CURRENT-1')
        self.assertContains(response, '4000.00')

    def test_expired_stock_pagination_keeps_total_summary_for_all_pages(self):
        expiry_date = self.current_month_start - timedelta(days=1)
        StockBatch.objects.bulk_create([
            StockBatch(
                tenant=self.tenant,
                product=self.product,
                batch_number=f'PAGE-{index:03d}',
                expiry_date=expiry_date,
                purchase_price=Decimal('1000.00'),
                mrp=Decimal('2000.00'),
                initial_quantity=1,
                current_quantity=1,
            )
            for index in range(51)
        ])

        first_page_request = self.prepare_request(self.factory.get('/utility/expired-stock/'))
        first_page_response = ExpiredStockView().get(first_page_request)
        self.assertContains(first_page_response, 'PAGE-000')
        self.assertNotContains(first_page_response, 'PAGE-050')
        self.assertContains(first_page_response, 'of 51 expired batches')
        self.assertContains(first_page_response, '10200.00')
        self.assertContains(first_page_response, '2')

        second_page_request = self.prepare_request(self.factory.get('/utility/expired-stock/?page=2'))
        second_page_response = ExpiredStockView().get(second_page_request)
        self.assertContains(second_page_response, 'PAGE-050')
        self.assertNotContains(second_page_response, 'PAGE-000')
        self.assertContains(second_page_response, '10200.00')

    def test_remove_one_updates_stock_and_records_discard_history(self):
        batch = self.create_batch(
            'EXPIRED-2',
            self.current_month_start - timedelta(days=1),
            7,
        )
        request = self.prepare_request(self.factory.post('/utility/expired-stock/', {
            'action': 'remove_one',
            'batch_id': str(batch.id),
        }))

        response = ExpiredStockView().post(request)

        self.assertEqual(response.status_code, 302)
        batch.refresh_from_db()
        self.assertEqual(batch.current_quantity, 0)
        self.assertEqual(batch.initial_quantity, 7)
        discard = StockDiscard.objects.get(tenant=self.tenant, batch_number='EXPIRED-2')
        self.assertEqual(discard.quantity, 7)
        self.assertIn('Expired stock', discard.remarks)

    def test_remove_one_rejects_batch_expiring_this_month(self):
        batch = self.create_batch('CURRENT-EXPIRY', self.current_month_start, 5)
        request = self.prepare_request(self.factory.post('/utility/expired-stock/', {
            'action': 'remove_one',
            'batch_id': str(batch.id),
        }))

        response = ExpiredStockView().post(request)

        self.assertEqual(response.status_code, 302)
        batch.refresh_from_db()
        self.assertEqual(batch.current_quantity, 5)
        self.assertFalse(StockDiscard.objects.filter(batch_number='CURRENT-EXPIRY').exists())

    def test_clear_all_only_removes_expired_batches_with_stock(self):
        expired_one = self.create_batch(
            'EXPIRED-3',
            self.current_month_start - timedelta(days=1),
            5,
        )
        expired_two = self.create_batch(
            'EXPIRED-4',
            self.current_month_start - timedelta(days=30),
            3,
        )
        current_batch = self.create_batch('CURRENT-2', self.current_month_start, 10)
        request = self.prepare_request(self.factory.post('/utility/expired-stock/', {
            'action': 'clear_all',
        }))

        response = ExpiredStockView().post(request)

        self.assertEqual(response.status_code, 302)
        expired_one.refresh_from_db()
        expired_two.refresh_from_db()
        current_batch.refresh_from_db()
        self.assertEqual(expired_one.current_quantity, 0)
        self.assertEqual(expired_two.current_quantity, 0)
        self.assertEqual(current_batch.current_quantity, 10)
        self.assertEqual(
            set(StockDiscard.objects.filter(tenant=self.tenant).values_list('batch_number', flat=True)),
            {'EXPIRED-3', 'EXPIRED-4'},
        )

    def test_stock_mismatch_audit_accounts_for_discarded_units(self):
        opening = OpeningStock.objects.create(
            tenant=self.tenant,
            voucher_number='OS-EXPIRED-001',
            opening_stock_date=self.today,
        )
        batch_number = 'EXPIRED-5'
        OpeningStockItem.objects.create(
            tenant=self.tenant,
            opening_stock=opening,
            product=self.product,
            batch_number=batch_number,
            expiry_date=self.current_month_start - timedelta(days=1),
            quantity=10,
            purchase_price=Decimal('100.00'),
            mrp=Decimal('200.00'),
            total_amount=Decimal('1000.00'),
        )
        batch = StockBatch.objects.get(tenant=self.tenant, product=self.product, batch_number=batch_number)
        batch.current_quantity = 4
        batch.save(update_fields=['current_quantity'])
        StockDiscard.objects.create(
            tenant=self.tenant,
            product=self.product,
            batch_number=batch_number,
            quantity=6,
            remarks='Expired stock removed from Utility',
        )

        self.assertEqual(StockMismatchView()._get_mismatches(self.tenant), [])


class RequestLoggingMiddlewareTests(SimpleTestCase):
    def test_request_log_includes_tenant_subdomain(self):
        class Request:
            method = 'GET'
            path = '/sw.js'
            tenant = type('TenantInfo', (), {'subdomain': 'demo_psd'})()
            user = type('UserInfo', (), {'username': 'admin'})()

        def view():
            pass

        with patch('easypharma.middleware.logger') as logger:
            RequestLoggingMiddleware(lambda request: None).process_view(
                Request(),
                view,
                (),
                {},
            )

        logger.debug.assert_called_once_with(
            'Request to view=%s method=%s path=%s user=%s tenant=%s',
            f'{view.__module__}.{view.__name__}',
            'GET',
            '/sw.js',
            'admin',
            'demo_psd',
        )

    def test_write_body_is_not_read_when_debug_logging_is_disabled(self):
        class Request:
            method = 'POST'
            path = '/save/'
            tenant = None
            user = None

            @property
            def body(self):
                raise AssertionError('Request body should not be read when debug logging is disabled')

        with patch('easypharma.middleware.logger') as logger:
            logger.isEnabledFor.return_value = False
            RequestLoggingMiddleware(lambda request: None).process_view(
                Request(),
                lambda: None,
                (),
                {},
            )

        logger.debug.assert_called_once()

    @override_settings(DEBUG=False)
    def test_write_body_is_not_read_in_production(self):
        class Request:
            method = 'POST'
            path = '/save/'
            tenant = None
            user = None

            @property
            def body(self):
                raise AssertionError('Request body should not be read in production')

        with patch('easypharma.middleware.logger') as logger:
            logger.isEnabledFor.return_value = True
            RequestLoggingMiddleware(lambda request: None).process_view(
                Request(),
                lambda: None,
                (),
                {},
            )

        logger.debug.assert_called_once()


class UpdateStockBatchViewTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username='batch-edit-tester',
            user_type='tenant_owner',
            password='secret123',
        )
        self.tenant = Tenant.objects.create(
            name='Batch Edit Tenant',
            subdomain='batchedit',
            pharmacy_name='Batch Edit Pharmacy',
            address='Test Address',
            phone='1234567890',
            city='Test City',
            license_number='LIC-BATCH-001',
            owner=self.user,
        )
        self.product = Products.objects.create(
            tenant=self.tenant,
            product_name='3 WAY CANULA',
            product_hsn_code='9018',
            conversion_factor=1,
        )
        self.batch = StockBatch.objects.create(
            tenant=self.tenant,
            product=self.product,
            batch_number='OLD-BATCH',
            expiry_date=timezone.localdate().replace(year=timezone.localdate().year + 1),
            purchase_price=Decimal('100.00'),
            mrp=Decimal('150.00'),
            initial_quantity=20,
            current_quantity=20,
        )
        self.factory = RequestFactory()

    def test_batch_and_mrp_edits_update_stock_and_bump_report_cache_version(self):
        version_key = _stock_report_cache_version_key(self.tenant.id)
        cache.set(version_key, 'cached-before-edit', timeout=None)
        request = self.factory.post(
            '/api/stock/update-batch/',
            data=json.dumps({
                'batch_id': self.batch.id,
                'batch_number': 'NEW-BATCH',
                'expiry_date': '05/2028',
                'mrp': '550.00',
                'sale_price': '500.00',
                'current_quantity': '20',
            }),
            content_type='application/json',
        )
        request.user = self.user
        request.tenant = self.tenant

        response = UpdateStockBatchView().post(request)

        self.assertEqual(response.status_code, 200, response.content)
        result = json.loads(response.content)
        self.assertTrue(result['success'], result.get('error'))
        self.batch.refresh_from_db()
        self.assertEqual(self.batch.batch_number, 'NEW-BATCH')
        self.assertEqual(self.batch.mrp, Decimal('550.00'))
        self.assertEqual(self.batch.sale_price, Decimal('500.00'))
        self.assertNotEqual(cache.get(version_key), 'cached-before-edit')


class PurchaseInvoiceEditTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username='purchase-edit-tester',
            user_type='tenant_owner',
            password='secret123',
        )
        self.tenant = Tenant.objects.create(
            name='Purchase Edit Tenant',
            subdomain='purchaseedit',
            pharmacy_name='Purchase Edit Pharmacy',
            owner=self.user,
        )
        self.supplier = Supplier.objects.create(
            tenant=self.tenant,
            name='Purchase Edit Supplier',
            phone='1234567890',
        )
        self.product = Products.objects.create(
            tenant=self.tenant,
            product_name='Purchase Edit Medicine',
            conversion_factor=10,
        )
        self.invoice = PurchaseInvoice.objects.create(
            tenant=self.tenant,
            user=self.user,
            supplier=self.supplier,
            invoice_number='PUR-EDIT-001',
            purchase_date=timezone.localdate(),
            payment_mode='Credit',
        )
        PurchaseItem.objects.create(
            tenant=self.tenant,
            purchase_invoice=self.invoice,
            product=self.product,
            batch_number='PUR-EDIT-BATCH',
            expiry_date=timezone.localdate() + timedelta(days=365),
            quantity=14,
            purchase_price=Decimal('10.00'),
            mrp=Decimal('20.00'),
            sale_price=Decimal('18.00'),
            total_amount=Decimal('140.00'),
        )
        self.batch = StockBatch.objects.create(
            tenant=self.tenant,
            product=self.product,
            batch_number='PUR-EDIT-BATCH',
            expiry_date=timezone.localdate() + timedelta(days=365),
            purchase_price=Decimal('10.00'),
            mrp=Decimal('20.00'),
            initial_quantity=140,
            current_quantity=0,
        )

    def post_edit(self, items):
        request = RequestFactory().post(
            f'/purchase/edit/{self.invoice.id}/',
            data=json.dumps({
                'purchase_date': timezone.localdate().isoformat(),
                'invoice_number': self.invoice.invoice_number,
                'sub_total': '0',
                'tax_amount': '0',
                'total_amount': '0',
                'payment_mode': 'Credit',
                'items': items,
            }),
            content_type='application/json',
        )
        request.user = self.user
        request.tenant = self.tenant
        return PurchaseEntryView().post(request, invoice_id=self.invoice.id)

    def assert_edit_succeeded_without_negative_stock(self, response):
        self.assertEqual(response.status_code, 200, response.content)
        self.assertTrue(json.loads(response.content)['success'])
        self.batch.refresh_from_db()
        self.assertGreaterEqual(self.batch.current_quantity, 0)
        self.assertGreaterEqual(self.batch.initial_quantity, 0)

    def test_removing_sold_invoice_item_is_saved_without_negative_stock(self):
        response = self.post_edit([])

        self.assert_edit_succeeded_without_negative_stock(response)
        self.assertEqual(self.batch.current_quantity, 0)
        self.assertEqual(self.batch.initial_quantity, 0)
        self.assertEqual(self.invoice.items.count(), 0)

    def test_reducing_sold_invoice_item_is_saved_without_negative_stock(self):
        response = self.post_edit([{
            'product_id': self.product.id,
            'batch_number': self.batch.batch_number,
            'expiry_date': (timezone.localdate() + timedelta(days=365)).strftime('%Y-%m'),
            'quantity': 1,
            'free_quantity': 0,
            'purchase_price': '10.00',
            'mrp': '20.00',
            'sale_price': '18.00',
            'tax_percentage': 0,
            'discount_percentage': 0,
            'total': '10.00',
        }])

        self.assert_edit_succeeded_without_negative_stock(response)
        self.assertEqual(self.batch.current_quantity, 0)
        self.assertEqual(self.batch.initial_quantity, 10)
        self.assertEqual(self.invoice.items.get().quantity, 1)


class DrugCompanyDeletionTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username='company-delete-tester',
            user_type='tenant_owner',
            password='secret123',
        )
        self.tenant = Tenant.objects.create(
            name='Company Delete Tenant',
            subdomain='companydelete',
            pharmacy_name='Company Delete Pharmacy',
            address='Test Address',
            phone='1234567890',
            city='Test City',
            license_number='LIC-COMPANY-001',
            owner=self.user,
        )
        self.company = DrugCompany.objects.create(
            tenant=self.tenant,
            company_name='Test Medical Company',
        )
        self.product = Products.objects.create(
            tenant=self.tenant,
            product_name='Test Product',
            product_hsn_code='3004',
            compny_name=self.company,
        )
        self.factory = RequestFactory()

    def test_deleting_company_unlinks_but_preserves_products(self):
        request = self.factory.delete(
            '/masters/drug-company/',
            data=json.dumps({'id': self.company.id}),
            content_type='application/json',
        )
        request.user = self.user
        request.tenant = self.tenant

        response = MasterCRUDView().delete(request, 'drug-company')

        self.assertEqual(response.status_code, 200)
        self.assertFalse(DrugCompany.objects.filter(id=self.company.id).exists())
        self.assertTrue(Products.objects.filter(id=self.product.id).exists())
        self.product.refresh_from_db()
        self.assertIsNone(self.product.compny_name_id)

    def test_unreferenced_company_can_be_deleted(self):
        self.product.compny_name = None
        self.product.save(update_fields=['compny_name'])
        request = self.factory.delete(
            '/masters/drug-company/',
            data=json.dumps({'id': self.company.id}),
            content_type='application/json',
        )
        request.user = self.user
        request.tenant = self.tenant

        response = MasterCRUDView().delete(request, 'drug-company')

        self.assertEqual(response.status_code, 200)
        self.assertFalse(DrugCompany.objects.filter(id=self.company.id).exists())

    def test_company_page_renders_searchable_saved_company_list(self):
        second_company = DrugCompany.objects.create(
            tenant=self.tenant,
            company_name='Another Medical Company',
            sht_name='AMC',
        )
        request = self.factory.get('/masters/type/drug-company/')
        request.user = self.user
        request.tenant = self.tenant

        response = MasterCRUDView().get(request, 'drug-company')

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'companyEditModal')
        self.assertContains(response, 'companyPickerSearch')
        self.assertContains(response, self.company.company_name)
        self.assertContains(response, second_company.company_name)
        self.assertContains(response, 'openCompanyEditor')


class SaleInvoiceTenantUniquenessTests(TestCase):
    def setUp(self):
        user_model = get_user_model()
        self.user_one = user_model.objects.create_user(
            username='invoice-tenant-one',
            user_type='tenant_owner',
            password='secret123',
        )
        self.user_two = user_model.objects.create_user(
            username='invoice-tenant-two',
            user_type='tenant_owner',
            password='secret123',
        )
        self.tenant_one = Tenant.objects.create(
            name='Invoice Tenant One',
            subdomain='invoiceone',
            pharmacy_name='Invoice Pharmacy One',
            address='Test Address',
            phone='1234567890',
            city='Test City',
            license_number='LIC-INVOICE-001',
            owner=self.user_one,
        )
        self.tenant_two = Tenant.objects.create(
            name='Invoice Tenant Two',
            subdomain='invoicetwo',
            pharmacy_name='Invoice Pharmacy Two',
            address='Test Address',
            phone='1234567891',
            city='Test City',
            license_number='LIC-INVOICE-002',
            owner=self.user_two,
        )

    def test_same_invoice_number_is_allowed_for_different_tenants_only(self):
        shared_number = 'INV-LEGACY-0001'
        SaleInvoice.objects.create(
            tenant=self.tenant_one,
            user=self.user_one,
            invoice_number=shared_number,
        )
        SaleInvoice.objects.create(
            tenant=self.tenant_two,
            user=self.user_two,
            invoice_number=shared_number,
        )

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                SaleInvoice.objects.create(
                    tenant=self.tenant_one,
                    user=self.user_one,
                    invoice_number=shared_number,
                )


class DashboardPerformanceAndMetricsTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = get_user_model().objects.create_user(
            username='dash-perf-owner',
            user_type='tenant_owner',
            password='secret123',
        )
        self.tenant = Tenant.objects.create(
            name='Dash Perf Tenant',
            subdomain='dashperf',
            pharmacy_name='Dash Perf Pharmacy',
            address='Test Address',
            phone='1234567890',
            city='Test City',
            license_number='LIC-DASH-001',
            owner=self.user,
        )
        self.user.tenant = self.tenant
        self.user.save(update_fields=['tenant'])

        self.product = Products.objects.create(
            tenant=self.tenant,
            product_name='Paracetamol 500',
            product_hsn_code='3004',
            conversion_factor=10,
        )
        self.supplier = Supplier.objects.create(
            tenant=self.tenant,
            name='MedSupply Co',
            phone='9999999999',
        )
        StockBatch.objects.create(
            tenant=self.tenant,
            product=self.product,
            batch_number='BATCH-1',
            expiry_date=timezone.localdate() + timedelta(days=20),
            purchase_price=Decimal('50.00'),
            mrp=Decimal('100.00'),
            sale_price=Decimal('90.00'),
            initial_quantity=20,
            current_quantity=15,
        )
        invoice = SaleInvoice.objects.create(
            tenant=self.tenant,
            user=self.user,
            invoice_number='INV-DASH-1',
            patient_name='Aarav',
            total_amount=Decimal('250.00'),
            paid_amount=Decimal('200.00'),
        )
        SaleItem.objects.create(
            tenant=self.tenant,
            sale_invoice=invoice,
            product=self.product,
            batch_number='BATCH-1',
            quantity=2,
            unit_price=Decimal('125.00'),
            total_amount=Decimal('250.00'),
        )
        self.client.force_login(self.user)

    def test_home_view_and_dashboard_stats_api_return_expected_metrics(self):
        response = self.client.get('/home?period=today')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['period_revenue'], 250.0)
        self.assertEqual(response.context['period_transactions'], 1)
        self.assertEqual(response.context['exp_30_count'], 1)
        self.assertEqual(response.context['customer_due_count'], 1)

        stats_resp = self.client.get('/api/dashboard-stats/?period=today')
        self.assertEqual(stats_resp.status_code, 200)
        payload = stats_resp.json()
        self.assertEqual(payload['period_revenue'], 250.0)
        self.assertEqual(payload['period_transactions'], 1)


class ProductSearchCacheTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = get_user_model().objects.create_user(
            username='search-cache-owner',
            user_type='tenant_owner',
            password='secret123',
        )
        self.tenant = Tenant.objects.create(
            name='Search Cache Tenant',
            subdomain='searchcache',
            pharmacy_name='Search Cache Pharmacy',
            address='Test Address',
            phone='1234567890',
            city='Test City',
            license_number='LIC-SEARCH-001',
            owner=self.user,
        )
        self.user.tenant = self.tenant
        self.user.save(update_fields=['tenant'])

        self.product = Products.objects.create(
            tenant=self.tenant,
            product_name='Amoxicillin 500',
            product_hsn_code='3004',
            conversion_factor=10,
        )
        StockBatch.objects.create(
            tenant=self.tenant,
            product=self.product,
            batch_number='AMX-1',
            expiry_date=timezone.localdate() + timedelta(days=180),
            purchase_price=Decimal('40.00'),
            mrp=Decimal('100.00'),
            sale_price=Decimal('80.00'),
            initial_quantity=50,
            current_quantity=50,
        )
        self.client.force_login(self.user)

    def test_product_search_cache_hit_and_master_search_invalidation(self):
        first = self.client.get('/api/products/search/?limit=50000&tenant_batches=1')
        self.assertEqual(first.status_code, 200)
        self.assertEqual(len(first.json()), 1)

        # Second call hits server cache without hitting Product/StockBatch tables
        with CaptureQueriesContext(connection) as ctx:
            second = self.client.get('/api/products/search/?limit=50000&tenant_batches=1')
        self.assertEqual(second.status_code, 200)
        self.assertEqual(len(second.json()), 1)
        self.assertFalse(any('StockBatch' in q['sql'] or 'Products' in q['sql'] for q in ctx))

        # Master search invalidates when a new product is created
        m1 = self.client.get('/api/products/master-search/?limit=5000')
        self.assertEqual(m1.status_code, 200)
        self.assertEqual(len(m1.json()), 1)

        Products.objects.create(
            tenant=self.tenant,
            product_name='Azithromycin 500',
            product_hsn_code='3004',
            conversion_factor=5,
        )
        m2 = self.client.get('/api/products/master-search/?limit=5000')
        self.assertEqual(m2.status_code, 200)
        self.assertEqual(len(m2.json()), 2)
