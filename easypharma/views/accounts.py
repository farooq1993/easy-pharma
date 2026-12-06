from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth import authenticate, login, logout, update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.views.decorators.http import require_http_methods, require_POST
from django.http import JsonResponse
from easypharma.models import User, UserPermission, ActivityLog
from django.contrib import messages
from easypharma.models.sales import SaleInvoice, Customer, SaleItem, SalesReturn, PrescriptionReminder
from easypharma.models.Items import Products
from django.db.models import Sum, Count, Q, F, DecimalField, ExpressionWrapper, Case, When, Value
from django.db.models.functions import TruncDate
from django.utils import timezone
from datetime import date, datetime, timedelta
from tenants.models import Tenant
from easypharma.permissions import module_required, has_module_permission
import uuid
import json


# ─────────────────────────────────────────────────────────────────────────────
# DASHBOARD / HOME
# ─────────────────────────────────────────────────────────────────────────────

from django.core.cache import cache
from django.db.models.functions import TruncMonth

def get_low_stock_count(tenant):
    from django.db.models import Sum as DbSum
    from easypharma.models.stock import StockBatch
    
    cache_key = f"low_stock_count:{tenant.id}"
    count = cache.get(cache_key)
    if count is None:
        count = (
            StockBatch.objects
            .filter(tenant=tenant)
            .values('product')
            .annotate(total=DbSum('current_quantity'))
            .filter(total__lt=50)
            .count()
        )
        cache.set(cache_key, count, 300) # 5 minutes
    return count



def create_user(request):
    if request.method =='POST':
        username = request.POST.get('username')
        user_type = request.POST.get('user_type')
        password = request.POST.get('password')

        user = User(username=username, user_type=user_type, password=password)
        user.set_password(password)
        user.save()
        messages.success(request, 'User has created successfully!')
        return redirect('/createuser')
    return render(request, 'accounts/createuser.html')

def login_view(request):
    if request.user.is_authenticated:
        if getattr(request.user, 'user_type', '') == 'admin':
            return redirect('org_admin_dashboard')
        return redirect('home')

    if request.method == "POST":
        username = request.POST.get("username")
        password = request.POST.get("password")

        user = authenticate(request, username=username, password=password)

        #Validation check
        if not username:
            messages.error(request, "Username is required.")
            return render(request, "accounts/login.html")

        if not password:
            messages.error(request, "Password is required.")
            return render(request, "accounts/login.html")

        if user is None:
            messages.error(request, "Invalid username or password.")
            return redirect("login")

        if user:
            login(request, user)
            # Login logging is handled by the user_logged_in signal
            if getattr(user, 'user_type', '') == 'admin':
                return redirect('org_admin_dashboard')
            return redirect("home")
        else:
            return render(request, "accounts/login.html")
    return render(request, "accounts/login.html")

def logout_view(request):
    if request.user.is_authenticated:
        logout(request)
        return redirect('login')


# ─────────────────────────────────────────────────────────────────────────────
# ORGANIZATION ADMIN PANEL
# ─────────────────────────────────────────────────────────────────────────────

@login_required(login_url='login')
def org_admin_dashboard(request):
    """Organization Admin Dashboard - View all registered pharmacies"""
    # Only system admins can access this
    if request.user.user_type != 'admin':
        messages.error(request, "Access denied. Only administrators can access this panel.")
        return redirect('home')
    
    tenants = Tenant.objects.all().order_by('-created_at')
    context = {
        'tenants': tenants,
        'total_pharmacies': tenants.count(),
    }
    return render(request, 'accounts/org_admin_dashboard.html', context)


@login_required(login_url='login')
@require_http_methods(["GET", "POST"])
def register_pharmacy(request):
    """Pharmacy Registration View - SaaS Organization can register new pharmacies"""
    # Only system admins can register pharmacies
    if request.user.user_type != 'admin':
        messages.error(request, "Access denied. Only administrators can register pharmacies.")
        return redirect('home')
    
    if request.method == 'POST':
        pharmacy_name = request.POST.get('pharmacy_name')
        subdomain = request.POST.get('subdomain')
        address = request.POST.get('address')
        phone = request.POST.get('phone')
        license_number = request.POST.get('license_number')
        gst_number = request.POST.get('gst_number', '')
        owner_username = request.POST.get('owner_username')
        owner_password = request.POST.get('owner_password')
        owner_email = request.POST.get('owner_email', '')
        
        # Validation
        if not all([pharmacy_name, subdomain, address, phone, license_number, owner_username, owner_password]):
            messages.error(request, "All required fields must be filled.")
            return render(request, 'accounts/register_pharmacy.html')
        
        # Check if subdomain already exists
        if Tenant.objects.filter(subdomain=subdomain).exists():
            messages.error(request, f"Subdomain '{subdomain}' already exists. Please choose a different one.")
            return render(request, 'accounts/register_pharmacy.html')
        
        # Check if username already exists
        if User.objects.filter(username=owner_username).exists():
            messages.error(request, "Username already exists. Please choose a different one.")
            return render(request, 'accounts/register_pharmacy.html')
        
        try:
            # Create owner user
            owner = User.objects.create_user(
                username=owner_username,
                user_type='tenant_owner',
                password=owner_password
            )
            
            # Create tenant
            tenant = Tenant(
                name=pharmacy_name,
                subdomain=subdomain,
                pharmacy_name=pharmacy_name,
                address=address,
                phone=phone,
                license_number=license_number,
                gst_number=gst_number,
                owner=owner
            )
            tenant.save()  # This will auto-generate access_key
            
            # Link tenant to owner
            owner.tenant = tenant
            owner.save()

            ActivityLog.log(
                request, 'CREATE', 'users',
                f'Admin registered new pharmacy "{pharmacy_name}" (subdomain: {subdomain}), owner: {owner_username}',
            )
            
            messages.success(
                request,
                f"Pharmacy '{pharmacy_name}' registered successfully! "
                f"Access Key: {tenant.access_key} | Subdomain: {subdomain}"
            )
            return redirect('org_admin_dashboard')
            
        except Exception as e:
            messages.error(request, f"Error registering pharmacy: {str(e)}")
            return render(request, 'accounts/register_pharmacy.html')
    
    return render(request, 'accounts/register_pharmacy.html')


@login_required(login_url='login')
def pharmacy_detail(request, tenant_id):
    """Pharmacy Detail View - View details of a registered pharmacy"""
    if request.user.user_type != 'admin':
        messages.error(request, "Access denied.")
        return redirect('home')
    
    try:
        tenant = Tenant.objects.get(id=tenant_id)
        users_count = User.objects.filter(tenant=tenant).count()
        sales_count = SaleInvoice.objects.filter(tenant=tenant).count()
        total_sales = SaleInvoice.objects.filter(tenant=tenant).aggregate(Sum('total_amount'))['total_amount__sum'] or 0
        
        context = {
            'tenant': tenant,
            'users_count': users_count,
            'sales_count': sales_count,
            'total_sales': total_sales,
        }
        return render(request, 'accounts/pharmacy_detail.html', context)
    except Tenant.DoesNotExist:
        messages.error(request, "Pharmacy not found.")
        return redirect('org_admin_dashboard')


