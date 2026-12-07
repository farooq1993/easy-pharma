from django.contrib import admin
from .models import User
from easypharma.models.Items import *
from easypharma.models.doctor import DoctorModel

from easypharma.models.purchase_invoice import (PurchaseInvoice, Supplier,
                                                PurchaseItem,OpeningStock,OpeningStockItem)
from easypharma.models.sales import SaleInvoice,PrescriptionReminder

from easypharma.models.financial_year import FinancialYear

# Register your models here.

class UserAdmin(admin.ModelAdmin):
    list_display = ('username', 'user_type', 'tenant','is_active','created_at')
    list_filter = ('user_type',)
    search_fields = ('username', 'tenant')

admin.site.register(User, UserAdmin)

admin.site.register(FinancialYear)
admin.site.register(DrugCompany)
admin.site.register(ProductType)
admin.site.register(ProductSchedule)
admin.site.register(ProductTax)
admin.site.register(ProductContent)
admin.site.register(Products)
admin.site.register(PurchaseInvoice)
admin.site.register(SaleInvoice)
admin.site.register(Supplier)
admin.site.register(PrescriptionReminder)
admin.site.register(PurchaseItem)
admin.site.register(OpeningStock)
admin.site.register(OpeningStockItem)
admin.site.register(DoctorModel)

from easypharma.models.purchase_scan_log import PurchaseScanLog
admin.site.register(PurchaseScanLog)

