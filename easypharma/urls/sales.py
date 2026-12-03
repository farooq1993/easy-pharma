from django.urls import path
from easypharma.views.sales import(POSView, ProductSearchAPI, 
                        SaleListView, PrintInvoiceView, PrintInvoiceDirectView, 
                        SalesReturnView, SalesReturnListView, SalesReturnDeleteView, SalesReturnDetailAPIView,
                        ProductSalesHistoryAPIView,
                        SubstituteSearchAPI,PatientWiseSales,PatientWiseSalesAPI,PrescriptionReminderView,
                        get_customer_invoices,PrescriptionReminderDeleteView, PrescriptionScanAPI,
                        CustomerInvoicesAPIView, InvoiceItemsAPIView, POSPatientSearchAPI)

urlpatterns = [
    path('pos/', POSView.as_view(), name='pos'),
    path('pos/edit/<int:invoice_id>/', POSView.as_view(), name='pos_edit'),
    path('pos/list/', SaleListView.as_view(), name='pos_list'),
    path('pos/delete/<int:invoice_id>/', SaleListView.as_view(), name='pos_delete'),
    path('pos/print/<int:invoice_id>/', PrintInvoiceView.as_view(), name='pos_print'),
    path('pos/print-direct/<int:invoice_id>/', PrintInvoiceDirectView.as_view(), name='pos_print_direct'),
    path('pos/returns/', SalesReturnListView.as_view(), name='pos_returns'),
    path('pos/returns/create/', SalesReturnView.as_view(), name='pos_returns_create'),
    path('pos/returns/edit/<int:return_id>/', SalesReturnView.as_view(), name='pos_returns_edit'),
    path('pos/returns/delete/<int:return_id>/', SalesReturnDeleteView.as_view(), name='pos_returns_delete'),
    path('api/sales/returns/<int:return_id>/', SalesReturnDetailAPIView.as_view(), name='sales_return_detail_api'),
    path('api/sales/product-sales-history/', ProductSalesHistoryAPIView.as_view(), name='product_sales_history_api'),
    path('api/sales/customer-invoices/', CustomerInvoicesAPIView.as_view(), name='customer_invoices_api'),
    path('api/sales/invoice-items/', InvoiceItemsAPIView.as_view(), name='invoice_items_api'),
    path('api/pos/scan-prescription/', PrescriptionScanAPI.as_view(), name='scan_prescription_api'),
    path('api/pos/patient-search/', POSPatientSearchAPI.as_view(), name='pos_patient_search_api'),
    path('api/products/search/', ProductSearchAPI.as_view(), name='product_search_api'),
    path('api/products/substitute/', SubstituteSearchAPI.as_view(), name='substitute_search_api'),
    path('sales/patient-wise/', PatientWiseSales.as_view(), name='patient_wise_sales'),
    path('api/sales/patient-wise/', PatientWiseSalesAPI.as_view(), name='patient_wise_sales_api'),
    path('sales/prescription-reminders/', PrescriptionReminderView.as_view(), name='prescription_reminders'),
    path('sales/prescription-reminders/delete/<int:reminder_id>/',PrescriptionReminderDeleteView.as_view(),name='delete_prescription_reminder'),
    path('sales/get-customer-invoices/',get_customer_invoices,name='get_customer_invoices')
]