@login_required(login_url='login')
def regenerate_access_key(request, tenant_id):
    """Regenerate Access Key for a pharmacy"""
    if request.user.user_type != 'admin':
        messages.error(request, "Access denied.")
        return redirect('home')
    
    try:
        tenant = Tenant.objects.get(id=tenant_id)
        old_key = tenant.access_key
        tenant.access_key = str(uuid.uuid4()).upper()[:12]
        tenant.save()
        
        messages.success(
            request,
            f"Access key regenerated successfully! New Key: {tenant.access_key}"
        )
        return redirect('pharmacy_detail', tenant_id=tenant_id)
    except Tenant.DoesNotExist:
        messages.error(request, "Pharmacy not found.")
        return redirect('org_admin_dashboard')


@login_required(login_url='login')
def deactivate_pharmacy(request, tenant_id):
    """Deactivate a pharmacy"""
    if request.user.user_type != 'admin':
        messages.error(request, "Access denied.")
        return redirect('home')
    
    try:
        tenant = Tenant.objects.get(id=tenant_id)
        tenant.is_active = not tenant.is_active
        tenant.save()
        
        status = "deactivated" if not tenant.is_active else "activated"
        messages.success(request, f"Pharmacy {status} successfully!")
        return redirect('pharmacy_detail', tenant_id=tenant_id)
    except Tenant.DoesNotExist:
        messages.error(request, "Pharmacy not found.")
        return redirect('org_admin_dashboard')


# ─────────────────────────────────────────────────────────────────────────────
# USER MANAGEMENT (tenant_owner + admin)
# ─────────────────────────────────────────────────────────────────────────────

def _can_manage_users(user):
    """Return True if the user is allowed to manage other users."""
    if user.user_type in ('admin', 'tenant_owner'):
        return True
    try:
        return user.permission_record.can_manage_users
    except Exception:
        return False


@login_required(login_url='login')
def user_management(request):
    """List all users belonging to the current tenant."""
    if not _can_manage_users(request.user):
        messages.error(request, "Access denied. You cannot manage users.")
        return redirect('home')

    tenant = request.tenant
    if not tenant:
        messages.error(request, "No pharmacy context found.")
        return redirect('home')

    users = User.objects.filter(tenant=tenant).select_related('permission_record').order_by('user_type', 'username')

    context = {
        'users': users,
        'tenant': tenant,
    }
    return render(request, 'accounts/user_management.html', context)


@login_required(login_url='login')
@require_http_methods(["GET", "POST"])
def create_tenant_user(request):
    """Create a new user under the current tenant."""
    if not _can_manage_users(request.user):
        messages.error(request, "Access denied.")
        return redirect('home')

    tenant = request.tenant
    if not tenant:
        messages.error(request, "No pharmacy context found.")
        return redirect('home')

    if request.method == 'POST':
        username = request.POST.get('username', '').strip()
        user_type = request.POST.get('user_type', 'employee')
        password = request.POST.get('password', '')
        confirm_password = request.POST.get('confirm_password', '')

        # ── Validation ────────────────────────────────────────────────────
        if not all([username, user_type, password]):
            messages.error(request, "All fields are required.")
            return render(request, 'accounts/create_tenant_user.html', {'tenant': tenant})

        if password != confirm_password:
            messages.error(request, "Passwords do not match.")
            return render(request, 'accounts/create_tenant_user.html', {'tenant': tenant})

        if len(password) < 6:
            messages.error(request, "Password must be at least 6 characters.")
            return render(request, 'accounts/create_tenant_user.html', {'tenant': tenant})

        if User.objects.filter(username=username).exists():
            messages.error(request, f"Username '{username}' already exists.")
            return render(request, 'accounts/create_tenant_user.html', {'tenant': tenant})

        # tenant_owner can't create admin users
        allowed_types = ['pharmacist', 'employee']
        if request.user.user_type == 'admin':
            allowed_types.append('tenant_owner')
        if user_type not in allowed_types:
            messages.error(request, "Invalid user type selected.")
            return render(request, 'accounts/create_tenant_user.html', {'tenant': tenant})

        try:
            new_user = User.objects.create_user(
                username=username,
                user_type=user_type,
                password=password,
            )
            new_user.tenant = tenant
            new_user.save()  # signal will auto-create UserPermission

            # Apply initial permissions from the form
            if new_user.user_type not in ('admin', 'tenant_owner'):
                perm, _ = UserPermission.objects.get_or_create(
                    user=new_user,
                    defaults={'tenant': tenant}
                )
                perm.can_access_sales        = request.POST.get('can_access_sales') == 'on'
                perm.can_access_purchase     = request.POST.get('can_access_purchase') == 'on'
                perm.can_access_master       = request.POST.get('can_access_master') == 'on'
                perm.can_access_reports      = request.POST.get('can_access_reports') == 'on'
                perm.can_access_gst          = request.POST.get('can_access_gst') == 'on'
                perm.can_access_accounting   = request.POST.get('can_access_accounting') == 'on'
                perm.can_access_utility      = request.POST.get('can_access_utility') == 'on'
                perm.can_access_firm_details = request.POST.get('can_access_firm_details') == 'on'
                perm.can_manage_users        = request.POST.get('can_manage_users') == 'on'
                perm.save()

            ActivityLog.log(
                request, 'CREATE', 'users',
                f'Created new user "{username}" ({user_type}) under tenant "{tenant}".',
            )
            messages.success(request, f"User '{username}' created successfully!")
            return redirect('user_management')

        except Exception as e:
            messages.error(request, f"Error creating user: {str(e)}")

    return render(request, 'accounts/create_tenant_user.html', {'tenant': tenant})


@login_required(login_url='login')
@require_http_methods(["GET", "POST"])
def edit_user_permissions(request, user_id):
    """Edit module-level permissions for a tenant user."""
    if not _can_manage_users(request.user):
        messages.error(request, "Access denied.")
        return redirect('home')

    tenant = request.tenant
    target_user = get_object_or_404(User, id=user_id, tenant=tenant)

    # Prevent editing admin / tenant_owner via this UI
    if target_user.user_type in ('admin', 'tenant_owner'):
        messages.info(request, f"'{target_user.username}' has all permissions by default and cannot be restricted.")
        return redirect('user_management')

    perm, _ = UserPermission.objects.get_or_create(
        user=target_user,
        defaults={'tenant': tenant}
    )

    if request.method == 'POST':
        perm.can_access_sales        = request.POST.get('can_access_sales') == 'on'
        perm.can_access_purchase     = request.POST.get('can_access_purchase') == 'on'
        perm.can_access_master       = request.POST.get('can_access_master') == 'on'
        perm.can_access_reports      = request.POST.get('can_access_reports') == 'on'
        perm.can_access_gst          = request.POST.get('can_access_gst') == 'on'
        perm.can_access_accounting   = request.POST.get('can_access_accounting') == 'on'
        perm.can_access_utility      = request.POST.get('can_access_utility') == 'on'
        perm.can_access_firm_details = request.POST.get('can_access_firm_details') == 'on'
        perm.can_manage_users        = request.POST.get('can_manage_users') == 'on'
        perm.save()

        ActivityLog.log(
            request, 'PERM', 'users',
            f'Updated permissions for user "{target_user.username}" under tenant "{tenant}".',
            extra_data=perm.as_dict(),
        )
        messages.success(request, f"Permissions updated for '{target_user.username}'.")
        return redirect('user_management')

    context = {
        'target_user': target_user,
        'perm': perm,
        'tenant': tenant,
    }
    return render(request, 'accounts/user_permissions.html', context)


