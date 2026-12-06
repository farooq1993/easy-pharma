import threading
from django.conf import settings


class TenantRouter:
    _tenant_models = {
        'DrugCompany', 'ProductType', 'ProductSchedule',
        'ProductTax', 'ProductContent', 'Products'
    }
    _shared_models = {'User', 'Tenant', 'SystemSetting', 'Group', 'Permission', 'ContentType', 'Session'}

    def _is_tenant_model(self, model):
        """Check if model is tenant-aware."""
        if model.__name__ in self._tenant_models:
            return True
        from tenants.models import TenantAwareModel
        return issubclass(model, TenantAwareModel)

    def _is_shared_model(self, model):
        """Check if model is shared across all tenants."""
        if model.__name__ in self._shared_models:
            return True
        from tenants.models import SharedModel, TenantAwareModel
        return issubclass(model, SharedModel) and not issubclass(model, TenantAwareModel)

    def db_for_read(self, model, **hints):
        if settings.ON_RAILWAY and self._is_tenant_model(model):
            req = getattr(threading.current_thread(), 'request', None)
            tenant = getattr(req, 'tenant', None) if req is not None else None
            if tenant and tenant.database_name in settings.DATABASES:
                return tenant.database_name
            return 'default'

        if self._is_shared_model(model):
            return 'default'

        return 'default'

    def db_for_write(self, model, **hints):
        return self.db_for_read(model, **hints)

    def allow_relation(self, obj1, obj2, **hints):
        # Allow relations between objects in the same database
        return True

    def allow_migrate(self, db, app_label, model_name=None, **hints):
        # Allow migrations for all models in their respective databases
        return True