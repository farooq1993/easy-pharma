from django.core.cache import cache


DASHBOARD_PERIODS = ('today', 'yesterday', '7days', '30days', 'month', 'year', 'all')


def invalidate_dashboard_context(tenant_id):
    if tenant_id is None:
        return

    cache.delete_many([
        f'dashboard_dynamic_context_v11:{tenant_id}:{period}'
        for period in DASHBOARD_PERIODS
    ])
    cache.delete(f'low_stock_count:{tenant_id}')