@login_required(login_url='login')
@require_POST
def toggle_user_active(request, user_id):
    """Enable or disable a tenant user."""
    if not _can_manage_users(request.user):
        messages.error(request, "Access denied.")
        return redirect('home')

    tenant = request.tenant
    target_user = get_object_or_404(User, id=user_id, tenant=tenant)

    if target_user == request.user:
        messages.error(request, "You cannot deactivate yourself.")
        return redirect('user_management')

    target_user.is_active = not target_user.is_active
    target_user.save(update_fields=['is_active'])

    status_str = "activated" if target_user.is_active else "deactivated"
    ActivityLog.log(
        request, 'UPDATE', 'users',
        f'User "{target_user.username}" was {status_str} by "{request.user.username}".',
    )
    messages.success(request, f"User '{target_user.username}' has been {status_str}.")
    return redirect('user_management')


@login_required(login_url='login')
@require_POST
def delete_tenant_user(request, user_id):
    """Permanently delete a tenant user."""
    if not _can_manage_users(request.user):
        messages.error(request, "Access denied.")
        return redirect('home')

    tenant = request.tenant
    target_user = get_object_or_404(User, id=user_id, tenant=tenant)

    if target_user == request.user:
        messages.error(request, "You cannot delete yourself.")
        return redirect('user_management')

    if target_user.user_type in ('admin', 'tenant_owner'):
        messages.error(request, "Cannot delete admin or tenant owner accounts.")
        return redirect('user_management')

    username = target_user.username
    target_user.delete()
    ActivityLog.log(
        request, 'DELETE', 'users',
        f'User "{username}" was deleted by "{request.user.username}".',
    )
    messages.success(request, f"User '{username}' has been deleted.")
    return redirect('user_management')


@login_required(login_url='login')
@require_http_methods(["GET", "POST"])
def change_user_password(request, user_id):
    """Change password for a tenant user or self."""
    if not _can_manage_users(request.user) and request.user.id != user_id:
        messages.error(request, "Access denied.")
        return redirect('home')

    tenant = request.tenant
    if request.user.user_type == 'admin':
        target_user = get_object_or_404(User, id=user_id)
    else:
        target_user = get_object_or_404(User, id=user_id, tenant=tenant)

    # Security: A tenant_owner or manager cannot change an admin's password or another tenant_owner's password unless it is their own
    if target_user.user_type in ('admin', 'tenant_owner') and target_user.id != request.user.id:
        if request.user.user_type != 'admin':
            messages.error(request, "Access denied. You cannot change this user's password.")
            return redirect('user_management')

    if request.method == 'POST':
        password = request.POST.get('password', '')
        confirm_password = request.POST.get('confirm_password', '')

        if not password or not confirm_password:
            messages.error(request, "Both password fields are required.")
            return render(request, 'accounts/change_password.html', {'target_user': target_user, 'tenant': tenant})

        if password != confirm_password:
            messages.error(request, "Passwords do not match.")
            return render(request, 'accounts/change_password.html', {'target_user': target_user, 'tenant': tenant})

        if len(password) < 6:
            messages.error(request, "Password must be at least 6 characters.")
            return render(request, 'accounts/change_password.html', {'target_user': target_user, 'tenant': tenant})

        try:
            target_user.set_password(password)
            target_user.save()

            if target_user.id == request.user.id:
                update_session_auth_hash(request, target_user)

            ActivityLog.log(
                request, 'UPDATE', 'users',
                f'Changed password for user "{target_user.username}" (ID: {target_user.id}).',
            )
            messages.success(request, f"Password for '{target_user.username}' updated successfully!")
            return redirect('user_management')

        except Exception as e:
            messages.error(request, f"Error updating password: {str(e)}")

    context = {
        'target_user': target_user,
        'tenant': tenant,
    }
    return render(request, 'accounts/change_password.html', context)


# ─────────────────────────────────────────────────────────────────────────────
# ACTIVITY LOGS
# ─────────────────────────────────────────────────────────────────────────────

@login_required(login_url='login')
def activity_logs(request):
    """View activity logs for the current tenant."""
    if not _can_manage_users(request.user):
        messages.error(request, "Access denied. Only admins and tenant owners can view activity logs.")
        return redirect('home')

    tenant = request.tenant
    logs_qs = ActivityLog.objects.filter(tenant=tenant).select_related('user').order_by('-timestamp')

    # Filters
    module_filter = request.GET.get('module', '')
    action_filter = request.GET.get('action', '')
    user_filter   = request.GET.get('user', '')
    days_filter   = request.GET.get('days', '30')

    try:
        days_int = int(days_filter)
    except (ValueError, TypeError):
        days_int = 30

    from django.utils import timezone as tz
    since = tz.now() - timedelta(days=days_int)
    logs_qs = logs_qs.filter(timestamp__gte=since)

    if module_filter:
        logs_qs = logs_qs.filter(module=module_filter)
    if action_filter:
        logs_qs = logs_qs.filter(action_type=action_filter)
    if user_filter:
        logs_qs = logs_qs.filter(user__username__icontains=user_filter)

    # Paginate
    from django.core.paginator import Paginator
    paginator = Paginator(logs_qs, 50)
    page_number = request.GET.get('page', 1)
    page_obj = paginator.get_page(page_number)

    context = {
        'page_obj':      page_obj,
        'module_filter': module_filter,
        'action_filter': action_filter,
        'user_filter':   user_filter,
        'days_filter':   days_int,
        'module_choices': ActivityLog.MODULE_CHOICES,
        'action_choices': ActivityLog.ACTION_TYPES,
        'tenant': tenant,
    }
    return render(request, 'accounts/activity_logs.html', context)



def _date_range_bounds(start_d, end_d):
    """Return timezone-aware [start_dt, end_exclusive_dt) bounds so DB indexes on DateTimeField are used."""
    tz = timezone.get_current_timezone()
    start_dt = timezone.make_aware(datetime.combine(start_d, datetime.min.time()), tz)
    end_dt = timezone.make_aware(datetime.combine(end_d + timedelta(days=1), datetime.min.time()), tz)
    return start_dt, end_dt


@login_required
def home_view(request):
    period = request.GET.get('period', 'today')
    today = date.today()
    if not request.tenant:
        messages.warning(request, "No pharmacy linked to your account. Please assign one in Admin.")
    
    tenant_id = request.tenant.id if request.tenant else 0
    cache_key = f"dashboard_dynamic_context_v11:{tenant_id}:{period}"
    
    context = cache.get(cache_key)
    if context is None:
        # Determine date range based on period
        if period == 'month':
            start_date = today.replace(day=1)
            period_label = 'This Month'
            period_days = (today - start_date).days + 1
        elif period == 'year':
            start_date = today.replace(month=1, day=1)
            period_label = 'This Year'
            period_days = (today - start_date).days + 1
        elif period == '7days':
            start_date = today - timedelta(days=6)
            period_label = 'Last 7 Days'
            period_days = 7
        elif period == '30days':
            start_date = today - timedelta(days=29)
            period_label = 'Last 30 Days'
            period_days = 30
        elif period == 'yesterday':
            start_date = today - timedelta(days=1)
            period_label = 'Yesterday'
            period_days = 1
        elif period == 'today':
            start_date = today
            period_label = 'Today'
            period_days = 1
        elif period == 'all':
            start_date = date(2020, 1, 1)
            period_label = 'All Time'
            period_days = 365
        else:
            period = 'today'
            start_date = today
            period_label = 'Today'
            period_days = 1

        end_date_for_period = start_date if period == 'yesterday' else today
        period_start_dt, period_end_dt = _date_range_bounds(start_date, end_date_for_period)

        # Dynamic Sales Revenue & Invoices for active tenant
        sales_qs = SaleInvoice.objects.filter(tenant=request.tenant) if request.tenant else SaleInvoice.objects.none()
        if period != 'all':
            sales_qs = sales_qs.filter(created_at__gte=period_start_dt, created_at__lt=period_end_dt)

        sales_summary = sales_qs.aggregate(
            revenue=Sum('total_amount'),
            transactions=Count('id'),
        ) if request.tenant else {'revenue': 0, 'transactions': 0}
        period_revenue = float(sales_summary['revenue'] or 0)
        period_transactions = sales_summary['transactions'] or 0
        average_bill_value = round(period_revenue / period_transactions, 2) if period_transactions else 0

        sales_return_qs = SalesReturn.objects.filter(tenant=request.tenant) if request.tenant else SalesReturn.objects.none()
        if period != 'all':
            sales_return_qs = sales_return_qs.filter(return_at__gte=period_start_dt, return_at__lt=period_end_dt)
        sales_return_amount = float(
            (sales_return_qs.aggregate(total=Sum('return_amount'))['total'] if request.tenant else 0) or 0
        )

        # Dynamic Purchases for active tenant
        from easypharma.models.purchase_invoice import PurchaseInvoice
        purch_qs = PurchaseInvoice.objects.filter(tenant=request.tenant) if request.tenant else PurchaseInvoice.objects.none()
        if period == 'yesterday':
            purch_qs = purch_qs.filter(purchase_date=start_date)
        elif period != 'all':
            purch_qs = purch_qs.filter(purchase_date__gte=start_date, purchase_date__lte=today)

        period_purchases = float(
            (purch_qs.aggregate(Sum('total_amount'))['total_amount__sum'] if request.tenant else 0) or 0
        )

        # Dynamic Gross Profit & Margin
        gross_profit = round(period_revenue - period_purchases, 2)
        if period_revenue > 0:
            gross_margin = round((gross_profit / period_revenue) * 100, 1)
        else:
            gross_margin = 0.0

        # Dynamic Customers count for this tenant
        total_customers = Customer.objects.filter(tenant=request.tenant).count() if request.tenant else 0
        if request.tenant:
            customers_with_names = sales_qs.exclude(
                patient_name__isnull=True
            ).exclude(patient_name__exact='').values('patient_name').distinct().count()
            customers_without_names = sales_qs.filter(
                Q(patient_name__isnull=True) | Q(patient_name__exact='')
            ).exclude(customer__isnull=True).values('customer_id').distinct().count()
            customers_served = customers_with_names + customers_without_names
            if period == 'yesterday':
                new_customers_period = Customer.objects.filter(
                    tenant=request.tenant, created_at__gte=period_start_dt, created_at__lt=period_end_dt
                ).count()
            elif period != 'all':
                new_customers_period = Customer.objects.filter(
                    tenant=request.tenant, created_at__gte=period_start_dt, created_at__lt=period_end_dt
                ).count()
            else:
                new_customers_period = total_customers
        else:
            customers_served = 0
            new_customers_period = 0

        # Dynamic Sales Growth vs previous period
        sales_growth_str = "0.0%"
        if period != 'all' and request.tenant:
            prev_start = start_date - timedelta(days=period_days)
            prev_end = start_date - timedelta(days=1)
            prev_start_dt, prev_end_dt = _date_range_bounds(prev_start, prev_end)
            prev_sales = float(SaleInvoice.objects.filter(
                tenant=request.tenant,
                created_at__gte=prev_start_dt,
                created_at__lt=prev_end_dt,
            ).aggregate(Sum('total_amount'))['total_amount__sum'] or 0)
            if prev_sales > 0:
                growth_val = round(((period_revenue - prev_sales) / prev_sales) * 100, 1)
                sales_growth_str = f"+{growth_val}%" if growth_val >= 0 else f"{growth_val}%"
            elif period_revenue > 0:
                sales_growth_str = "+100%"
            else:
                sales_growth_str = "0.0%"
        elif period == 'all':
            sales_growth_str = "All-Time"

        # Dynamic Purchase Growth
        purchase_growth_str = "0.0%"
        if period != 'all' and request.tenant:
            prev_start = start_date - timedelta(days=period_days)
            prev_end = start_date - timedelta(days=1)
            prev_purch = float(PurchaseInvoice.objects.filter(
                tenant=request.tenant,
                purchase_date__gte=prev_start,
                purchase_date__lte=prev_end
            ).aggregate(Sum('total_amount'))['total_amount__sum'] or 0)
            if prev_purch > 0:
                pgrowth_val = round(((period_purchases - prev_purch) / prev_purch) * 100, 1)
                purchase_growth_str = f"+{pgrowth_val}%" if pgrowth_val >= 0 else f"{pgrowth_val}%"
            elif period_purchases > 0:
                purchase_growth_str = "+100%"
            else:
                purchase_growth_str = "0.0%"
        elif period == 'all':
            purchase_growth_str = "All-Time"

        customer_growth_str = f"+{new_customers_period}"

        # Dynamic Stock Status (consolidated into minimal DB queries)
        from easypharma.models.stock import StockBatch
        current_month_start = today.replace(day=1)
        expiry_cutoff = today + timedelta(days=90)
        exp_30_cutoff = today + timedelta(days=30)
        exp_60_cutoff = today + timedelta(days=60)

        stock_value_expression = ExpressionWrapper(
            F('current_quantity') * Case(
                When(mrp__gt=0, then=F('mrp')),
                When(sale_price__gt=0, then=F('sale_price')),
                default=F('purchase_price'),
                output_field=DecimalField(max_digits=10, decimal_places=2),
            ),
            output_field=DecimalField(max_digits=12, decimal_places=2),
        )
        inventory_value_expression = ExpressionWrapper(
            F('current_quantity') * (
                F('purchase_price') / Case(
                    When(product__conversion_factor__gt=0, then=F('product__conversion_factor')),
                    default=Value(1),
                    output_field=DecimalField(max_digits=10, decimal_places=2),
                )
            ),
            output_field=DecimalField(max_digits=12, decimal_places=2),
        )

        if request.tenant:
            active_batches = StockBatch.objects.filter(tenant=request.tenant, current_quantity__gt=0)
            batch_agg = active_batches.aggregate(
                total_active_batches=Count('id'),
                expired_count=Count('id', filter=Q(expiry_date__lt=current_month_start)),
                upcoming_expiry_count=Count('id', filter=Q(expiry_date__gte=current_month_start, expiry_date__lte=expiry_cutoff)),
                exp_30_count=Count('id', filter=Q(expiry_date__gte=current_month_start, expiry_date__lte=exp_30_cutoff)),
                exp_60_count=Count('id', filter=Q(expiry_date__gt=exp_30_cutoff, expiry_date__lte=exp_60_cutoff)),
                exp_90_count=Count('id', filter=Q(expiry_date__gt=exp_60_cutoff, expiry_date__lte=expiry_cutoff)),
                low_stock_count=Count('id', filter=Q(current_quantity__lte=10)),
                products_with_stock=Count('product_id', distinct=True),
                upcoming_stock_value=Sum(
                    stock_value_expression,
                    filter=Q(expiry_date__gte=current_month_start, expiry_date__lte=expiry_cutoff),
                ),
                expired_stock_value=Sum(
                    stock_value_expression,
                    filter=Q(expiry_date__lt=current_month_start),
                ),
                inventory_value=Sum(inventory_value_expression),
            )
            total_active_batches = batch_agg['total_active_batches'] or 0
            expired_count = batch_agg['expired_count'] or 0
            upcoming_expiry_count = batch_agg['upcoming_expiry_count'] or 0
            near_expiry_count = expired_count + upcoming_expiry_count
            exp_30_count = batch_agg['exp_30_count'] or 0
            exp_60_count = batch_agg['exp_60_count'] or 0
            exp_90_count = batch_agg['exp_90_count'] or 0
            low_stock_count = batch_agg['low_stock_count'] or 0
            products_with_stock = batch_agg['products_with_stock'] or 0
            upcoming_stock_value = float(batch_agg['upcoming_stock_value'] or 0)
            expired_stock_value = float(batch_agg['expired_stock_value'] or 0)
            inventory_value = batch_agg['inventory_value'] or 0

            all_products_count = Products.objects.filter(tenant=request.tenant).count()
            out_of_stock_count = max(0, all_products_count - products_with_stock)

            stock_by_product_rows = list(
                StockBatch.objects.filter(tenant=request.tenant)
                .values('product_id')
                .annotate(total_quantity=Sum('current_quantity'))
            )
            inventory_in_stock_count = sum(1 for r in stock_by_product_rows if (r['total_quantity'] or 0) >= 50)
            inventory_low_stock_count = sum(1 for r in stock_by_product_rows if 0 < (r['total_quantity'] or 0) < 50)
            stocked_product_ids = {r['product_id'] for r in stock_by_product_rows if (r['total_quantity'] or 0) > 0}
            inventory_out_of_stock_count = max(0, all_products_count - len(stocked_product_ids))

            near_expiry_qs = active_batches.filter(expiry_date__lte=expiry_cutoff)
            upcoming_batches = list(
                near_expiry_qs.filter(expiry_date__gte=current_month_start)
                .select_related('product')
                .only(
                    'id', 'batch_number', 'expiry_date', 'current_quantity',
                    'mrp', 'sale_price', 'purchase_price', 'product__product_name',
                )
                .order_by('expiry_date')[:80]
            )
            expired_batch_limit = 100 - len(upcoming_batches) if len(upcoming_batches) < 80 else 20
            expired_batches = list(
                near_expiry_qs.filter(expiry_date__lt=current_month_start)
                .select_related('product')
                .only(
                    'id', 'batch_number', 'expiry_date', 'current_quantity',
                    'mrp', 'sale_price', 'purchase_price', 'product__product_name',
                )
                .order_by('-expiry_date')[:expired_batch_limit]
            )
        else:
            total_active_batches = 0
            expired_count = 0
            upcoming_expiry_count = 0
            near_expiry_count = 0
            exp_30_count = 0
            exp_60_count = 0
            exp_90_count = 0
            low_stock_count = 0
            all_products_count = 0
            out_of_stock_count = 0
            inventory_in_stock_count = 0
            inventory_low_stock_count = 0
            inventory_out_of_stock_count = 0
            stocked_product_ids = set()
            upcoming_stock_value = 0.0
            expired_stock_value = 0.0
            inventory_value = 0
            upcoming_batches = []
            expired_batches = []

        in_stock_count = max(0, total_active_batches - low_stock_count)

        total_stock_items = total_active_batches if total_active_batches > 0 else all_products_count
        denom = max(1, total_stock_items)

        in_stock_pct = round((in_stock_count / denom) * 100, 1)
        low_stock_pct = round((low_stock_count / denom) * 100, 1)
        out_of_stock_pct = round((out_of_stock_count / max(1, all_products_count)) * 100, 1) if all_products_count else 0.0
        near_expiry_pct = round((near_expiry_count / denom) * 100, 1)

        # Show upcoming batches before expired ones so old stock cannot fill the whole table.
        near_expiry_qs = upcoming_batches + expired_batches
        near_expiry_batches = []
        for b in near_expiry_qs:
            days = (b.expiry_date - today).days if b.expiry_date else 0
            is_expired = b.is_expired
            cat = 'expired' if is_expired else '61-90'
            val = float(b.current_quantity) * float(b.mrp or b.sale_price or b.purchase_price or 0)
            if not is_expired and days <= 30:
                cat = '<=30'
            elif not is_expired and days <= 60:
                cat = '31-60'

            near_expiry_batches.append({
                'id': b.id,
                'product_name': b.product.product_name if b.product else 'Unknown Product',
                'batch_number': b.batch_number or 'N/A',
                'expiry_date': b.expiry_date.strftime('%d %b %Y') if b.expiry_date else 'N/A',
                'days_left': days,
                'is_expired': is_expired,
                'stock': b.current_quantity,
                'mrp': float(b.mrp or b.sale_price or 0),
                'total_value': round(val, 2),
                'category': cat,
            })
        near_expiry_total_val = upcoming_stock_value + expired_stock_value
        near_expiry_total_val = round(near_expiry_total_val, 2)
        upcoming_stock_value = round(upcoming_stock_value, 2)
        expired_stock_value = round(expired_stock_value, 2)

        # Dynamic Sales & Purchase Trend Chart (6 buckets)
        step = 5
        if period in ['today', 'yesterday', '7days']:
            step = 1
        elif period in ['year', 'all']:
            step = 30

        trend_labels = []
        trend_sales = []
        trend_purchase = []
        trend_start = today - timedelta(days=6 * step - 1)
        thirty_days_ago = today - timedelta(days=29)
        sales_chart_start = min(trend_start, thirty_days_ago)
        sales_chart_start_dt, today_end_dt = _date_range_bounds(sales_chart_start, today)
        daily_sales_data = SaleInvoice.objects.filter(
            tenant=request.tenant,
            created_at__gte=sales_chart_start_dt,
            created_at__lt=today_end_dt,
        ).annotate(
            day=TruncDate('created_at')
        ).values('day').annotate(
            total=Sum('total_amount')
        ) if request.tenant else []
        daily_sales_map = {
            item['day']: float(item['total'] or 0)
            for item in daily_sales_data
            if item['day']
        }
        daily_purchase_data = PurchaseInvoice.objects.filter(
            tenant=request.tenant,
            purchase_date__gte=trend_start,
            purchase_date__lte=today,
        ).values('purchase_date').annotate(
            total=Sum('total_amount')
        ) if request.tenant else []
        daily_purchase_map = {
            item['purchase_date']: float(item['total'] or 0)
            for item in daily_purchase_data
            if item['purchase_date']
        }

        for i in range(5, -1, -1):
            b_end = today - timedelta(days=i * step)
            b_start = b_end - timedelta(days=step - 1)
            trend_labels.append(b_end.strftime('%d %b'))
            trend_sales.append(round(sum(
                daily_sales_map.get(b_start + timedelta(days=offset), 0.0)
                for offset in range(step)
            ), 2))
            trend_purchase.append(round(sum(
                daily_purchase_map.get(b_start + timedelta(days=offset), 0.0)
                for offset in range(step)
            ), 2))

        # Dashboard chart data expected by the restored template.
        first_month_index = today.year * 12 + today.month - 1 - 11
        first_month_year, first_month = divmod(first_month_index, 12)
        first_month_date = date(first_month_year, first_month + 1, 1)
        first_month_dt, _ = _date_range_bounds(first_month_date, today)
        monthly_sales = SaleInvoice.objects.filter(
            tenant=request.tenant,
            created_at__gte=first_month_dt,
            created_at__lt=today_end_dt,
        ).annotate(
            month=TruncMonth('created_at')
        ).values('month').annotate(
            total=Sum('total_amount')
        ) if request.tenant else []
        monthly_sales_map = {
            (item['month'].year, item['month'].month): float(item['total'] or 0)
            for item in monthly_sales
            if item['month']
        }
        revenue_trend = []
        labels_revenue = []
        for offset in range(11, -1, -1):
            month_index = today.year * 12 + today.month - 1 - offset
            year, month_index = divmod(month_index, 12)
            month = month_index + 1
            revenue_trend.append(monthly_sales_map.get((year, month), 0.0))
            labels_revenue.append(date(year, month, 1).strftime('%b'))

        payment_methods = sales_qs.values('payment_mode').annotate(
            total=Sum('total_amount')
        ).order_by('payment_mode')
        payment_colors_by_method = {
            'Cash': '#1cc88a',
            'Card': '#4e73df',
            'UPI': '#36b9cc',
            'Credit': '#f6c23e',
        }
        payment_labels = [item['payment_mode'] for item in payment_methods]
        payment_data = [float(item['total'] or 0) for item in payment_methods]
        payment_colors = [
            payment_colors_by_method.get(method, '#858796')
            for method in payment_labels
        ]

        sales_last_30_days = []
        labels_last_30_days = []
        for offset in range(29, -1, -1):
            day = today - timedelta(days=offset)
            sales_last_30_days.append(daily_sales_map.get(day, 0.0))
            labels_last_30_days.append(day.strftime('%d %b'))
        daily_sales = sales_last_30_days[-7:]
        daily_labels = [(today - timedelta(days=offset)).strftime('%a') for offset in range(6, -1, -1)]

        # Dynamic Top Selling Products
        top_selling_qs = SaleItem.objects.filter(tenant=request.tenant) if request.tenant else SaleItem.objects.none()
        if period != 'all':
            top_selling_qs = top_selling_qs.filter(
                sale_invoice__created_at__gte=period_start_dt,
                sale_invoice__created_at__lt=period_end_dt,
            )
        
        top_products_data = list(top_selling_qs.values('product__product_name').annotate(
            total_qty=Sum('quantity'),
            total_revenue=Sum('total_amount')
        ).order_by('-total_qty')[:5])

        # If no sales in current period, get top selling overall for tenant
        if not top_products_data and request.tenant:
            top_products_data = list(SaleItem.objects.filter(tenant=request.tenant).values('product__product_name').annotate(
                total_qty=Sum('quantity'),
                total_revenue=Sum('total_amount')
            ).order_by('-total_qty')[:5])

        top_products = []
        for tp in top_products_data:
            top_products.append({
                'product_name': tp['product__product_name'] or 'Medicine',
                'total_qty': tp['total_qty'] or 0,
                'total_revenue': float(tp['total_revenue'] or 0)
            })
        top_product_names = [product['product_name'][:15] for product in top_products]
        top_product_qty = [product['total_qty'] for product in top_products]

        if request.tenant:
            customer_due_qs = SaleInvoice.objects.filter(
                tenant=request.tenant,
                total_amount__gt=F('paid_amount'),
            )
            customer_due_named_count = customer_due_qs.exclude(
                patient_name__isnull=True
            ).exclude(patient_name__exact='').values('patient_name').distinct().count()
            customer_due_unnamed_count = customer_due_qs.filter(
                Q(patient_name__isnull=True) | Q(patient_name__exact='')
            ).exclude(customer__isnull=True).values('customer_id').distinct().count()
            customer_due_count = customer_due_named_count + customer_due_unnamed_count
            customer_due_total = customer_due_qs.aggregate(
                total=Sum(ExpressionWrapper(
                    F('total_amount') - F('paid_amount'),
                    output_field=DecimalField(max_digits=12, decimal_places=2),
                ))
            )['total'] or 0

            purchase_pending_agg = PurchaseInvoice.objects.filter(
                tenant=request.tenant,
                payment_mode='Credit',
                total_amount__gt=F('paid_amount'),
            ).aggregate(
                cnt=Count('id'),
                total=Sum(ExpressionWrapper(
                    F('total_amount') - F('paid_amount'),
                    output_field=DecimalField(max_digits=12, decimal_places=2),
                )),
            )
            purchase_pending_count = purchase_pending_agg['cnt'] or 0
            supplier_due_total = purchase_pending_agg['total'] or 0

            refill_due_count = PrescriptionReminder.objects.filter(
                tenant=request.tenant,
                status='pending',
                reminder_date__gte=today,
                reminder_date__lte=today + timedelta(days=30),
            ).count()

            s90_start_dt, _ = _date_range_bounds(today - timedelta(days=90), today)
            s60_start_dt, _ = _date_range_bounds(today - timedelta(days=60), today)
            s30_start_dt, _ = _date_range_bounds(today - timedelta(days=30), today)

            slow_sale_items = SaleItem.objects.filter(
                tenant=request.tenant,
                sale_invoice__created_at__gte=s90_start_dt,
                sale_invoice__created_at__lt=today_end_dt,
            )
            slow_agg = slow_sale_items.aggregate(
                days_30_60=Count(
                    'product_id',
                    distinct=True,
                    filter=Q(
                        sale_invoice__created_at__gte=s60_start_dt,
                        sale_invoice__created_at__lt=s30_start_dt,
                    ),
                ),
                days_60_90=Count(
                    'product_id',
                    distinct=True,
                    filter=Q(
                        sale_invoice__created_at__gte=s90_start_dt,
                        sale_invoice__created_at__lt=s60_start_dt,
                    ),
                ),
            )
            recent_sales_product_ids = set(
                slow_sale_items.values_list('product_id', flat=True).distinct()
            )
            slow_moving_counts = {
                'days_30_60': slow_agg['days_30_60'] or 0,
                'days_60_90': slow_agg['days_60_90'] or 0,
                'over_90': len(stocked_product_ids - recent_sales_product_ids),
            }

            # Dynamic AI Purchase Suggestions based on REAL low-stock batches (1 query instead of N+1)
            low_stock_qs = list(
                StockBatch.objects.filter(
                    tenant=request.tenant,
                    current_quantity__gt=0,
                    current_quantity__lte=25
                ).select_related('product').only(
                    'id', 'product_id', 'current_quantity', 'product__product_name'
                ).order_by('current_quantity')[:4]
            )
        else:
            customer_due_count = 0
            customer_due_total = 0
            purchase_pending_count = 0
            supplier_due_total = 0
            refill_due_count = 0
            slow_moving_counts = {'days_30_60': 0, 'days_60_90': 0, 'over_90': 0}
            low_stock_qs = []

        from easypharma.models.purchase_invoice import PurchaseItem

        icons = ['bi-capsule', 'bi-capsule-pill', 'bi-prescription2', 'bi-droplet-half']
        bg_classes = ['ai-box-blue', 'ai-box-orange', 'ai-box-purple', 'ai-box-blue']

        low_stock_product_ids = [b.product_id for b in low_stock_qs]
        supplier_items_by_product = {}
        if request.tenant and low_stock_product_ids:
            all_supplier_items = (
                PurchaseItem.objects.filter(
                    tenant=request.tenant,
                    product_id__in=low_stock_product_ids,
                    purchase_invoice__tenant=request.tenant,
                    purchase_invoice__supplier__isnull=False,
                    purchase_invoice__supplier__tenant=request.tenant,
                )
                .values(
                    'product_id',
                    'purchase_invoice__supplier_id',
                    'purchase_invoice__supplier__name',
                    'sale_price',
                    'purchase_price',
                )
                .order_by('-purchase_invoice__created_at', '-id')
            )
            for row in all_supplier_items:
                supplier_items_by_product.setdefault(row['product_id'], []).append(row)

        ai_purchase_suggestions = []
        for idx, b in enumerate(low_stock_qs):
            suggested_buy = max(50, 100 - b.current_quantity)
            seen_supplier_ids = set()
            best_supplier_name = None
            best_unit_profit = None
            for purchase_item in supplier_items_by_product.get(b.product_id, ()):
                supplier_id = purchase_item['purchase_invoice__supplier_id']
                if supplier_id in seen_supplier_ids:
                    continue
                seen_supplier_ids.add(supplier_id)

                unit_profit = purchase_item['sale_price'] - purchase_item['purchase_price']
                if best_unit_profit is None or unit_profit > best_unit_profit:
                    best_supplier_name = purchase_item['purchase_invoice__supplier__name']
                    best_unit_profit = unit_profit

            ai_purchase_suggestions.append({
                'name': b.product.product_name if b.product else 'Medicine',
                'stock': b.current_quantity,
                'buy_qty': suggested_buy,
                'supplier_name': best_supplier_name or 'Not available',
                'unit_profit': float(best_unit_profit) if best_unit_profit is not None else None,
                'bg_class': bg_classes[idx % len(bg_classes)],
                'icon': icons[idx % len(icons)],
            })

        # Dynamic Compliance status (1 query instead of 3)
        if request.tenant:
            schedule_names = [
                (name or '').lower()
                for name in Products.objects.filter(
                    tenant=request.tenant,
                    product_schedule__isnull=False,
                ).values_list('product_schedule__schedule_name', flat=True).distinct()
            ]
            has_h1 = any('h1' in s for s in schedule_names)
            has_h = any('h' in s and 'h1' not in s for s in schedule_names)
            has_narcotic = any('narcotic' in s for s in schedule_names)
        else:
            has_h1 = False
            has_h = False
            has_narcotic = False

        # Dynamic Business Health Score
        score = 50
        if period_revenue > 0:
            score += 20
        if in_stock_pct >= 70:
            score += 15
        elif in_stock_pct >= 40:
            score += 10
        if near_expiry_count <= 20:
            score += 10
        if total_active_batches > 0:
            score += 5
        business_score = min(98, max(45, score))

        # Dynamic Tenant details - 100% dynamic, NO static hardcoding!
        pharmacy_name = ""
        if request.tenant:
            pharmacy_name = request.tenant.pharmacy_name or request.tenant.name or ""
        if not pharmacy_name:
            pharmacy_name = "Easy Pharma"

        pharmacy_city = getattr(request.tenant, 'city', '') or ""
        pharmacy_state = getattr(request.tenant, 'state', '') or ""
        pharmacy_address = getattr(request.tenant, 'address', '') or ""

        user_full_name = request.user.username.title() if hasattr(request.user, 'username') and request.user.username else "User"
        user_initials = request.user.username[:2].upper() if hasattr(request.user, 'username') and len(request.user.username) >= 2 else "U"
        user_role = request.user.get_user_type_display() if hasattr(request.user, 'get_user_type_display') else getattr(request.user, 'user_type', 'Admin').title()

        context = {
            'period': period,
            'period_label': period_label,
            'period_revenue': period_revenue,
            'period_purchases': period_purchases,
            'gross_profit': gross_profit,
            'gross_margin': gross_margin,
            'total_customers': total_customers,
            'customers_served': customers_served,
            'average_bill_value': average_bill_value,
            'period_transactions': period_transactions,
            'sales_return_amount': sales_return_amount,
            'sales_growth_str': sales_growth_str,
            'purchase_growth_str': purchase_growth_str,
            'customer_growth_str': customer_growth_str,
            'today': today,

            # Stock breakdown
            'total_stock_items': total_stock_items,
            'in_stock_count': in_stock_count,
            'in_stock_pct': in_stock_pct,
            'low_stock_count': low_stock_count,
            'low_stock_pct': low_stock_pct,
            'out_of_stock_count': out_of_stock_count,
            'out_of_stock_pct': out_of_stock_pct,
            'inventory_total_products': all_products_count,
            'inventory_in_stock_count': inventory_in_stock_count,
            'inventory_low_stock_count': inventory_low_stock_count,
            'inventory_out_of_stock_count': inventory_out_of_stock_count,
            'near_expiry_count': near_expiry_count,
            'near_expiry_pct': near_expiry_pct,
            'upcoming_expiry_count': upcoming_expiry_count,

            # Charts JSON
            'trend_labels_json': json.dumps(trend_labels),
            'trend_sales_json': json.dumps(trend_sales),
            'trend_purchase_json': json.dumps(trend_purchase),
            'revenue_trend': json.dumps(revenue_trend),
            'labels_revenue': json.dumps(labels_revenue),
            'daily_sales': json.dumps(daily_sales),
            'daily_labels': json.dumps(daily_labels),
            'sales_last_30_days': json.dumps(sales_last_30_days),
            'labels_last_30_days': json.dumps(labels_last_30_days),
            'payment_labels': json.dumps(payment_labels),
            'payment_data': json.dumps(payment_data),
            'payment_colors': json.dumps(payment_colors),
            'top_product_names': json.dumps(top_product_names),
            'top_product_qty': json.dumps(top_product_qty),
            'inventory_value': inventory_value,
            'customer_due_count': customer_due_count,
            'customer_due_total': customer_due_total,
            'purchase_pending_count': purchase_pending_count,
            'supplier_due_total': supplier_due_total,
            'refill_due_count': refill_due_count,
            'slow_moving_counts': slow_moving_counts,

            # Near Expiry Table
            'near_expiry_batches': near_expiry_batches,
            'near_expiry_total_val': near_expiry_total_val,
            'upcoming_stock_value': upcoming_stock_value,
            'expired_stock_value': expired_stock_value,
            'exp_30_count': exp_30_count,
            'exp_60_count': exp_60_count,
            'exp_90_count': exp_90_count,
            'expired_count': expired_count,

            # Bottom sections
            'top_products': top_products,
            'ai_purchase_suggestions': ai_purchase_suggestions,

            # Compliance
            'has_h1': has_h1,
            'has_h': has_h,
            'has_narcotic': has_narcotic,

            # Business Score
            'business_score': business_score,

            # User & Tenant
            'pharmacy_name': pharmacy_name,
            'pharmacy_city': pharmacy_city,
            'pharmacy_state': pharmacy_state,
            'pharmacy_address': pharmacy_address,
            'user_full_name': user_full_name,
            'user_initials': user_initials,
            'user_role': user_role,
        }
        cache.set(cache_key, context, 300)
        
    return render(request, "home.html", context)


@login_required
def dashboard_stats_api(request):
    """Lightweight JSON endpoint – called by the dashboard for live stats."""
    period = request.GET.get('period', 'today')
    today = date.today()
    tenant = request.tenant
    if not tenant:
        return JsonResponse({'error': 'No tenant'}, status=403)

    if period == 'month':
        start_date = today.replace(day=1)
    elif period == 'year':
        start_date = today.replace(month=1, day=1)
    else:
        start_date = today

    from django.db.models import Sum as DbSum

    start_dt, end_dt = _date_range_bounds(start_date, today)
    sales_stats = SaleInvoice.objects.filter(
        tenant=tenant,
        created_at__gte=start_dt,
        created_at__lt=end_dt,
    ).aggregate(
        period_revenue=DbSum('total_amount'),
        period_transactions=Count('id'),
    )
    period_revenue = sales_stats['period_revenue'] or 0
    period_transactions = sales_stats['period_transactions'] or 0

    total_customers = Customer.objects.filter(tenant=tenant).count()

    # Cached low stock count
    low_stock_count = get_low_stock_count(tenant)

    return JsonResponse({
        'period_revenue':      float(period_revenue),
        'period_transactions': period_transactions,
        'total_customers':    total_customers,
        'low_stock_count':    low_stock_count,
    })

def create_user(request):
    if request.method =='POST':
        username = request.POST.get('username')
        user_type = request.POST.get('user_type')
        password = request.POST.get('password')

        user = User(username=username, user_type=user_type, password=password)
        user.set_password(password)
        user.save()
        messages.success(request, 'User has created successfully!')
        return redirect('/createuser')
    return render(request, 'accounts/createuser.html')

def login_view(request):
    if request.method == "POST":
        username = request.POST.get("username")
        password = request.POST.get("password")

        user = authenticate(request, username=username, password=password)

        #Validation check
        if not username:
            messages.error(request, "Username is required.")
            return render(request, "accounts/login.html")

        if not password:
            messages.error(request, "Password is required.")
            return render(request, "accounts/login.html")

        if user is None:
            messages.error(request, "Invalid username or password.")
            return redirect("login")

        if user:
            login(request, user)
            if getattr(user, 'user_type', '') == 'admin':
                return redirect('org_admin_dashboard')
            return redirect("home")
        else:
            return render(request, "accounts/login.html")
    return render(request, "accounts/login.html")

def logout_view(request):
    if request.user.is_authenticated:
        logout(request)
        return redirect('login')


# ========== ORGANIZATION ADMIN PANEL ==========

@login_required(login_url='login')
def org_admin_dashboard(request):
    """Organization Admin Dashboard - View all registered pharmacies"""
    # Only system admins can access this
    if request.user.user_type != 'admin':
        messages.error(request, "Access denied. Only administrators can access this panel.")
        return redirect('home')
    
    tenants = Tenant.objects.all().order_by('-created_at')
    context = {
        'tenants': tenants,
        'total_pharmacies': tenants.count(),
    }
    return render(request, 'accounts/org_admin_dashboard.html', context)


@login_required(login_url='login')
@require_http_methods(["GET", "POST"])
def register_pharmacy(request):
    """Pharmacy Registration View - SaaS Organization can register new pharmacies"""
    # Only system admins can register pharmacies
    if request.user.user_type != 'admin':
        messages.error(request, "Access denied. Only administrators can register pharmacies.")
        return redirect('home')
    
    if request.method == 'POST':
        pharmacy_name = request.POST.get('pharmacy_name')
        subdomain = request.POST.get('subdomain')
        address = request.POST.get('address')
        phone = request.POST.get('phone')
        license_number = request.POST.get('license_number')
        gst_number = request.POST.get('gst_number', '')
        owner_username = request.POST.get('owner_username')
        owner_password = request.POST.get('owner_password')
        owner_email = request.POST.get('owner_email', '')
        
        # Validation
        if not all([pharmacy_name, subdomain, address, phone, license_number, owner_username, owner_password]):
            messages.error(request, "All required fields must be filled.")
            return render(request, 'accounts/register_pharmacy.html')
        
        # Check if subdomain already exists
        if Tenant.objects.filter(subdomain=subdomain).exists():
            messages.error(request, f"Subdomain '{subdomain}' already exists. Please choose a different one.")
            return render(request, 'accounts/register_pharmacy.html')
        
        # Check if username already exists
        if User.objects.filter(username=owner_username).exists():
            messages.error(request, "Username already exists. Please choose a different one.")
            return render(request, 'accounts/register_pharmacy.html')
        
        try:
            # Create owner user
            owner = User.objects.create_user(
                username=owner_username,
                user_type='tenant_owner',
                password=owner_password
            )
            
            # Create tenant
            tenant = Tenant(
                name=pharmacy_name,
                subdomain=subdomain,
                pharmacy_name=pharmacy_name,
                address=address,
                phone=phone,
                license_number=license_number,
                gst_number=gst_number,
                owner=owner
            )
            tenant.save()  # This will auto-generate access_key
            
            # Link tenant to owner
            owner.tenant = tenant
            owner.save()
            
            messages.success(
                request,
                f"Pharmacy '{pharmacy_name}' registered successfully! "
                f"Access Key: {tenant.access_key} | Subdomain: {subdomain}"
            )
            return redirect('org_admin_dashboard')
            
        except Exception as e:
            messages.error(request, f"Error registering pharmacy: {str(e)}")
            return render(request, 'accounts/register_pharmacy.html')
    
    return render(request, 'accounts/register_pharmacy.html')


@login_required(login_url='login')
def pharmacy_detail(request, tenant_id):
    """Pharmacy Detail View - View details of a registered pharmacy"""
    if request.user.user_type != 'admin':
        messages.error(request, "Access denied.")
        return redirect('home')
    
    try:
        tenant = Tenant.objects.get(id=tenant_id)
        users_count = User.objects.filter(tenant=tenant).count()
        sales_count = SaleInvoice.objects.filter(tenant=tenant).count()
        total_sales = SaleInvoice.objects.filter(tenant=tenant).aggregate(Sum('total_amount'))['total_amount__sum'] or 0
        
        context = {
            'tenant': tenant,
            'users_count': users_count,
            'sales_count': sales_count,
            'total_sales': total_sales,
        }
        return render(request, 'accounts/pharmacy_detail.html', context)
    except Tenant.DoesNotExist:
        messages.error(request, "Pharmacy not found.")
        return redirect('org_admin_dashboard')


@login_required(login_url='login')
def regenerate_access_key(request, tenant_id):
    """Regenerate Access Key for a pharmacy"""
    if request.user.user_type != 'admin':
        messages.error(request, "Access denied.")
        return redirect('home')
    
    try:
        tenant = Tenant.objects.get(id=tenant_id)
        old_key = tenant.access_key
        tenant.access_key = str(uuid.uuid4()).upper()[:12]
        tenant.save()
        
        messages.success(
            request,
            f"Access key regenerated successfully! New Key: {tenant.access_key}"
        )
        return redirect('pharmacy_detail', tenant_id=tenant_id)
    except Tenant.DoesNotExist:
        messages.error(request, "Pharmacy not found.")
        return redirect('org_admin_dashboard')


@login_required(login_url='login')
def deactivate_pharmacy(request, tenant_id):
    """Deactivate a pharmacy"""
    if request.user.user_type != 'admin':
        messages.error(request, "Access denied.")
        return redirect('home')
    
    try:
        tenant = Tenant.objects.get(id=tenant_id)
        tenant.is_active = not tenant.is_active
        tenant.save()
        
        status = "deactivated" if not tenant.is_active else "activated"
        messages.success(request, f"Pharmacy {status} successfully!")
        return redirect('pharmacy_detail', tenant_id=tenant_id)
    except Tenant.DoesNotExist:
        messages.error(request, "Pharmacy not found.")
        return redirect('org_admin_dashboard')

