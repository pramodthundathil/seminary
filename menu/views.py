from django.shortcuts import render, redirect, get_object_or_404, HttpResponse
from django.urls import reverse
from django.contrib.auth.decorators import login_required
from django.views.decorators.http import require_POST
from django.db import transaction
from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.views.decorators.http import require_POST
from django.utils import timezone
from django.utils.html import escape
from django.core.files.storage import default_storage
from django.conf import settings
from PIL import Image
import os
import json
from pathlib import Path
from django.core.paginator import Paginator
from django.db.models import Q, Count, Sum, F
from io import BytesIO
from django.core.files.uploadedfile import InMemoryUploadedFile
import sys
from django.views.decorators.http import require_http_methods
from django.core.paginator import Paginator, EmptyPage, PageNotAnInteger
from django.contrib import messages
from django.core.mail import send_mail
from django.conf import settings
from django.db import transaction
from seminary.utils import export_to_excel

from home.models import News, MediaLibrary
from home.models import *
from .forms import *
from home.decorators import role_redirection
from home.emails import (
    notify_admin_student_approved,
    notify_admin_payment,
    send_payment_receipt_email,
    notify_admin_student_registration,
    send_student_approval_email,
)
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation

from django.views.decorators.csrf import csrf_exempt

import logging
logger = logging.getLogger(__name__)

import pytz

def localize_datetime(naive_dt, tz_str):
    if not tz_str:
        return timezone.make_aware(naive_dt)
    
    tz_str = tz_str.strip()
    if tz_str.startswith("UTC"):
        # Format: UTC+HH:MM or UTC-HH:MM or UTC
        offset_str = tz_str[3:] # e.g. "+05:30", "-06:00", or ""
        if not offset_str:
            return pytz.UTC.localize(naive_dt)
        try:
            sign = 1 if offset_str[0] == '+' else -1
            parts = offset_str[1:].split(':')
            hours = int(parts[0])
            minutes = int(parts[1]) if len(parts) > 1 else 0
            td = timedelta(hours=hours, minutes=minutes)
            tz = pytz.FixedOffset(sign * int(td.total_seconds() / 60))
            return tz.localize(naive_dt)
        except Exception as e:
            logger.error(f"Error parsing UTC offset {tz_str}: {e}")
            return timezone.make_aware(naive_dt)
    else:
        # It's an IANA timezone like 'Asia/Kolkata'
        try:
            tz = pytz.timezone(tz_str)
            return tz.localize(naive_dt)
        except Exception as e:
            logger.error(f"Error finding timezone {tz_str}: {e}")
            if tz_str == 'Asia/Kolkata':
                try:
                    tz = pytz.timezone('Asia/Calcutta')
                    return tz.localize(naive_dt)
                except Exception:
                    pass
            return timezone.make_aware(naive_dt)

def convert_to_timezone(dt, tz_str):
    if not dt:
        return None
    if not tz_str:
        return dt
    
    # If the datetime is naive, make it aware in UTC first
    if timezone.is_naive(dt):
        dt = timezone.make_aware(dt, pytz.UTC)
        
    tz_str = tz_str.strip()
    if tz_str.startswith("UTC"):
        # Format: UTC+HH:MM or UTC-HH:MM or UTC
        offset_str = tz_str[3:] # e.g. "+05:30", "-06:00", or ""
        if not offset_str:
            return dt.astimezone(pytz.UTC)
        try:
            sign = 1 if offset_str[0] == '+' else -1
            parts = offset_str[1:].split(':')
            hours = int(parts[0])
            minutes = int(parts[1]) if len(parts) > 1 else 0
            td = timedelta(hours=hours, minutes=minutes)
            tz = pytz.FixedOffset(sign * int(td.total_seconds() / 60))
            return dt.astimezone(tz)
        except Exception as e:
            logger.error(f"Error parsing UTC offset {tz_str} for astimezone: {e}")
            return dt
    else:
        # It's an IANA timezone like 'Asia/Kolkata'
        try:
            tz = pytz.timezone(tz_str)
            return dt.astimezone(tz)
        except Exception as e:
            logger.error(f"Error finding timezone {tz_str} for astimezone: {e}")
            if tz_str == 'Asia/Kolkata':
                try:
                    tz = pytz.timezone('Asia/Calcutta')
                    return dt.astimezone(tz)
                except Exception:
                    pass
            return dt

@role_redirection
@login_required
def admin_help(request):
    try:
        AdminPages.objects.get_or_create(
            slug='admin/help',
            defaults={
                'title': 'Help & Documentation',
                'icon': 'fas fa-question-circle',
                'menu_order': 99,
                'permission': '',
                'created_by': request.user if hasattr(request.user, 'id') else None,
                'updated_by': request.user if hasattr(request.user, 'id') else None
            }
        )
    except Exception:
        pass
    return render(request, 'admin/help.html', {
        'page_title': 'Admin Help & Documentation'
    })

def _quick_access_buttons(user):
    """Dashboard quick-access buttons with "new since last visit" counts (never break the dashboard)."""
    try:
        from home.admin_notifications import quick_access
        return quick_access(user)
    except Exception:
        import logging
        logging.getLogger(__name__).exception("Quick access counts failed")
        return []


def _fee_plan_dashboard_context(user):
    """Installment plans shortcut on the dashboard: Super Admins only, like the plans page itself."""
    role_user = user.user_roles.select_related("role").first() if hasattr(user, "user_roles") else None
    if not (user.is_superuser or (role_user and role_user.role and role_user.role.name == "Admin")):
        return {"can_manage_fee_plans": False}
    from home.models import StudentFeeAccount
    return {
        "can_manage_fee_plans": True,
        "active_fee_plans_count": StudentFeeAccount.objects.filter(status=StudentFeeAccount.STATUS_ACTIVE).count(),
    }


@role_redirection
@login_required
def admin_index(request):
    # Get total students
    total_students = Students.objects.filter(active=1).count()
    
    # Get dynamic admin pages for navigation - organized by parent
    admin_pages = AdminPages.objects.filter(parent__isnull=True).order_by('menu_order')
    
    # Get child pages for each parent
    for page in admin_pages:
        page.children = AdminPages.objects.filter(parent=page).order_by('menu_order')
    
    # Get new students (last 30 days)
    thirty_days_ago = datetime.now() - timedelta(days=30)
    new_students = Students.objects.filter(
        created_at__gte=thirty_days_ago,
        active=1
    ).order_by('-created_at')[:10]
    
    # Gender statistics
    male_count = Students.objects.filter(gender='Male', active=1).count()
    female_count = Students.objects.filter(gender='Female', active=1).count()
    
    if total_students > 0:
        male_percentage = round((male_count / total_students) * 100)
        female_percentage = round((female_count / total_students) * 100)
        # Calculate SVG circle offsets (314 is circumference for r=50)
        male_offset = 314 - (314 * male_percentage / 100)
        female_offset = 314 - (314 * female_percentage / 100)
    else:
        male_percentage = female_percentage = 0
        male_offset = female_offset = 314
    
    # Get courses with student count using course_applied field
    courses_list = []
    for course in Courses.objects.filter(status=1, deleted_at__isnull=True)[:6]:
        # Count students who applied for this course
        student_count = Students.objects.filter(
            course_applied=course.id,
            active=1
        ).count()
        
        # Add student_count as an attribute to the course object
        course.student_count = student_count
        courses_list.append(course)
    
    # Get recent references
    references = ReferenceForm.objects.filter(deleted_at__isnull=True).order_by('-created_at')[:10]
    
    # Calculate assignments in progress
    total_assignments = Assignments.objects.filter(deleted_at__isnull=True).count()
    completed_assignments = StudentsAssignment.objects.filter(
        submitted_on__isnull=False,
        deleted_at__isnull=True
    ).count()
    
    if total_assignments > 0:
        tasks_in_progress = round(((total_assignments - completed_assignments) / total_assignments) * 100)
    else:
        tasks_in_progress = 0
    
    # Calculate total exams completed
    total_exams_completed = StudentsExams.objects.filter(
        is_exam_ended=1,
        deleted_at__isnull=True
    ).count()
    
    # Attendance calculation (example - customize based on your logic)
    total_classes = 100  # Example
    attended_classes = 80  # Example
    attendance_percentage = round((attended_classes / total_classes) * 100) if total_classes > 0 else 0
    
    # ---------------- DASHBOARD NEW METRICS ----------------
    # Registration fee paid in full, or on an installment plan whose 20% first payment is confirmed
    from home.installments import registration_paid_q, with_registration_paid
    applicants = Students.objects.filter(status=False, active=False)
    new_students_count = applicants.filter(registration_paid_q()).count()
    unpaid_students_count = applicants.exclude(registration_paid_q()).count()
    pending_subjects_count = StudentsSubjects.objects.filter(is_approved=False, deleted_at__isnull=True).count()
    pending_books_count = StudentsBooks.objects.filter(is_approved=False, deleted_at__isnull=True).count()
    # -------------------------------------------------------
    
    context = {
        'total_students': total_students,
        'new_students': new_students,
        'male_count': male_count,
        'female_count': female_count,
        'male_percentage': male_percentage,
        'female_percentage': female_percentage,
        'male_offset': male_offset,
        'female_offset': female_offset,
        'courses': courses_list,
        'references': references,
        'attendance_percentage': attendance_percentage,
        'tasks_in_progress': tasks_in_progress,
        'total_exams_completed': total_exams_completed,
        'students_start': 1,
        'students_end': min(10, len(new_students)),
        'admin_pages': admin_pages,  # Dynamic navigation pages
        'new_students_count': new_students_count,
        'unpaid_students_count': unpaid_students_count,
        **_fee_plan_dashboard_context(request.user),
        'quick_access': _quick_access_buttons(request.user),
        'pending_subjects_count': pending_subjects_count,
        'pending_books_count': pending_books_count,
        # Notifications Data
        'new_students_list': with_registration_paid(Students.objects.filter(status=False)).order_by('-created_at')[:5],
        'pending_subjects': StudentsSubjects.objects.filter(is_approved=False, deleted_at__isnull=True).select_related('student', 'subject').order_by('-created_at')[:5],
        'pending_books': StudentsBooks.objects.filter(is_approved=False, deleted_at__isnull=True).select_related('student', 'book').order_by('-created_at')[:5],
        'pending_exams': StudentsExams.objects.filter(is_approved=False, deleted_at__isnull=True).select_related('student', 'exam').order_by('-created_at')[:5],
        
        # New Dashboard Tables Data
        'pending_applications': with_registration_paid(Students.objects.filter(status=False, active=False)).order_by('-created_at')[:5],
        'contact_requests': Contacts.objects.filter(deleted_at__isnull=True).order_by('-created_at')[:5],
        'submitted_assignments': StudentsAssignment.objects.filter(submitted_on__isnull=False, deleted_at__isnull=True).select_related('student', 'assignment').order_by('-submitted_on')[:5],
        'support_requests': Support.objects.filter(deleted_at__isnull=True).select_related('student').order_by('-updated_at')[:5],
        'recent_payments': Payments.objects.filter(deleted_at__isnull=True).select_related('student').order_by('-updated_at', '-id')[:8],
    }
    
    return render(request, "admin/index.html", context)

def datatable_ordering(request, fields):
    """
    order_by() arguments for a DataTables request: newest record first unless the
    user sorted a column. `fields` maps a column's `data` name to its model field,
    so it stays correct when columns (checkbox, S.No) are added or moved.
    """
    index = request.GET.get('order[0][column]')
    field = fields.get(request.GET.get(f'columns[{index}][data]'))
    if not field:
        return ['-id']
    prefix = '-' if request.GET.get('order[0][dir]') == 'desc' else ''
    return [f'{prefix}{field}', '-id']


@login_required
def menu_list(request):
    """Display all menus"""
    context = {
        'page_title': 'Menu Management'
    }
    return render(request, 'admin/menus/menu_list.html', context)

@login_required
def menu_datatable(request):
    """DataTables server-side processing for menus"""
    draw = int(request.GET.get('draw', 1))
    start = int(request.GET.get('start', 0))
    length = int(request.GET.get('length', 10))
    search_value = request.GET.get('search[value]', '')
    
    # Newest first unless the user sorted a column
    ordering = datatable_ordering(request, {
        'name': 'name',
        'position': 'menu_position',
        'status': 'status',
        'created_at': 'created_at',
    })
    
    # Query
    menus_query = Menus.objects.filter(deleted_at__isnull=True)
    
    # Search
    if search_value:
        menus_query = menus_query.filter(
            Q(name__icontains=search_value) |
            Q(code__icontains=search_value) |
            Q(menu_position__icontains=search_value)
        )
    
    # Total records
    total_records = Menus.objects.filter(deleted_at__isnull=True).count()
    filtered_records = menus_query.count()
    
    # Order and paginate
    menus_query = menus_query.order_by(*ordering)[start:start + length]
    
    # Check manage-menu permission
    has_manage_menu = False
    try:
        role_user = request.user.user_roles.first()
        role = role_user.role if role_user else None
        role_name = role.name if role else None
        if role_name == "Admin":
            has_manage_menu = True
        elif role:
            from home.models import RoleHasPermissions
            has_manage_menu = RoleHasPermissions.objects.filter(role=role, permission__name='manage-menu').exists()
    except Exception:
        pass

    # Prepare data
    data = []
    for menu in menus_query:
        status_badge = f'<span class="badge-enabled">Enabled</span>' if menu.status == 1 else f'<span class="badge-disabled">Disabled</span>'
        
        items_count = MenuItems.objects.filter(menus=menu, deleted_at__isnull=True).count()
        
        actions = ""
        if has_manage_menu:
            actions = f'''
                <div class="btn-group" role="group">
            
            <div class="btn-group" role="group">
                <button id="btnGroupDrop{menu.id}" type="button" class="btn btn-secondary btn-sm dropdown-toggle" data-bs-toggle="dropdown" aria-haspopup="true" aria-expanded="false">
                    Actions
                </button>
                <div class="dropdown-menu" aria-labelledby="btnGroupDrop{menu.id}">
                    <a href="/menu/menus/engineer/{menu.id}/" class="dropdown-item" title="Edit">
                        <i class="fas fa-edit mr-2 text-primary"></i> Edit
                    </a>
                    <button class="dropdown-item" style="width:100%; text-align:left; background:none; border:none;" onclick="deleteMenu({menu.id}, '{menu.name}')" title="Delete">
                        <i class="fas fa-trash mr-2 text-danger"></i> <span class="text-danger">Delete</span>
                    </button>
                </div>
            </div>
        </div>
            '''
        else:
            actions = '<span class="text-muted" style="font-size:13px;">No actions</span>'
        
        data.append({
            'id': menu.id,
            'name': f'<div class="menu-name">{menu.name}</div><div class="menu-code">{menu.code}</div>',
            'position': f'<span class="badge-position">{menu.menu_position}</span>',
            'items': items_count,
            'status': status_badge,
            'created_at': menu.created_at.strftime('%b %d, %Y') if menu.created_at else '',
            'actions': actions
        })
    
    return JsonResponse({
        'draw': draw,
        'recordsTotal': total_records,
        'recordsFiltered': filtered_records,
        'data': data
    })

@login_required
def menu_engineer(request, menu_id=None):
    """Menu engineering page with Nestable2"""
    if menu_id:
        menu = get_object_or_404(Menus, id=menu_id, deleted_at__isnull=True)
    else:
        # Create a new menu if not exists, or redirect to list? 
        # User flow suggests creating menu first.
        # But for new implementation, let's assume menu exists or handle create separately.
        return redirect('menu_list')
    
    # Get items in hierarchical structure (recursive logic handled in template or helper)
    # We can fetch all items and build tree in Python or let template handle simple recursion
    items = MenuItems.objects.filter(menus_id=menu.id, deleted_at__isnull=True).order_by('menu_order')
    
    # Build Tree
    def build_tree(items, parent_id=None):
        tree = []
        for item in items:
            # Handle None vs 0 vs NULL for parent_id_id comparison
            # In DB parent_id is ForeignKey.
            item_parent_id = item.parent_id_id # access ID content directly
            
            # Treat None and 0 same? No. Treat None as root.
            if item_parent_id == parent_id:
                children = build_tree(items, item.id)
                item.children = children
                tree.append(item)
        return tree

    menu_tree = build_tree(items, None)
    
    form = MenuForm(instance=menu)
    item_form = MenuItemsForm()
    
    context = {
        'menu': menu,
        'menu_tree': menu_tree,
        'form': form,
        'item_form': item_form,
        'page_title': f'Edit Menu: {menu.name}'
    }
    return render(request, 'admin/menus/menu_engineer.html', context)

@login_required
@require_POST
def menu_item_create(request):
    menu_id = request.POST.get('menu_id')
    
    # We need to manually handle 'pages' and 'courses' field if empty string is sent
    post_data = request.POST.copy()
    if post_data.get('pages') == '':
        post_data['pages'] = None
    if post_data.get('courses') == '':
        post_data['courses'] = None
        
    form = MenuItemsForm(post_data)
    
    if form.is_valid():
        item = form.save(commit=False)
        item.menus_id = menu_id
        
        # Determine URL
        menu_type = item.menu_type
        if menu_type == 'page' and item.pages:
            item.url = f"/{item.pages.code.strip('/')}"
        elif menu_type == 'course':
            course_obj = form.cleaned_data.get('courses')
            if course_obj:
                item.url = f"/courses/{course_obj.course_code}"
        elif menu_type == 'custom':
            if item.url and not (item.url.startswith('http://') or item.url.startswith('https://')):
                 item.url = 'http://' + item.url
        elif menu_type == 'internal':
             if item.url and not item.url.startswith('/'):
                 item.url = '/' + item.url
        elif menu_type == 'no_link':
            item.url = '#'
        
        # Set Order to last
        last_item = MenuItems.objects.filter(menus_id=menu_id).order_by('-menu_order').first()
        item.menu_order = (last_item.menu_order + 1) if last_item else 0
        
        item.created_by = request.user
        item.updated_by = request.user
        item.save()
        messages.success(request, 'Menu item added!')
    else:
        messages.error(request, 'Error adding item: ' + str(form.errors))
        
    return redirect('menu_engineer', menu_id=menu_id) # Using new named URL for engineer? Check urls.py

@login_required
@require_POST
def menu_item_update(request, pk):
    item = get_object_or_404(MenuItems, pk=pk)
    
    post_data = request.POST.copy()
    if post_data.get('pages') == '':
        post_data['pages'] = None
    if post_data.get('courses') == '':
        post_data['courses'] = None
        
    form = MenuItemsForm(post_data, instance=item)
    
    if form.is_valid():
        updated_item = form.save(commit=False)
        menu_type = updated_item.menu_type
        
        if menu_type == 'page' and updated_item.pages:
            updated_item.url = f"/{updated_item.pages.code.strip('/')}"
        elif menu_type == 'course':
             course_obj = form.cleaned_data.get('courses')
             if course_obj:
                 updated_item.url = f"/courses/{course_obj.course_code}"
        elif menu_type == 'custom':
            if updated_item.url and not (updated_item.url.startswith('http://') or updated_item.url.startswith('https://')):
                 updated_item.url = 'http://' + updated_item.url
        elif menu_type == 'internal':
             if updated_item.url and not updated_item.url.startswith('/'):
                 updated_item.url = '/' + updated_item.url
        elif menu_type == 'no_link':
            updated_item.url = '#'
            
        updated_item.updated_by = request.user
        updated_item.save()
        messages.success(request, 'Item updated!')
    else:
        messages.error(request, 'Error updating item: ' + str(form.errors))
        
    return redirect('menu_engineer', menu_id=item.menus_id)

@login_required
def menu_item_delete(request, pk):
    item = get_object_or_404(MenuItems, pk=pk)
    menu_id = item.menus_id
    item.delete() # Hard delete or soft? User code implied delete()
    messages.success(request, 'Item removed!')
    return redirect('menu_engineer', menu_id=menu_id)

@csrf_exempt
@login_required
def update_menu_order(request):
    if request.method == 'POST':
        try:
            data = json.loads(request.body)
            menu_data = data.get('menu_data')
            
            def update_items(items, parent_id=None):
                for index, item_data in enumerate(items):
                    item_id = item_data.get('id')
                    if not item_id: continue 
                    
                    # Update order and parent
                    MenuItems.objects.filter(id=item_id).update(
                        menu_order=index,
                        parent_id=parent_id
                    )
                    
                    if 'children' in item_data:
                        update_items(item_data['children'], parent_id=item_id)
            
            with transaction.atomic():
                update_items(menu_data)
                
            return JsonResponse({'status': 'success'})
        except Exception as e:
            return JsonResponse({'status': 'error', 'message': str(e)}, status=400)
    return JsonResponse({'status': 'invalid request'}, status=400)

@login_required
def refresh_menu_urls(request, pk):
    menu = get_object_or_404(Menus, pk=pk)
    items = MenuItems.objects.filter(menus=menu)
    count = 0
    
    for item in items:
        changed = False
        new_url = item.url
        
        if item.menu_type == 'page' and item.pages:
            new_url = f"/{item.pages.code.strip('/')}"
        elif item.menu_type == 'course' and item.url.startswith('courses/'):
             # Try refreshing course link if pattern matches? 
             pass
        elif item.menu_type == 'custom' and item.url:
             if not (item.url.startswith('http://') or item.url.startswith('https://')):
                 new_url = 'http://' + item.url
        elif item.menu_type == 'internal' and item.url:
             if not item.url.startswith('/'):
                 new_url = '/' + item.url
        
        if new_url != item.url:
            item.url = new_url
            item.save()
            count += 1
            
    messages.success(request, f'Refreshed URLs for {count} items!')
    return redirect('menu_engineer', menu_id=pk)

@login_required
@require_POST
def save_menu(request):
    """Update general menu details"""
    menu_id = request.POST.get('menu_id')
    menu = get_object_or_404(Menus, id=menu_id)
    
    form = MenuForm(request.POST, instance=menu)
    if form.is_valid():
        form.save()
        messages.success(request, 'Menu details updated successfully')
    else:
        messages.error(request, 'Error updating menu: ' + str(form.errors))
        
    return redirect('menu_engineer', menu_id=menu.id)

# pages 

@login_required
def pages_list(request):
    """Display all pages"""
    pages = Pages.objects.filter(deleted_at__isnull=True).order_by('-id')
    context = {
        'pages': pages,
        'page_title': 'Pages Management'
    }
    return render(request, 'admin/pages/pages_list.html', context)

@login_required
def page_create(request):
    """Create new page"""
    if request.method == 'POST':
        form = PageForm(request.POST)
        if form.is_valid():
            page = form.save(commit=False)
            page.created_by = request.user
            page.updated_by = request.user
            page.save()
            messages.success(request, 'Page created successfully!')
            return redirect('pages_list')
        else:
            messages.error(request, 'Please correct the errors below.')
    else:
        form = PageForm()
    
    context = {
        'form': form,
        'page_title': 'Create Page',
        'action': 'Create'
    }
    return render(request, 'admin/pages/page_form.html', context)

@login_required
def page_edit(request, pk):
    """Edit existing page"""
    page = get_object_or_404(Pages, pk=pk, deleted_at__isnull=True)
    
    if request.method == 'POST':
        form = PageForm(request.POST, instance=page)
        if form.is_valid():
            page = form.save(commit=False)
            page.updated_by = request.user
            page.save()
            messages.success(request, 'Page updated successfully!')
            return redirect('pages_list')
        else:
            messages.error(request, 'Please correct the errors below.')
    else:
        form = PageForm(instance=page)
    
    context = {
        'form': form,
        'page': page,
        'page_title': 'Edit Page',
        'action': 'Update'
    }
    return render(request, 'admin/pages/page_form.html', context)

@login_required
def page_view(request, pk):
    """View page details"""
    page = get_object_or_404(Pages, pk=pk, deleted_at__isnull=True)
    context = {
        'page': page,
        'page_title': 'View Page'
    }
    return render(request, 'admin/pages/page_view.html', context)

@login_required
def page_delete(request, pk):
    """Soft delete page"""
    page = get_object_or_404(Pages, pk=pk, deleted_at__isnull=True)
    page.deleted_at = timezone.now()
    page.save()
    messages.success(request, 'Page deleted successfully!')
    return redirect('pages_list')

@login_required
@require_POST
def save_menu(request):
    """Save or update menu"""
    try:
        menu_id = request.POST.get('menu_id')
        name = request.POST.get('name')
        code = request.POST.get('code')
        menu_position = request.POST.get('menu_position')
        status = int(request.POST.get('status', 1))
        
        if menu_id:
            menu = get_object_or_404(Menus, id=menu_id)
            menu.name = name
            menu.code = code
            menu.menu_position = menu_position
            menu.status = status
            menu.updated_by = request.user
        else:
            menu = Menus(
                name=name,
                code=code,
                menu_position=menu_position,
                status=status,
                created_by=request.user,
                updated_by=request.user,
                created_at=timezone.now()
            )
        
        menu.save()
        
        # The menu editor posts a normal form, so send it back to the page
        if request.headers.get('X-Requested-With') != 'XMLHttpRequest':
            messages.success(request, 'Menu saved successfully!')
            return redirect('menu_engineer', menu_id=menu.id)
        
        return JsonResponse({
            'success': True,
            'message': 'Menu saved successfully',
            'menu_id': menu.id
        })
    except Exception as e:
        return JsonResponse({
            'success': False,
            'message': str(e)
        }, status=400)

@login_required
@require_POST
def save_menu_items(request):
    """Save menu items with order"""
    try:
        menu_id = request.POST.get('menu_id')
        items_data = json.loads(request.POST.get('items', '[]'))
        
        menu = get_object_or_404(Menus, id=menu_id)
        
        with transaction.atomic():
            # Delete existing items
            MenuItems.objects.filter(menus_id=menu.id).update(deleted_at=timezone.now())
            
            # Map temp_id (from client) to new DB instance
            id_map = {}
            created_items = []
            
            # First pass: Create all items without parent
            for idx, item_data in enumerate(items_data):
                page_id = item_data.get('page_id')
                page = None
                if page_id:
                    page = Pages.objects.get(id=page_id)
                
                new_item = MenuItems.objects.create(
                    menus=menu,
                    title=item_data.get('title'),
                    url=item_data.get('url', ''),
                    pages=page,
                    menu_type=item_data.get('menu_type', 'page'),
                    menu_order=idx + 1,
                    parent_id=0, # Set temporarily to 0
                    target_blank=int(item_data.get('target_blank', 0)),
                    original_title=item_data.get('title', ''), # Use title as original if not provided
                    created_by=request.user,
                    updated_by=request.user,
                    created_at=timezone.now()
                )
                
                # key is the ID sent from client (temp or old ID)
                client_id = str(item_data.get('id', ''))  
                if client_id:
                    id_map[client_id] = new_item
                
                # Store data needed for second pass
                created_items.append({
                    'instance': new_item,
                    'parent_temp_id': str(item_data.get('parent_id', '0'))
                })
            
            # Second pass: Update parents
            for item_info in created_items:
                parent_temp_id = item_info['parent_temp_id']
                if parent_temp_id != '0' and parent_temp_id in id_map:
                    parent_instance = id_map[parent_temp_id]
                    item_info['instance'].parent_id = parent_instance.id
                    item_info['instance'].save()
                    
        return JsonResponse({
            'success': True,
            'message': 'Menu items saved successfully'
        })
    except Exception as e:
        import traceback
        print(traceback.format_exc())
        return JsonResponse({
            'success': False,
            'message': str(e)
        }, status=400)

@login_required
@require_POST
def delete_menu(request, menu_id):
    """Soft delete menu"""
    try:
        menu = get_object_or_404(Menus, id=menu_id)
        menu.deleted_at = timezone.now()
        menu.save()
        
        # Also delete menu items
        MenuItems.objects.filter(menus_id=menu.id).update(deleted_at=timezone.now())
        
        return JsonResponse({
            'success': True,
            'message': 'Menu deleted successfully'
        })
    except Exception as e:
        return JsonResponse({
            'success': False,
            'message': str(e)
        }, status=400)

@login_required
def get_menu_items(request, menu_id):
    """Get menu items as JSON"""
    try:
        menu = get_object_or_404(Menus, id=menu_id)
        items = MenuItems.objects.filter(
            menus=menu, 
            deleted_at__isnull=True
        ).order_by('menu_order')
        
        items_list = []
        for item in items:
            items_list.append({
                'id': item.id,
                'title': item.title,
                'url': item.url,
                'page_id': item.pages.id if item.pages else None,
                'page_title': item.pages.title if item.pages else '',
                'menu_type': item.menu_type,
                'parent_id': item.parent_id,
                'target_blank': item.target_blank,
                'menu_order': item.menu_order
            })
        
        return JsonResponse({
            'success': True,
            'items': items_list
        })
    except Exception as e:
        return JsonResponse({
            'success': False,
            'message': str(e)
        }, status=400)

# news setting 

@login_required
def news_list(request):
    """Display news list with DataTables"""
    context = {
        'page_title': 'News & Press Release Management'
    }
    return render(request, 'admin/news/news_list.html', context)

@login_required
def news_datatable(request):
    """DataTables server-side processing for news"""
    draw = int(request.GET.get('draw', 1))
    start = int(request.GET.get('start', 0))
    length = int(request.GET.get('length', 10))
    search_value = request.GET.get('search[value]', '')
    
    # Newest first unless the user sorted a column
    ordering = datatable_ordering(request, {
        'title': 'title',
        'description': 'description',
        'status': 'status',
        'created_at': 'created_at',
    })
    
    # Query
    news_query = News.objects.filter(deleted_at__isnull=True)
    
    # Search
    if search_value:
        news_query = news_query.filter(
            Q(title__icontains=search_value) |
            Q(code__icontains=search_value) |
            Q(description__icontains=search_value)
        )
    
    # Total records
    total_records = News.objects.filter(deleted_at__isnull=True).count()
    filtered_records = news_query.count()
    
    # Order and paginate
    news_query = news_query.order_by(*ordering)[start:start + length]
    
    # Prepare data
    data = []
    for news in news_query:
        status_badge = f'<span class="badge-enabled">Active</span>' if news.status == 1 else f'<span class="badge-disabled">Inactive</span>'
        
        media_preview = '<div class="no-image">No Image</div>'
        try:
            if news.media:
                media_preview = f'<img src="{escape(news.media.file_path.url)}" alt="thumbnail" class="table-thumbnail">'
        except Exception:
            pass
        
        actions = f'''
            <div class="btn-group" role="group">
        
        <div class="btn-group" role="group">
            <button id="btnGroupDrop{news.id}" type="button" class="btn btn-secondary btn-sm dropdown-toggle" data-bs-toggle="dropdown" aria-haspopup="true" aria-expanded="false">
                Actions
            </button>
            <div class="dropdown-menu" aria-labelledby="btnGroupDrop{news.id}">
                <button class="dropdown-item dropdown-item" style="width:100%; text-align:left; background:none; border:none;" onclick="editNews({news.id})" title="Edit">
                    <i class="fas fa-edit mr-2 text-primary"></i> Edit
                </button>
                <button class="dropdown-item dropdown-item" style="width:100%; text-align:left; background:none; border:none;" data-title="{escape(news.title)}" onclick="deleteNews({news.id}, this.dataset.title)" title="Delete">
                    <i class="fas fa-trash mr-2 text-danger"></i> <span class="text-danger">Delete</span>
                </button>
            </div>
        </div>
    </div>
        '''
        
        checkbox = f'<input type="checkbox" name="ids" class="bulk-checkbox" value="{news.id}">'
        
        data.append({
            'checkbox': checkbox,
            'id': news.id,
            'media': media_preview,
            'title': f'<div class="news-title">{escape(news.title)}</div><div class="news-code">{escape(news.code)}</div>',
            'description': escape(news.description[:100] + '...' if news.description and len(news.description) > 100 else (news.description or '')),
            'status': status_badge,
            'created_at': news.created_at.strftime('%b %d, %Y') if news.created_at else '',
            'actions': actions
        })
    
    return JsonResponse({
        'draw': draw,
        'recordsTotal': total_records,
        'recordsFiltered': filtered_records,
        'data': data
    })

@login_required
def news_create(request):
    """Create new news"""
    if request.method == 'POST':
        form = NewsForm(request.POST, request.FILES)
        if form.is_valid():
            news = form.save(commit=False)
            news.created_by = request.user
            news.updated_by = request.user
            news.created_at = timezone.now()
            news.save()
            
            if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                return JsonResponse({
                    'success': True,
                    'message': 'News created successfully'
                })
            return redirect('news_list')
        else:
            if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                return JsonResponse({
                    'success': False,
                    'errors': form.errors
                }, status=400)
    else:
        form = NewsForm()
    
    context = {
        'form': form,
        'page_title': 'Create News',
        'is_edit': False
    }
    return render(request, 'admin/news/news_form.html', context)

@login_required
def news_edit(request, news_id):
    """Edit existing news"""
    news = get_object_or_404(News, id=news_id, deleted_at__isnull=True)
    
    if request.method == 'POST':
        form = NewsForm(request.POST, request.FILES, instance=news)
        if form.is_valid():
            news = form.save(commit=False)
            news.updated_by = request.user
            news.save()
            
            if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                return JsonResponse({
                    'success': True,
                    'message': 'News updated successfully'
                })
            return redirect('news_list')
        else:
            if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                return JsonResponse({
                    'success': False,
                    'errors': form.errors
                }, status=400)
    else:
        form = NewsForm(instance=news, initial={'status': int(news.status)})
    
    context = {
        'form': form,
        'news': news,
        'page_title': 'Edit News',
        'is_edit': True
    }
    return render(request, 'admin/news/news_form.html', context)

@login_required
def news_get(request, news_id):
    """Get news data as JSON"""
    try:
        news = get_object_or_404(News, id=news_id, deleted_at__isnull=True)
        
        data = {
            'id': news.id,
            'code': news.code,
            'title': news.title,
            'description': news.description,
            'browser_title': news.browser_title,
            'meta_description': news.meta_description,
            'meta_keywords': news.meta_keywords,
            'media_id': None,
            'media_url': None,
            'status': news.status
        }
        try:
            if news.media:
                data['media_id'] = news.media.id
                data['media_url'] = news.media.file_path.url
        except Exception:
            pass
        
        return JsonResponse({
            'success': True,
            'data': data
        })
    except Exception as e:
        return JsonResponse({
            'success': False,
            'message': str(e)
        }, status=400)

@login_required
@require_POST
def news_delete(request, news_id):
    """Soft delete news"""
    try:
        news = get_object_or_404(News, id=news_id)
        news.deleted_at = timezone.now()
        news.save()
        
        return JsonResponse({
            'success': True,
            'message': 'News deleted successfully'
        })
    except Exception as e:
        return JsonResponse({
            'success': False,
            'message': str(e)
        }, status=400)

@login_required
@require_POST
def news_bulk_delete(request):
    """Soft delete multiple news via AJAX"""
    try:
        import json
        data = json.loads(request.body)
        ids = data.get('ids', [])
        
        if ids:
            News.objects.filter(id__in=ids).update(deleted_at=timezone.now())
            return JsonResponse({
                'success': True,
                'message': f'Successfully deleted {len(ids)} news items'
            })
        else:
            return JsonResponse({'success': False, 'message': 'No news selected'}, status=400)
    except Exception as e:
        return JsonResponse({'success': False, 'message': str(e)}, status=400)

@login_required
@require_POST
def news_toggle_status(request, news_id):
    """Toggle news status"""
    try:
        news = get_object_or_404(News, id=news_id, deleted_at__isnull=True)
        news.status = 0 if news.status == 1 else 1
        news.updated_by = request.user
        news.save()
        
        return JsonResponse({
            'success': True,
            'status': news.status,
            'message': f'News {"activated" if news.status == 1 else "deactivated"} successfully'
        })
    except Exception as e:
        return JsonResponse({
            'success': False,
            'message': str(e)
        }, status=400)

# media library

MEDIA_KIND_ALIASES = {
    'image': ['image', 'images', 'photo'],
    'video': ['video', 'videos'],
    'audio': ['audio'],
    'document': ['document', 'documents', 'pdf', 'doc', 'docx', 'xls', 'xlsx', 'ppt', 'pptx', 'txt'],
}
MEDIA_KIND_EXTENSIONS = {
    'image': {'jpg', 'jpeg', 'png', 'gif', 'webp', 'svg', 'bmp', 'heic'},
    'video': {'mp4', 'avi', 'mov', 'wmv', 'flv', 'webm', 'mkv', 'm4v'},
    'audio': {'mp3', 'wav', 'ogg', 'm4a', 'aac', 'flac'},
    'document': {'pdf', 'doc', 'docx', 'xls', 'xlsx', 'ppt', 'pptx', 'txt', 'csv'},
}


def _media_kind(media):
    """Normalise the many legacy media_type values ('Image', 'PDF', 'DOCX', ...)
    into one of image / video / audio / document / other."""
    mt = (media.media_type or '').strip().lower()
    for kind, aliases in MEDIA_KIND_ALIASES.items():
        if mt in aliases:
            return kind
    ext = os.path.splitext(str(media.file_path or media.file_name or ''))[1].lstrip('.').lower()
    for kind, exts in MEDIA_KIND_EXTENSIONS.items():
        if ext in exts:
            return kind
    ft = (media.file_type or '').lower()  # e.g. 'image/png', 'application/pdf'
    for kind in ('image', 'video', 'audio'):
        if ft.startswith(kind):
            return kind
    if 'pdf' in ft or 'word' in ft or 'document' in ft:
        return 'document'
    return 'other'


def _media_file_url(media):
    try:
        return media.file_path.url if media.file_path else ''
    except Exception:
        return ''


def _media_thumb_url(media, file_url, kind):
    """Thumbnail URL that actually resolves. Legacy rows store thumbs as
    storage-relative paths ('uploads/media/thumb/x.png'), stale local paths
    ('/media/x.jpg') or bucket-root URLs that don't exist; only the first kind
    is usable, everything else falls back to the original file."""
    if kind != 'image':
        return ''
    thumb = (media.thumb_file_path or '').strip()
    if thumb.startswith('uploads/'):
        try:
            return default_storage.url(thumb)
        except Exception:
            pass
    return file_url


def _media_type_filter_q(kind):
    if kind in MEDIA_KIND_ALIASES:
        return Q(media_type__iregex=r'^(%s)$' % '|'.join(MEDIA_KIND_ALIASES[kind]))
    if kind == 'other':
        known = [a for aliases in MEDIA_KIND_ALIASES.values() for a in aliases]
        return ~Q(media_type__iregex=r'^(%s)$' % '|'.join(known))
    return Q()


@login_required
def media_list(request):
    """Media library page; rows are loaded page by page from media_list_data."""
    context = {
        'page_title': 'Media Library',
        'current_type': request.GET.get('type', '').strip().lower(),
    }
    return render(request, 'admin/media/media_list.html', context)


def _media_row(media):
    file_url = _media_file_url(media)
    kind = _media_kind(media)
    file_type = (media.file_type or '').split('/')[-1] or os.path.splitext(media.file_name or '')[1].lstrip('.')
    return {
        'id': media.id,
        'file_name': media.file_name or '',
        'file_url': file_url,
        'thumb_url': _media_thumb_url(media, file_url, kind),
        'file_type': file_type.upper(),
        'file_size': media.file_size or '',
        'dimensions': media.dimensions or '',
        'media_type': kind,
        'title': media.title or media.file_name or '',
        'description': media.description or '',
        'alt_text': media.alt_text or '',
        'created_at': timezone.localtime(media.created_at).strftime('%d %b %Y') if media.created_at else '',
    }


# DataTables column index -> model field used for ordering
MEDIA_ORDER_COLUMNS = {
    2: 'title',
    3: 'media_type',
    4: 'file_type',
    5: 'file_size',
    6: 'dimensions',
    7: 'created_at',
}


@login_required
@require_http_methods(["GET"])
def media_list_data(request):
    """Server-side DataTables endpoint: filters, searches, orders and pages in the DB."""
    def _int(name, default):
        try:
            return int(request.GET.get(name, default))
        except (TypeError, ValueError):
            return default

    draw = _int('draw', 1)
    start = max(_int('start', 0), 0)
    length = _int('length', 25)
    if length <= 0 or length > 100:
        length = 100

    base = MediaLibrary.objects.filter(deleted_at__isnull=True)
    records_total = base.count()

    qs = base
    media_type_filter = request.GET.get('type', '').strip().lower()
    if media_type_filter:
        qs = qs.filter(_media_type_filter_q(media_type_filter))

    search = request.GET.get('search[value]', '').strip()
    if search:
        qs = qs.filter(
            Q(title__icontains=search) |
            Q(file_name__icontains=search) |
            Q(description__icontains=search) |
            Q(file_type__icontains=search) |
            Q(media_type__icontains=search)
        )
    records_filtered = qs.count()

    order_field = MEDIA_ORDER_COLUMNS.get(_int('order[0][column]', -1))
    if order_field:
        from django.db.models.functions import Lower, Coalesce, NullIf
        from django.db.models import Value
        if order_field == 'created_at':
            expr = F(order_field)
        elif order_field == 'title':
            # rows without a title are shown by file name, so sort by that
            expr = Lower(Coalesce(NullIf('title', Value('')), 'file_name'))
        else:
            expr = Lower(order_field)
        desc = request.GET.get('order[0][dir]') == 'desc'
        qs = qs.order_by(expr.desc() if desc else expr.asc(), '-id')
    else:
        qs = qs.order_by('-created_at', '-id')

    data = []
    for i, media in enumerate(qs[start:start + length], start=start + 1):
        row = _media_row(media)
        row['sno'] = i
        data.append(row)

    return JsonResponse({
        'draw': draw,
        'recordsTotal': records_total,
        'recordsFiltered': records_filtered,
        'data': data,
    })

@login_required
@require_POST
def media_upload(request):
    """Handle media file upload"""
    try:
        uploaded_file = request.FILES.get('file')
        if not uploaded_file:
            return JsonResponse({
                'success': False,
                'message': 'No file uploaded'
            }, status=400)
        
        # Validate file size (10MB limit)
        max_size = 10 * 1024 * 1024
        if uploaded_file.size > max_size:
            return JsonResponse({
                'success': False,
                'message': 'File size exceeds 10MB limit'
            }, status=400)
        
        # Get form data
        title = request.POST.get('title', '').strip()
        description = request.POST.get('description', '').strip()
        alt_text = request.POST.get('alt_text', '').strip()
        
        # Determine media type
        file_ext = os.path.splitext(uploaded_file.name)[1].lower()
        file_type = file_ext.replace('.', '')
        
        image_extensions = ['.jpg', '.jpeg', '.png', '.gif', '.webp', '.svg']
        video_extensions = ['.mp4', '.avi', '.mov', '.wmv', '.flv', '.webm']
        document_extensions = ['.pdf', '.doc', '.docx', '.xls', '.xlsx', '.ppt', '.pptx']
        
        if file_ext in image_extensions:
            media_type = 'image'
        elif file_ext in video_extensions:
            media_type = 'video'
        elif file_ext in document_extensions:
            media_type = 'document'
        else:
            media_type = 'other'
        
        # Calculate file size
        file_size_bytes = uploaded_file.size
        if file_size_bytes < 1024:
            file_size = f"{file_size_bytes} B"
        elif file_size_bytes < 1024 * 1024:
            file_size = f"{file_size_bytes / 1024:.2f} KB"
        else:
            file_size = f"{file_size_bytes / (1024 * 1024):.2f} MB"
        
        # Generate unique filename
        timestamp = timezone.now().strftime('%Y%m%d_%H%M%S')
        clean_filename = uploaded_file.name.replace(' ', '_')
        filename = f"{timestamp}_{clean_filename}"
        
        # Process dimensions for images
        dimensions = None
        thumb_url = ''
        slider_url = ''
        
        if media_type == 'image':
            try:
                img = Image.open(uploaded_file)
                dimensions = f"{img.width}x{img.height}"
                
                # Convert RGBA to RGB if necessary
                if img.mode in ('RGBA', 'LA', 'P'):
                    background = Image.new('RGB', img.size, (255, 255, 255))
                    if img.mode == 'RGBA':
                        background.paste(img, mask=img.split()[-1])
                    else:
                        background.paste(img)
                    img = background
                
                # Reset file pointer for saving
                uploaded_file.seek(0)
                
            except Exception as e:
                print(f"Error processing image: {e}")
        
        # Create media record
        media = MediaLibrary()
        media.file_name = uploaded_file.name
        media.file_path = uploaded_file
        media.thumb_file_path = thumb_url
        media.slider_file_path = slider_url if media_type == 'image' else None
        media.file_type = file_type
        media.file_size = file_size
        media.dimensions = dimensions
        media.media_type = media_type
        media.title = title or uploaded_file.name
        media.description = description
        media.alt_text = alt_text
        media.created_by = request.user
        media.updated_by = request.user
        media.save()
        
        return JsonResponse({
            'success': True,
            'message': 'File uploaded successfully',
            'media_id': media.id
        })
        
    except Exception as e:
        print(f"Upload error: {str(e)}")
        return JsonResponse({
            'success': False,
            'message': f'Upload failed: {str(e)}'
        }, status=500)

@require_http_methods(["GET"])
def media_get(request, media_id):
    """Get media data as JSON"""
    # Check authentication WITHOUT redirecting
    if not request.user.is_authenticated:
        return JsonResponse({
            'success': False,
            'message': 'Authentication required'
        }, status=401)
    
    try:
        media = get_object_or_404(MediaLibrary, id=media_id, deleted_at__isnull=True)
        
        try:
            file_url = media.file_path.url if media.file_path else ''
        except:
            file_url = ''
        
        thumb_url = _media_thumb_url(media, file_url, _media_kind(media)) or file_url
        slider_url = media.slider_file_path if media.slider_file_path else file_url
        
        data = {
            'id': media.id,
            'file_name': media.file_name,
            'file_path': file_url,
            'thumb_file_path': thumb_url,
            'slider_file_path': slider_url,
            'file_type': media.file_type,
            'file_size': media.file_size,
            'dimensions': media.dimensions,
            'media_type': media.media_type,
            'title': media.title or '',
            'description': media.description or '',
            'alt_text': media.alt_text or '',
            'created_at': media.created_at.strftime('%b %d, %Y %I:%M %p') if media.created_at else ''
        }
        
        return JsonResponse({
            'success': True,
            'data': data
        })
    except MediaLibrary.DoesNotExist:
        return JsonResponse({
            'success': False,
            'message': 'Media not found'
        }, status=404)
    except Exception as e:
        return JsonResponse({
            'success': False,
            'message': f'Failed to load media: {str(e)}'
        }, status=500)

@require_http_methods(["POST"])
def media_update(request, media_id):
    """Update media metadata"""
    if not request.user.is_authenticated:
        return JsonResponse({
            'success': False,
            'message': 'Authentication required'
        }, status=401)
    
    try:
        media = get_object_or_404(MediaLibrary, id=media_id, deleted_at__isnull=True)
        
        media.title = request.POST.get('title', '').strip() or media.title
        media.description = request.POST.get('description', '').strip()
        media.alt_text = request.POST.get('alt_text', '').strip()
        media.updated_by = request.user
        media.updated_at = timezone.now()
        media.save()
        
        return JsonResponse({
            'success': True,
            'message': 'Media updated successfully'
        })
    except MediaLibrary.DoesNotExist:
        return JsonResponse({
            'success': False,
            'message': 'Media not found'
        }, status=404)
    except Exception as e:
        return JsonResponse({
            'success': False,
            'message': f'Update failed: {str(e)}'
        }, status=500)

@require_http_methods(["POST"])
def media_delete(request, media_id):
    """Soft delete media"""
    if not request.user.is_authenticated:
        return JsonResponse({
            'success': False,
            'message': 'Authentication required'
        }, status=401)
    
    try:
        media = get_object_or_404(MediaLibrary, id=media_id, deleted_at__isnull=True)
        media.deleted_at = timezone.now()
        media.save()
        
        return JsonResponse({
            'success': True,
            'message': 'Media deleted successfully'
        })
    except MediaLibrary.DoesNotExist:
        return JsonResponse({
            'success': False,
            'message': 'Media not found'
        }, status=404)
    except Exception as e:
        return JsonResponse({
            'success': False,
            'message': f'Delete failed: {str(e)}'
        }, status=500)
    
# Photos Functionalities

from django.shortcuts import render, get_object_or_404
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.views.decorators.http import require_http_methods
from django.core.paginator import Paginator
from django.db.models import Q
from datetime import datetime
import json

@login_required
def photo_gallery(request):
    """Main photo gallery page"""
    categories = Categories.objects.filter(
        deleted_at__isnull=True,
        type='photo'
    ).order_by('name')
    
    context = {
        'categories': categories
    }
    return render(request, "admin/media/photo_gallery.html", context)

@login_required
def photo_datatable(request):
    """DataTable AJAX endpoint for photos"""
    draw = int(request.GET.get('draw', 1))
    start = int(request.GET.get('start', 0))
    length = int(request.GET.get('length', 12))
    search_value = request.GET.get('search[value]', '')
    
    # Filters
    category_filter = request.GET.get('category', '')
    
    # Base query
    photos = Photos.objects.filter(deleted_at__isnull=True).select_related(
        'media', 'categories', 'created_by'
    )
    
    # Apply filters
    if category_filter:
        photos = photos.filter(categories_id=category_filter)
    
    # Apply search
    if search_value:
        photos = photos.filter(
            Q(title__icontains=search_value) |
            Q(description__icontains=search_value) |
            Q(media__file_name__icontains=search_value) |
            Q(alt_text__icontains=search_value)
        )
    
    # Total records
    total_records = Photos.objects.filter(deleted_at__isnull=True).count()
    filtered_records = photos.count()
    
    # Newest first unless the user sorted a column
    ordering = datatable_ordering(request, {
        'info': 'title',
        'description': 'description',
        'created_at': 'created_at',
    })
    photos = photos.order_by(*ordering)
    
    # Pagination
    photos = photos[start:start + length]
    
    # Prepare data
    data = []
    for photo in photos:
        preview = '<div class="no-preview">No Image</div>'
        try:
            if photo.media and photo.media.file_path:
                preview = f'''
                    <img src="{photo.media.file_path.url}" 
                         class="photo-preview-img" 
                         alt="{photo.alt_text or photo.title or 'Photo'}"
                         onclick="viewPhoto({photo.id})">
                '''
        except Exception:
            pass
        
        # Info
        category_name = photo.categories.name if photo.categories else 'Uncategorized'
        info = f'''
            <div class="photo-info">
                <div class="photo-title">{photo.title or 'Untitled'}</div>
                <div class="photo-meta">
                    <span class="category-badge">{category_name}</span>
                </div>
            </div>
        '''
        
        # Description
        description = photo.description[:100] + '...' if photo.description and len(photo.description) > 100 else (photo.description or '-')
        
        # Actions
        actions = f'''
            <div class="photo-actions">
                <button class="btn-photo-action btn-view" onclick="viewPhoto({photo.id})" title="View">
                    <i class="fas fa-eye"></i>
                </button>
                <button class="btn-photo-action btn-edit" onclick="editPhoto({photo.id})" title="Edit">
                    <i class="fas fa-edit"></i>
                </button>
                <button class="btn-photo-action btn-delete" onclick="deletePhoto({photo.id}, '{photo.title or 'this photo'}')" title="Delete">
                    <i class="fas fa-trash"></i>
                </button>
            </div>
        '''
        
        checkbox = f'<input type="checkbox" name="ids" class="bulk-checkbox" value="{photo.id}">'

        data.append({
            'checkbox': checkbox,
            'id': photo.id,
            'preview': preview,
            'info': info,
            'description': description,
            'created_at': photo.created_at.strftime('%Y-%m-%d'),
            'actions': actions
        })
    
    return JsonResponse({
        'draw': draw,
        'recordsTotal': total_records,
        'recordsFiltered': filtered_records,
        'data': data
    })

@require_http_methods(["POST"])
def photo_create(request):
    """Create a new photo with media library upload"""
    try:
        title = request.POST.get('title', '')
        description = request.POST.get('description', '')
        alt_text = request.POST.get('alt_text', '')
        category_id = request.POST.get('category_id')
        
        # Check if uploading new file or using existing media
        uploaded_file = request.FILES.get('file')
        media_id = request.POST.get('media_id')
        
        if not uploaded_file and not media_id:
            return JsonResponse({
                'success': False,
                'message': 'Please upload a file or select from media library'
            }, status=400)
        
        # If new file uploaded, create media library entry
        if uploaded_file:
            from PIL import Image
            import os
            
            # Get file info
            file_name = uploaded_file.name
            file_size = uploaded_file.size
            file_type = file_name.split('.')[-1].lower()
            
            # Determine media type
            image_extensions = ['jpg', 'jpeg', 'png', 'gif', 'webp', 'bmp']
            video_extensions = ['mp4', 'avi', 'mov', 'wmv', 'flv']
            document_extensions = ['pdf', 'doc', 'docx', 'xls', 'xlsx', 'ppt', 'pptx']
            
            if file_type in image_extensions:
                media_type = 'image'
            elif file_type in video_extensions:
                media_type = 'video'
            elif file_type in document_extensions:
                media_type = 'document'
            else:
                media_type = 'other'
            
            # Get dimensions for images
            dimensions = None
            if media_type == 'image':
                try:
                    img = Image.open(uploaded_file)
                    dimensions = f"{img.width}x{img.height}"
                    uploaded_file.seek(0)  # Reset file pointer
                except:
                    pass
            
            # Format file size
            if file_size < 1024:
                formatted_size = f"{file_size} B"
            elif file_size < 1024 * 1024:
                formatted_size = f"{file_size / 1024:.2f} KB"
            else:
                formatted_size = f"{file_size / (1024 * 1024):.2f} MB"
            
            # Create MediaLibrary entry
            media = MediaLibrary.objects.create(
                file_name=file_name,
                file_path=uploaded_file,
                thumb_file_path='',  # Can be generated separately
                slider_file_path='',
                file_type=file_type,
                file_size=formatted_size,
                dimensions=dimensions,
                media_type=media_type,
                title=title,
                description=description,
                alt_text=alt_text,
                created_by=request.user,
                updated_by=request.user
            )
        else:
            # Use existing media
            media = get_object_or_404(MediaLibrary, id=media_id, deleted_at__isnull=True)
        
        # Create Photo entry
        photo = Photos.objects.create(
            media=media,
            title=title,
            description=description,
            alt_text=alt_text,
            categories_id=category_id if category_id else None,
            created_by=request.user,
            updated_by=request.user
        )
        
        return JsonResponse({
            'success': True,
            'message': 'Photo created successfully',
            'photo_id': photo.id
        })
        
    except Exception as e:
        import traceback
        return JsonResponse({
            'success': False,
            'message': str(e),
            'traceback': traceback.format_exc()
        }, status=500)

@login_required
def photo_get(request, photo_id):
    """Get photo details with full media library data"""
    try:
        photo = get_object_or_404(
            Photos.objects.select_related('media', 'categories', 'created_by'),
            id=photo_id,
            deleted_at__isnull=True
        )
        
        # Get media library data
        media_data = {}
        try:
            if photo.media:
                media_data = {
                    'id': photo.media.id,
                    'file_path': photo.media.file_path.url if photo.media.file_path else '',
                    'file_name': photo.media.file_name,
                    'file_size': photo.media.file_size,
                    'file_type': photo.media.file_type,
                    'dimensions': photo.media.dimensions or '',
                    'media_type': photo.media.media_type,
                    'thumb_path': photo.media.thumb_file_path or (photo.media.file_path.url if photo.media.file_path else ''),
                    'slider_path': photo.media.slider_file_path or '',
                }
        except Exception:
            pass
        
        data = {
            'id': photo.id,
            'title': photo.title or '',
            'description': photo.description or '',
            'alt_text': photo.alt_text or '',
            'category_id': photo.categories.id if photo.categories else None,
            'category_name': photo.categories.name if photo.categories else 'Uncategorized',
            'created_at': photo.created_at.strftime('%Y-%m-%d %H:%M'),
            'updated_at': photo.updated_at.strftime('%Y-%m-%d %H:%M'),
            'created_by': photo.created_by.username if photo.created_by else '',
            'media': media_data
        }
        
        return JsonResponse({
            'success': True,
            'data': data
        })
        
    except Exception as e:
        import traceback
        return JsonResponse({
            'success': False,
            'message': str(e),
            'traceback': traceback.format_exc()
        }, status=500)

@login_required
@require_http_methods(["POST"])
def photo_update(request, photo_id):
    """Update photo details"""
    try:
        photo = get_object_or_404(Photos, id=photo_id, deleted_at__isnull=True)
        
        photo.title = request.POST.get('title', photo.title)
        photo.description = request.POST.get('description', photo.description)
        photo.alt_text = request.POST.get('alt_text', photo.alt_text)
        
        category_id = request.POST.get('category_id')
        if category_id:
            photo.categories_id = category_id
        
        photo.updated_by = request.user
        photo.save()
        
        return JsonResponse({
            'success': True,
            'message': 'Photo updated successfully'
        })
        
    except Exception as e:
        return JsonResponse({
            'success': False,
            'message': str(e)
        }, status=500)

@login_required
@require_http_methods(["POST"])
def photo_delete(request, photo_id):
    """Soft delete a photo"""
    try:
        photo = get_object_or_404(Photos, id=photo_id, deleted_at__isnull=True)
        
        photo.deleted_at = datetime.now()
        photo.updated_by = request.user
        photo.save()
        
        return JsonResponse({
            'success': True,
            'message': 'Photo deleted successfully'
        })
        
    except Exception as e:
        return JsonResponse({
            'success': False,
            'message': str(e)
        }, status=500)

@login_required
@require_POST
def photo_bulk_delete(request):
    """Soft delete multiple photos via AJAX"""
    try:
        import json
        data = json.loads(request.body)
        ids = data.get('ids', [])
        
        if ids:
            Photos.objects.filter(id__in=ids).update(
                deleted_at=datetime.now(),
                updated_by=request.user
            )
            return JsonResponse({
                'success': True,
                'message': f'Successfully deleted {len(ids)} photos'
            })
        else:
            return JsonResponse({'success': False, 'message': 'No photos selected'}, status=400)
    except Exception as e:
        return JsonResponse({'success': False, 'message': str(e)}, status=500)

@login_required
def media_library_list(request):
    """Get available media for photo selection"""
    try:
        search = request.GET.get('search', '')
        
        media_items = MediaLibrary.objects.filter(
            deleted_at__isnull=True,
            media_type='image'
        )
        
        if search:
            media_items = media_items.filter(
                Q(file_name__icontains=search) |
                Q(title__icontains=search)
            )
        
        media_items = media_items.order_by('-created_at')[:20]
        
        data = [{
            'id': item.id,
            'file_name': item.file_name,
            'file_path': item.file_path.url if item.file_path else '',
            'thumb_path': item.thumb_file_path or (item.file_path.url if item.file_path else ''),
            'title': item.title or item.file_name
        } for item in media_items]
        
        return JsonResponse({
            'success': True,
            'data': data
        })
        
    except Exception as e:
        return JsonResponse({
            'success': False,
            'message': str(e)
        }, status=500)

# sliders and slider Photos.....

# Helper function to safely get media URL
def get_media_url(media_object, default='https://s3-alpha.figma.com/hub/file/4093188630/561dfe3e-e5f8-415c-9b26-fbdf94897722-cover.png'):
    """Safely extract URL from media object's file_path field"""
    if not media_object:
        return default
    
    try:
        file_path = media_object.file_path
        if not file_path:
            return default
        # Check if it's a FileField/ImageField with .url attribute
        if hasattr(file_path, 'url'):
            try:
                return file_path.url
            except ValueError:
                return default
        # If it's a CharField, convert to string
        return str(file_path)
    except (AttributeError, Exception) as e:
        print(f"Error getting media URL: {e}")
        return default

@login_required
def slider_list(request):
    """Main slider list view - renders the page with DataTables"""
    context = {
        "page_title": "Slider Management"
    }
    return render(request, 'admin/sliders/list.html', context)

@login_required
def slider_datatable(request):
    """DataTables server-side processing for sliders"""
    try:
        draw = int(request.GET.get('draw', 1))
        start = int(request.GET.get('start', 0))
        length = int(request.GET.get('length', 12))
        search_value = request.GET.get('search[value]', '')

        # Newest first unless the user sorted a column
        ordering = datatable_ordering(request, {
            'dimensions': 'width',
            'photos': 'photo_count',
            'created_at': 'created_at',
        })

        # Query sliders with photo count
        sliders = Sliders.objects.annotate(
            photo_count=Count('photos', filter=Q(photos__deleted_at__isnull=True))
        )
        
        # Apply search
        if search_value:
            sliders = sliders.filter(
                Q(slider_name__icontains=search_value) |
                Q(code__icontains=search_value)
            )

        # Get total count
        total_records = sliders.count()
        
        # Apply ordering and pagination
        sliders = sliders.order_by(*ordering)[start:start + length]

        # Check manage-slider permission
        has_manage_slider = False
        try:
            role_user = request.user.user_roles.first()
            role = role_user.role if role_user else None
            role_name = role.name if role else None
            if role_name == "Admin":
                has_manage_slider = True
            elif role:
                from home.models import RoleHasPermissions
                has_manage_slider = RoleHasPermissions.objects.filter(role=role, permission__name='manage-slider').exists()
        except Exception:
            pass

        # Prepare data
        data = []
        for slider in sliders:
            actions_html = ""
            if has_manage_slider:
                actions_html = f'''
                    <div class="action-buttons">
                        <button class="btn-action btn-photos" onclick="managePhotos({slider.id})" title="Manage Photos">
                            <i class="fas fa-images"></i>
                        </button>
                        <button class="btn-action btn-edit" onclick="editSlider({slider.id})" title="Edit">
                            <i class="fas fa-edit"></i>
                        </button>
                        <button class="btn-action btn-delete" 
                            onclick="deleteSlider({slider.id}, '{slider.slider_name.replace("'", "\\'")}')" 
                            title="Delete">
                            <i class="fas fa-trash"></i>
                        </button>
                    </div>
                '''
            else:
                actions_html = '<span class="text-muted" style="font-size:13px;">No actions</span>'

            data.append({
                'id': slider.id,
                'slider_info': f'''
                    <div class="slider-info">
                        <div class="slider-name">{slider.slider_name}</div>
                        <div class="slider-meta">
                            <span class="code-badge">{slider.code}</span>
                        </div>
                    </div>
                ''',
                'dimensions': f'''
                    <span class="dimension-badge">
                        <i class="fas fa-expand-arrows-alt"></i>
                        {slider.width}×{slider.height}
                    </span>
                ''',
                'photos': f'''
                    <span class="photo-count-badge">
                        <i class="fas fa-images"></i>
                        {slider.photo_count}
                    </span>
                ''',
                'created_at': slider.created_at.strftime('%b %d, %Y') if slider.created_at else '-',
                'actions': actions_html
            })

        return JsonResponse({
            'draw': draw,
            'recordsTotal': total_records,
            'recordsFiltered': total_records,
            'data': data
        })
    except Exception as e:
        return JsonResponse({
            'error': str(e),
            'draw': int(request.GET.get('draw', 1)),
            'recordsTotal': 0,
            'recordsFiltered': 0,
            'data': []
        })

@login_required
@require_http_methods(["POST"])
def slider_create(request):
    """Create new slider"""
    try:
        slider_name = request.POST.get('slider_name', '').strip()
        code = request.POST.get('code', '').strip()
        width = int(request.POST.get('width', 0))
        height = int(request.POST.get('height', 0))

        # Validation
        if not slider_name or not code:
            return JsonResponse({
                'success': False,
                'message': 'Slider name and code are required'
            })

        if width <= 0 or height <= 0:
            return JsonResponse({
                'success': False,
                'message': 'Width and height must be positive numbers'
            })

        # Check if code already exists
        if Sliders.objects.filter(code=code).exists():
            return JsonResponse({
                'success': False,
                'message': 'Slider code already exists'
            })

        slider = Sliders.objects.create(
            slider_name=slider_name,
            code=code,
            width=width,
            height=height,
            created_by=request.user,
            updated_by=request.user
        )

        return JsonResponse({
            'success': True,
            'message': 'Slider created successfully',
            'slider_id': slider.id
        })
    except ValueError:
        return JsonResponse({
            'success': False,
            'message': 'Invalid width or height value'
        })
    except Exception as e:
        return JsonResponse({
            'success': False,
            'message': str(e)
        })

@login_required
def slider_get(request, slider_id):
    """Get slider details"""
    try:
        slider = get_object_or_404(Sliders, id=slider_id)
        return JsonResponse({
            'success': True,
            'data': {
                'id': slider.id,
                'slider_name': slider.slider_name,
                'code': slider.code,
                'width': slider.width,
                'height': slider.height,
                'created_at': slider.created_at.strftime('%Y-%m-%d %H:%M') if slider.created_at else None
            }
        })
    except Exception as e:
        return JsonResponse({
            'success': False,
            'message': str(e)
        })

@login_required
@require_http_methods(["POST"])
def slider_update(request, slider_id):
    """Update slider"""
    try:
        slider = get_object_or_404(Sliders, id=slider_id)
        
        slider_name = request.POST.get('slider_name', '').strip()
        code = request.POST.get('code', '').strip()
        width = int(request.POST.get('width', 0))
        height = int(request.POST.get('height', 0))

        # Validation
        if not slider_name or not code:
            return JsonResponse({
                'success': False,
                'message': 'Slider name and code are required'
            })

        if width <= 0 or height <= 0:
            return JsonResponse({
                'success': False,
                'message': 'Width and height must be positive numbers'
            })

        # Check if code exists for other sliders
        if Sliders.objects.filter(code=code).exclude(id=slider_id).exists():
            return JsonResponse({
                'success': False,
                'message': 'Slider code already exists'
            })

        slider.slider_name = slider_name
        slider.code = code
        slider.width = width
        slider.height = height
        slider.updated_by = request.user
        slider.save()

        return JsonResponse({
            'success': True,
            'message': 'Slider updated successfully'
        })
    except ValueError:
        return JsonResponse({
            'success': False,
            'message': 'Invalid width or height value'
        })
    except Exception as e:
        return JsonResponse({
            'success': False,
            'message': str(e)
        })

@login_required
@require_http_methods(["POST"])
def slider_delete(request, slider_id):
    """Delete slider and all associated photos"""
    try:
        slider = get_object_or_404(Sliders, id=slider_id)
        slider.delete()
        
        return JsonResponse({
            'success': True,
            'message': 'Slider deleted successfully'
        })
    except Exception as e:
        return JsonResponse({
            'success': False,
            'message': str(e)
        })

# ============= SLIDER PHOTOS VIEWS =============

@login_required
def slider_photos_list(request, slider_id):
    """Slider photos management view"""
    slider = get_object_or_404(Sliders, id=slider_id)
    context = {
        'slider': slider,
        'page_title': f'Photos - {slider.slider_name}'
    }
    return render(request, 'admin/sliders/photos.html', context)

@login_required
def slider_photos_datatable(request, slider_id):
    """DataTables for slider photos"""
    try:
        draw = int(request.GET.get('draw', 1))
        start = int(request.GET.get('start', 0))
        length = int(request.GET.get('length', 12))
        search_value = request.GET.get('search[value]', '')

        photos = SliderPhotos.objects.filter(
            sliders_id=slider_id,
            deleted_at__isnull=True
        ).select_related('media')

        # Apply search
        if search_value:
            photos = photos.filter(
                Q(title__icontains=search_value) |
                Q(button_text__icontains=search_value)
            )

        total_records = photos.count()
        photos = photos.order_by('-id')[start:start + length]

        data = []
        for photo in photos:
            # Use helper function to get media URL
            media_url = get_media_url(photo.media)
            title = photo.title or 'Untitled'
            
            data.append({
                'id': photo.id,
                'preview': f'<img src="{media_url}" class="photo-preview" alt="{photo.alt_text or title}">',
                'info': f'''
                    <div class="photo-info">
                        <div class="photo-title">{title}</div>
                        <div class="photo-button-info">
                            {f'<span class="button-badge">{photo.button_text}</span>' if photo.button_text else ''}
                        </div>
                    </div>
                ''',
                'created_at': photo.created_at.strftime('%b %d, %Y') if photo.created_at else '-',
                'actions': f'''
                    <div class="btn-group" role="group">
        <button class="btn btn-info btn-sm mr-1" onclick="viewPhoto({photo.id})" title="View">
                            <i class="fas fa-eye"></i>
                        </button>
        <div class="btn-group" role="group">
            <button id="btnGroupDrop{photo.id}" type="button" class="btn btn-secondary btn-sm dropdown-toggle" data-bs-toggle="dropdown" aria-haspopup="true" aria-expanded="false">
                Actions
            </button>
            <div class="dropdown-menu" aria-labelledby="btnGroupDrop{photo.id}">
                <button class="dropdown-item dropdown-item" style="width:100%; text-align:left; background:none; border:none;" onclick="editPhoto({photo.id})" title="Edit">
                            <i class="fas fa-edit mr-2 text-primary"></i> Edit
                        </button>
                <button class="dropdown-item dropdown-item" style="width:100%; text-align:left; background:none; border:none;" onclick="deletePhoto({photo.id})" title="Delete">
                            <i class="fas fa-trash mr-2 text-danger"></i> <span class="text-danger">Delete</span>
                        </button>
            </div>
        </div>
    </div>
                '''
            })

        return JsonResponse({
            'draw': draw,
            'recordsTotal': total_records,
            'recordsFiltered': total_records,
            'data': data
        })
    except Exception as e:
        return JsonResponse({
            'error': str(e),
            'draw': int(request.GET.get('draw', 1)),
            'recordsTotal': 0,
            'recordsFiltered': 0,
            'data': []
        })

@login_required
@require_http_methods(["POST"])
def slider_photo_create(request, slider_id):
    """Add photo to slider"""
    try:
        media_id = request.POST.get('media_id')
        title = request.POST.get('title', '').strip()
        description = request.POST.get('description', '').strip()
        alt_text = request.POST.get('alt_text', '').strip()
        button_text = request.POST.get('button_text', '').strip()
        button_link = request.POST.get('button_link', '').strip()
        button_link_target = request.POST.get('button_link_target', '_self')

        # Validation
        if not media_id:
            return JsonResponse({
                'success': False,
                'message': 'Please select an image'
            })

        # Verify slider exists
        slider = get_object_or_404(Sliders, id=slider_id)

        # Verify media exists
        media = get_object_or_404(MediaLibrary, id=media_id)

        photo = SliderPhotos.objects.create(
            sliders=slider,
            media=media,
            title=title if title else None,
            description=description if description else None,
            alt_text=alt_text if alt_text else None,
            button_text=button_text if button_text else None,
            button_link=button_link if button_link else None,
            button_link_target=button_link_target,
            created_by=request.user,
            updated_by=request.user
        )

        return JsonResponse({
            'success': True,
            'message': 'Photo added successfully',
            'photo_id': photo.id
        })
    except Exception as e:
        return JsonResponse({
            'success': False,
            'message': str(e)
        })

@login_required
def slider_photo_get(request, photo_id):
    """Get slider photo details"""
    try:
        photo = get_object_or_404(SliderPhotos, id=photo_id, deleted_at__isnull=True)
        
        # Use helper function to get media URL
        media_url = get_media_url(photo.media)

        return JsonResponse({
            'success': True,
            'data': {
                'id': photo.id,
                'media_id': photo.media_id,
                'media_url': media_url,
                'title': photo.title or '',
                'description': photo.description or '',
                'alt_text': photo.alt_text or '',
                'button_text': photo.button_text or '',
                'button_link': photo.button_link or '',
                'button_link_target': photo.button_link_target or '_self'
            }
        })
    except Exception as e:
        return JsonResponse({
            'success': False,
            'message': str(e)
        })

@login_required
@require_http_methods(["POST"])
def slider_photo_update(request, photo_id):
    """Update slider photo"""
    try:
        photo = get_object_or_404(SliderPhotos, id=photo_id, deleted_at__isnull=True)
        
        title = request.POST.get('title', '').strip()
        description = request.POST.get('description', '').strip()
        alt_text = request.POST.get('alt_text', '').strip()
        button_text = request.POST.get('button_text', '').strip()
        button_link = request.POST.get('button_link', '').strip()
        button_link_target = request.POST.get('button_link_target', '_self')

        media_id = request.POST.get('media_id')  # Get media_id from form

        # Update media if provided
        if media_id:
            media = get_object_or_404(MediaLibrary, id=media_id)
            photo.media = media
            
        photo.title = title if title else None
        photo.description = description if description else None
        photo.alt_text = alt_text if alt_text else None
        photo.button_text = button_text if button_text else None
        photo.button_link = button_link if button_link else None
        photo.button_link_target = button_link_target
        photo.updated_by = request.user
        photo.save()

        return JsonResponse({
            'success': True,
            'message': 'Photo updated successfully'
        })
    except Exception as e:
        return JsonResponse({
            'success': False,
            'message': str(e)
        })

@login_required
@require_http_methods(["POST"])
def slider_photo_delete(request, photo_id):
    """Soft delete slider photo"""
    try:
        photo = get_object_or_404(SliderPhotos, id=photo_id, deleted_at__isnull=True)
        photo.deleted_at = timezone.now()
        photo.save()
        
        return JsonResponse({
            'success': True,
            'message': 'Photo deleted successfully'
        })
    except Exception as e:
        return JsonResponse({
            'success': False,
            'message': str(e)
        })

# slider photos end 

##@login_required
def course_list(request):
    """Main course list view"""
    return render(request, 'admin/courses/list.html')

##@login_required
def course_datatable(request):
    """DataTables server-side processing for courses"""
    try:
        draw = int(request.GET.get('draw', 1))
        start = int(request.GET.get('start', 0))
        length = int(request.GET.get('length', 12))
        search_value = request.GET.get('search[value]', '')
        status_filter = request.GET.get('status', '')

        # Newest first unless the user sorted a column
        ordering = datatable_ordering(request, {
            'course_info': 'course_name',
            'status': 'status',
            'created_at': 'created_at',
        })

        # Query courses
        # courses = Courses.objects.select_related('media')
        courses = Courses.objects.select_related('highest_qualification').all()

        # Apply status filter
        if status_filter:
            courses = courses.filter(status=int(status_filter))
        
        # Apply search
        if search_value:
            courses = courses.filter(
                Q(course_name__icontains=search_value) |
                Q(course_code__icontains=search_value) |
                Q(description__icontains=search_value)
            )

        # Get total count
        total_records = courses.count()
        
        # Check for export
        if request.GET.get('export') == 'excel':
            return export_to_excel(
                queryset=courses,
                filename="courses_list",
                columns=['course_name', 'course_code', 'highest_qualification.qualification_name', 'credit_hours', 'status', 'created_at'],
                headers=['Course Name', 'Code', 'Qualification', 'Credit Hours', 'Status', 'Created At']
            )

        # Apply ordering and pagination
        courses = courses.order_by(*ordering)[start:start + length]

        # Prepare data
        data = []
        for course in courses:
            # Get media thumbnail
            media_preview = '<div class="course-thumb-placeholder"><i class="fas fa-graduation-cap"></i></div>'
            try:
                if course.media:
                    media_url = course.media.file_path.url
                    media_preview = f'<img src="{media_url}" class="course-thumb" alt="{course.course_name}">'
            except Exception:
                pass
            
            # Status badge
            status_text = 'Active' if course.status == 1 else 'Inactive'
            status_class = 'status-active' if course.status == 1 else 'status-inactive'
            
            # Qualification levels - Dynamic
            qual_text = course.highest_qualification.qualification_name if course.highest_qualification else 'Unknown'
            
            # Check permissions for edit and delete actions
            has_edit_perm = False
            has_delete_perm = False
            try:
                role_user = request.user.user_roles.first()
                role = role_user.role if role_user else None
                role_name = role.name if role else None
                if role_name == "Admin":
                    has_edit_perm = True
                    has_delete_perm = True
                elif role:
                    from home.models import RoleHasPermissions
                    has_edit_perm = RoleHasPermissions.objects.filter(role=role, permission__name='edit-course').exists()
                    has_delete_perm = RoleHasPermissions.objects.filter(role=role, permission__name='delete-course').exists()
            except Exception:
                pass

            actions_html = f'''<div class="btn-group" role="group">
        <button class="btn btn-info btn-sm mr-1" onclick="viewCourse({course.id})" title="View">
                        <i class="fas fa-eye"></i>
                    </button>'''
            if has_edit_perm or has_delete_perm:
                actions_html += f'''<div class="btn-group" role="group">
            <button id="btnGroupDrop{course.id}" type="button" class="btn btn-secondary btn-sm dropdown-toggle" data-bs-toggle="dropdown" aria-haspopup="true" aria-expanded="false">
                Actions
            </button>
            <div class="dropdown-menu" aria-labelledby="btnGroupDrop{course.id}">'''
                if has_edit_perm:
                    actions_html += f'''<a href="/menu/courses/update/{course.id}/" class="dropdown-item" title="Edit">
                        <i class="fas fa-edit mr-2 text-primary"></i> Edit
                    </a>'''
                if has_edit_perm and has_delete_perm:
                    actions_html += '<div class="dropdown-divider"></div>'
                if has_delete_perm:
                    actions_html += f'''<button class="dropdown-item" style="width:100%; text-align:left; background:none; border:none;" onclick="deleteCourse({course.id}, '{course.course_name}')" title="Delete">
                        <i class="fas fa-trash mr-2 text-danger"></i> <span class="text-danger">Delete</span>
                    </button>'''
                actions_html += '''</div>
        </div>'''
            actions_html += '</div>'

            data.append({
                'id': course.id,
                'preview': media_preview,
                'course_info': f'''<div class="course-info">
                    <div class="course-name">{course.course_name}</div>
                    <div class="course-meta">
                        <span class="code-badge">{course.course_code}</span>
                        <span class="qual-badge">{qual_text}</span>
                        <span class="credit-badge">{course.credit_hours} Credits</span>
                    </div>
                </div>''',
                'status': f'<span class="status-badge {status_class}">{status_text}</span>',
                'created_at': course.created_at.strftime('%Y-%m-%d') if course.created_at else '-',
                'actions': actions_html
            })

        return JsonResponse({
            'draw': draw,
            'recordsTotal': total_records,
            'recordsFiltered': total_records,
            'data': data
        })
    except Exception as e:
        import traceback
        print(f"Error: {str(e)}")
        print(traceback.format_exc())
        return JsonResponse({
            'error': str(e),
            'draw': int(request.GET.get('draw', 1)),
            'recordsTotal': 0,
            'recordsFiltered': 0,
            'data': []
        })

##@login_required
@login_required
def course_create(request):
    """Create new course"""
    if request.method == 'POST':
        form = CourseForm(request.POST)
        if form.is_valid():
            try:
                course = form.save(commit=False)
                course.created_by = request.user
                course.updated_by = request.user
                course.created_at = timezone.now()
                
                # Check for existing course code
                if Courses.objects.filter(course_code=course.course_code).exists():
                    messages.error(request, 'Course code already exists')
                    return render(request, 'admin/courses/form.html', {'form': form})
                
                course.save()
                messages.success(request, 'Course created successfully')
                return redirect('course_list')
            except Exception as e:
                messages.error(request, f'Error creating course: {str(e)}')
        else:
             messages.error(request, 'Please correct the errors below.')
    else:
        form = CourseForm()
    
    return render(request, 'admin/courses/form.html', {'form': form})

##@login_required
def course_get(request, course_id):
    """Get course details"""
    try:
        course = get_object_or_404(Courses, id=course_id)
        
        # Get media info
        media_data = None
        try:
            if course.media:
                media_data = {
                    'id': course.media.id,
                    'url': course.media.file_path.url,
                    'title': course.media.title or course.media.file_name
                }
        except Exception:
            pass
        
        return JsonResponse({
            'success': True,
            'data': {
                'id': course.id,
                'course_name': course.course_name,
                'course_code': course.course_code,
                'highest_qualification': course.highest_qualification_id,
                'credit_hours': str(course.credit_hours),
                'description': course.description or '',
                'browser_title': course.browser_title or '',
                'meta_description': course.meta_description or '',
                'meta_keywords': course.meta_keywords or '',
                'media_id': course.media_id,
                'media': media_data,
                'status': course.status,
                'apply_button_top': course.apply_button_top,
                'apply_button_bottom': course.apply_button_bottom,
                'qualification_name': course.highest_qualification.qualification_name if course.highest_qualification else 'N/A',
                'created_at': course.created_at.strftime('%Y-%m-%d %H:%M') if course.created_at else '-'
            }
        })
    except Exception as e:
        import traceback
        print(traceback.format_exc())
        return JsonResponse({
            'success': False,
            'message': str(e)
        })

@login_required
def course_update(request, course_id):
    """Update course"""
    course = get_object_or_404(Courses, id=course_id)
    old_code = course.course_code
    
    if request.method == 'POST':
        form = CourseForm(request.POST, instance=course)
        if form.is_valid():
            try:
                course = form.save(commit=False)
                course.updated_by = request.user
                
                # Check for existing course code (excluding current)
                if Courses.objects.filter(course_code=course.course_code).exclude(id=course_id).exists():
                    messages.error(request, 'Course code already exists')
                    return render(request, 'admin/courses/form.html', {'form': form, 'course': course})
                
                course.save()

                # Sync any menu items referencing the old course code to the new code
                if old_code and old_code != course.course_code:
                    MenuItems.objects.filter(
                        menu_type='course',
                        url__in=[f"courses/{old_code}", f"/courses/{old_code}"]
                    ).update(url=f"/courses/{course.course_code}")

                messages.success(request, 'Course updated successfully')
                return redirect('course_list')
            except Exception as e:
                messages.error(request, f'Error updating course: {str(e)}')
        else:
             messages.error(request, 'Please correct the errors below.')
    else:
        form = CourseForm(instance=course)
            
    context = {
        'form': form,
        'course': course
    }
    return render(request, 'admin/courses/form.html', context)

##@login_required
@login_required
def course_delete(request, course_id):
    """Delete course"""
    try:
        course = get_object_or_404(Courses, id=course_id)
        course.delete()
        
        return JsonResponse({
            'success': True,
            'message': 'Course deleted successfully'
        })
    except Exception as e:
        import traceback
        print(traceback.format_exc())
        return JsonResponse({
            'success': False,
            'message': str(e)
        })

from django.shortcuts import render, get_object_or_404
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Q
from django.utils import timezone
from datetime import datetime
import json

#@login_required
def student_list_view(request):
    """Render student management page"""
    context = {
        'countries': Countries.objects.all().order_by('name'),
        'languages': Languages.objects.filter(status=True).order_by('language_name'),
        'courses': Courses.objects.filter(status=1).order_by('course_name'),
    }
    return render(request, 'admin/students/list.html', context)

#@login_required
def student_datatable(request):
    """DataTables server-side processing for students"""
    try:
        draw = int(request.GET.get('draw', 1))
        start = int(request.GET.get('start', 0))
        length = int(request.GET.get('length', 10))
        search_value = request.GET.get('search[value]', '')
        
        # Filters
        status_filter = request.GET.get('status', '')
        active_filter = request.GET.get('active', '')
        course_filter = request.GET.get('course', '')
        list_type = request.GET.get('type', 'student') # 'student' or 'applicant'
        payment_status_filter = request.GET.get('payment_status', '')
        
        # Base queryset
        # No 'language' here: it is a required FK, so select_related would INNER JOIN and silently drop
        # students whose language row was deleted, while .count() (no join) still counts them.
        students = Students.objects.select_related('user', 'user__church_admin', 'user__church_admin__church_code', 'user__church_admin__church_code__branches').all()

        # Filter by Type (Student vs Applicant)
        if list_type == 'applicant':
            # Applicants are those with status=False and active=False
            # "Paid" includes a registration fee on an active installment plan (first payment confirmed)
            from home.installments import registration_paid_q
            if payment_status_filter == 'unpaid':
                students = students.filter(status=False, active=False).exclude(registration_paid_q())
            elif payment_status_filter == 'all':
                students = students.filter(status=False, active=False)
            else: # Default or 'paid'
                students = students.filter(status=False, active=False).filter(registration_paid_q())
        else:
            # Students list should show ALL records to allow filtering by Pending/Approved
            # Previously: students = students.filter(approve_date__isnull=False)
            pass
        
        # Apply filters
        # Note: status_filter might be redundant if using type, but keeping it for specific column filtering if needed
        if status_filter:
            students = students.filter(status=status_filter == '1')
        
        if active_filter:
            students = students.filter(active=active_filter == '1')
            
        if course_filter:
            students = students.filter(course_applied=course_filter)
        
        # Search
        if search_value:
            students = students.filter(
                Q(first_name__icontains=search_value) |
                Q(last_name__icontains=search_value) |
                Q(email__icontains=search_value) |
                Q(student_id__icontains=search_value) |
                Q(phone_number__icontains=search_value)
            )
        
        # Newest first unless the user sorted a column
        ordering = datatable_ordering(request, {
            'student_info': 'first_name',
            'email': 'email',
            'status': 'status',
            'created_at': 'created_at',
        })
        students = students.order_by(*ordering)
        
        # Total records
        total_records = Students.objects.count()
        filtered_records = students.count()
        
        # Check for export
        if request.GET.get('export') == 'excel':
            return export_to_excel(
                queryset=students,
                filename="students_list",
                columns=['student_id', 'first_name', 'last_name', 'email', 'phone_number', 'course_applied.course_name', 'status', 'active', 'created_at'],
                headers=['Student ID', 'First Name', 'Last Name', 'Email', 'Phone', 'Course', 'Approved', 'Active', 'Joined Date']
            )

        # Pagination
        students = list(students[start:start + length])

        # Registration fee on an active installment plan (first payment confirmed): shown as "Installment Plan"
        from home.installments import registration_paid_q
        unpaid_ids = [st.id for st in students if not st.is_paid]
        on_plan_ids = set(
            Students.objects.filter(id__in=unpaid_ids).filter(registration_paid_q()).values_list('id', flat=True)
        ) if unpaid_ids else set()

        # Format data
        data = []
        for student in students:
            # Get full name
            full_name = f"{student.first_name or ''} {student.middle_name or ''} {student.last_name or ''}".strip()
            
            # Student info - responsive
            # Photo preview - responsive
            if student.photo:
                preview = f'<img src="/media/{student.photo}" class="student-photo rounded-circle" alt="{full_name}" style="width: 40px; height: 40px; object-fit: cover;">'
            else:
                first_initial = student.first_name[0].upper() if student.first_name else ''
                # last_initial = student.last_name[0].upper() if student.last_name else ''
                # initials = f"{first_initial}{last_initial}"
                # User requested "first letter", sticking to just one can be cleaner for small circles, or keep two if fits.
                # "show the first letter of the page" -> assuming Name.
                preview = f'<div class="student-photo-placeholder rounded-circle d-flex align-items-center justify-content-center bg-primary text-white" style="width: 40px; height: 40px; font-weight: bold;">{first_initial}</div>'

            # Determine status based on list type (Applicant vs Student)
            is_approved = student.status # Default from DB
            if list_type == 'applicant':
                 is_approved = False
            elif list_type == 'student':
                 is_approved = True

            # Check if Church User
            church_badge = ""
            church_meta = ""
            if student.user and student.user.church_admin:
                church_badge = ' <span class="badge bg-primary text-white" style="font-size: 0.65rem; padding: 2px 5px; vertical-align: middle; margin-left: 5px;">Church User</span>'
                
                church_name = student.user.church_admin.name_of_church or "N/A"
                branch_name = "N/A"
                if student.user.church_admin.church_code and student.user.church_admin.church_code.branches:
                    branch_name = student.user.church_admin.church_code.branches.branch_name
                
                church_meta = f'''
                    <div class="student-meta mt-1" style="font-size: 0.75rem; color: #64748b; line-height: 1.3;">
                        <div><i class="fas fa-church"></i> <strong>Church:</strong> {church_name}</div>
                        <div><i class="fas fa-code-branch"></i> <strong>Branch:</strong> {branch_name}</div>
                    </div>
                '''

            info_html = f'''
                <div class="student-info">
                    <div class="student-name">{full_name}{church_badge}</div>
                    <div class="student-meta">
                        <span class="student-badge"><i class="fas fa-id-card"></i> {student.student_id or 'N/A'}</span>
                    </div>
                    {church_meta}
                </div>
            '''
            
            # Payment Badge
            on_plan = student.id in on_plan_ids
            payment_status_class = 'approved' if (student.is_paid or on_plan) else 'inactive'
            payment_status_text = 'Paid' if student.is_paid else ('Installment Plan' if on_plan else 'Unpaid')
            payment_icon = 'credit-card' if student.is_paid else ('calendar-check' if on_plan else 'exclamation-circle')
            
            # Status badges - stacked for mobile
            status_html = f'''
                <div class="status-container" style="display: flex; flex-direction: column; gap: 4px;">
                    <span class="status-badge status-{'approved' if is_approved else 'pending'}">
                        <i class="fas fa-{'check-circle' if is_approved else 'clock'}"></i>
                        {'Approved' if is_approved else 'Pending'}
                    </span>
                    <span class="status-badge status-{'active' if student.active else 'inactive'}">
                        <i class="fas fa-{'power-off' if student.active else 'ban'}"></i>
                        {'Active' if student.active else 'Inactive'}
                    </span>
                    <span class="status-badge status-{payment_status_class}">
                        <i class="fas fa-{payment_icon}"></i>
                        {payment_status_text}
                    </span>
                </div>
            '''
            safe_name=full_name.replace("'", "\\'")
            # Actions - responsive
            # Changed data-toggle to data-bs-toggle for Bootstrap 5
            # Generate detail and edit URLs
            detail_url = reverse('student_detail', kwargs={'student_id': student.id})
            edit_url = reverse('student_edit', kwargs={'student_id': student.id})
            
            actions_html = f'''
                <div class="btn-group" role="group">
                    <a href="{detail_url}" class="btn btn-info btn-sm view-btn mr-1" title="View Details">
                        <i class="fas fa-eye"></i>
                    </a>
                    <div class="btn-group" role="group">
                        <button id="btnGroupDrop{student.id}" type="button" class="btn btn-secondary btn-sm dropdown-toggle" data-bs-toggle="dropdown" aria-haspopup="true" aria-expanded="false">
                            Actions
                        </button>
                        <div class="dropdown-menu" aria-labelledby="btnGroupDrop{student.id}">
                            <a class="dropdown-item" href="{edit_url}">
                                <i class="fas fa-edit mr-2 text-primary"></i> Edit
                            </a>
                            <a class="dropdown-item" href="#" onclick="toggleActive({student.id}, {str(student.active).lower()}); return false;">
                                <i class="fas fa-{'toggle-on' if student.active else 'toggle-off'} mr-2 text-warning"></i> {'Deactivate' if student.active else 'Activate'}
                            </a>
                            <a class="dropdown-item" href="#" onclick="toggleApproval({student.id}, {str(student.status).lower()}); return false;">
                                <i class="fas fa-{'times-circle' if student.status else 'check-circle'} mr-2 text-success"></i> {'Reject' if student.status else 'Approve'}
                            </a>
                            <div class="dropdown-divider"></div>
                            <a class="dropdown-item" href="#" onclick="deleteStudent({student.id}, '{safe_name}'); return false;">
                                <i class="fas fa-trash mr-2 text-danger"></i> <span class="text-danger">Delete</span>
                            </a>
                        </div>
                    </div>
                </div>
            '''
            
            data.append({
            'checkbox': f'<input type="checkbox" name="ids" class="bulk-checkbox" value="{student.id}">',
            'id': student.id,
                'student_id': student.student_id or 'N/A',
                'preview': preview,
                'student_info': info_html,
                'email': student.email or '',
                'status': status_html,
                'created_at': student.created_at.strftime('%Y-%m-%d') if student.created_at else 'N/A',
                'actions': actions_html
            })
        
        return JsonResponse({
            'draw': draw,
            'recordsTotal': total_records,
            'recordsFiltered': filtered_records,
            'data': data
        })
        
    except Exception as e:
        logging.getLogger('error').exception("student_datatable failed (GET %s)", request.GET.urlencode())
        return JsonResponse({
            'error': f"{type(e).__name__}: {e}",
            'draw': request.GET.get('draw', 1),
            'recordsTotal': 0,
            'recordsFiltered': 0,
            'data': []
        })

#@login_required
def student_create(request):
    """Create new student"""
    if request.method == 'POST':
        try:
            # Get form data
            data = request.POST
            
            # Create student
            student = Students.objects.create(
                student_id=data.get('student_id', ''),
                first_name=data.get('first_name'),
                middle_name=data.get('middle_name', ''),
                last_name=data.get('last_name', ''),
                email=data.get('email', ''),
                gender=data.get('gender', ''),
                citizenship=data.get('citizenship') or None,
                phone_code=data.get('phone_code') or None,
                phone_number=data.get('phone_number', ''),
                date_of_birth=data.get('date_of_birth') or None,
                mrital_status=data.get('mrital_status', ''),
                spouse_name=data.get('spouse_name', ''),
                children=data.get('children') or None,
                mailing_address=data.get('mailing_address', ''),
                city=data.get('city', ''),
                state=data.get('state', ''),
                country=data.get('country') or None,
                zip_code=data.get('zip_code', ''),
                timezone=data.get('timezone', 'UTC'),
                highest_education=data.get('highest_education', ''),
                course_applied=data.get('course_applied') or None,
                associate_degree=data.get('associate_degree') or None,
                language_id=data.get('language') or 1,
                starting_year=data.get('starting_year') or None,
                ministerial_status=data.get('ministerial_status', ''),
                church_affiliation=data.get('church_affiliation', ''),
                scholarship_needed=data.get('scholarship_needed', ''),
                currently_employed=data.get('currently_employed', ''),
                income=data.get('income', ''),
                affordable_amount=data.get('affordable_amount', ''),
                message=data.get('message', ''),
                status=data.get('status', '0') == '1',
                active=data.get('active', '0') == '1',
                created_at=timezone.now(),
                updated_at=timezone.now()
            )
            
            return JsonResponse({
                'success': True,
                'message': 'Student created successfully',
                'student_id': student.id
            })
            
        except Exception as e:
            print(f"Create Error: {str(e)}")  # Debug logging
            return JsonResponse({
                'success': False,
                'message': str(e)
            }, status=400)
    
    return JsonResponse({'success': False, 'message': 'Invalid request method'}, status=405)

#@login_required
def student_get(request, student_id):
    """Get student details"""
    from home.installments import registration_on_active_plan
    try:
        # Nullable FKs via select_related (LEFT JOIN): a deleted country/course reads as None instead of raising
        student = Students.objects.select_related('user', 'citizenship', 'country', 'course_applied').get(id=student_id)
        
        # Get language name safely: language_id may point at a deleted language row
        language = Languages.objects.filter(pk=student.language_id).first() if student.language_id else None
        language_name = getattr(language, 'language_name', None) or 'N/A'
        
        data = {
            'id': student.id,
            'student_id': student.student_id,
            'first_name': student.first_name,
            'middle_name': student.middle_name or '',
            'last_name': student.last_name or '',
            'email': student.email or '',
            'gender': student.gender or '',
            'citizenship': student.citizenship.id if student.citizenship else None,
            'citizenship_name': student.citizenship.name if student.citizenship else '',
            'phone_code': student.phone_code,
            'phone_number': student.phone_number or '',
            'date_of_birth': student.date_of_birth.strftime('%Y-%m-%d') if student.date_of_birth else '',
            'mrital_status': student.mrital_status or '',
            'spouse_name': student.spouse_name or '',
            'children': student.children,
            'mailing_address': student.mailing_address or '',
            'city': student.city or '',
            'state': student.state or '',
            'country': student.country.id if student.country else None,
            'country_name': student.country.name if student.country else '',
            'photo': f'/media/{student.photo}' if student.photo else '',
            'zip_code': student.zip_code or '',
            'timezone': student.timezone,
            'highest_education': student.highest_education or '',
            'course_applied': student.course_applied.id if student.course_applied else None,
            'course_applied_name': student.course_applied.course_name if student.course_applied else '',
            'associate_degree': student.associate_degree,
            'language': language.id if language else None,
            'language_name': language_name,
            'starting_year': student.starting_year,
            'ministerial_status': student.ministerial_status or '',
            'church_affiliation': student.church_affiliation or '',
            'scholarship_needed': student.scholarship_needed or '',
            'currently_employed': student.currently_employed or '',
            'income': student.income or '',
            'affordable_amount': student.affordable_amount or '',
            'message': student.message or '',
            'reference_name1': student.reference_name1 or '',
            'reference_email1': student.reference_email1 or '',
            'reference_phone1': student.reference_phone1 or '',
            'reference_name2': student.reference_name2 or '',
            'reference_email2': student.reference_email2 or '',
            'reference_phone2': student.reference_phone2 or '',
            'reference_name3': student.reference_name3 or '',
            'reference_email3': student.reference_email3 or '',
            'reference_phone3': student.reference_phone3 or '',
            'status': 1 if student.status else 0,
            'active': 1 if student.active else 0,
            'is_paid': student.is_paid,
            'on_installment_plan': registration_on_active_plan(student),
            'approve_date': student.approve_date.strftime('%Y-%m-%d %H:%M:%S') if student.approve_date else None,
            'created_at': student.created_at.strftime('%Y-%m-%d %H:%M:%S') if student.created_at else 'N/A',
            'updated_at': student.updated_at.strftime('%Y-%m-%d %H:%M:%S') if student.updated_at else 'N/A',
        }
        
        return JsonResponse({
            'success': True,
            'data': data
        })
        
    except Students.DoesNotExist:
        return JsonResponse({
            'success': False,
            'message': 'Student not found'
        }, status=404)
    except Exception as e:
        print(f"Get Error: {str(e)}")  # Debug logging
        return JsonResponse({
            'success': False,
            'message': str(e)
        }, status=400)


def student_ledger(request, student_id):
    """Ledger & Balance for one student, on its own page."""
    return student_detail(request, student_id, template_name='admin/students/ledger.html')


def student_detail(request, student_id, template_name='admin/students/view.html'):
    """View to show full student details"""
    sync_retest_payments_in_db()
    from django.db.models import Sum
    
    student = get_object_or_404(
        # No 'language': a required FK, so select_related would INNER JOIN and 404 students whose language was deleted
        Students.objects.select_related('course_applied', 'country', 'citizenship'),
        id=student_id
    )
    
    # 1. Subjects
    subjects = StudentsSubjects.objects.filter(
        student=student, 
        deleted_at__isnull=True
    ).select_related('subject')
    
    # 2. Exams & Marks (only display completed/attended exams, excluding missed ones)
    exams = (
        StudentsExams.objects
        .filter(student=student, is_exam_ended=True, deleted_at__isnull=True)
        .exclude(is_exam_started=False, show_on_score=0)
        .select_related('exam', 'subject', 'course')
    )
    
    for se in exams:
        total_obtained = 0
        total_possible = 0
        exam = se.exam
        
        if exam:
            if exam.exam_type == 'objective' or exam.exam_type == 'both':
                # Obtained objective marks
                obj_ans = ObjectiveAnswers.objects.filter(assignment=se)
                for ans in obj_ans:
                    if ans.mark:
                        total_obtained += float(ans.mark)

                # Possible objective marks
                total_possible += float(exam.objective_questions.aggregate(total=Sum('marks'))['total'] or 0)
                
            if exam.exam_type == 'descriptive' or exam.exam_type == 'both':
                # Obtained descriptive marks
                desc_ans = DescriptiveAnswers.objects.filter(assignment=se)
                for ans in desc_ans:
                    if ans.mark:
                        total_obtained += float(ans.mark)
                # Possible descriptive marks
                total_possible += float(exam.descriptive_questions.aggregate(total=Sum('mark'))['total'] or 0)
                
            if exam.exam_type == 'objective' and total_possible == 0:
                total_possible = 50
        
        se.total_obtained = total_obtained
        se.total_possible = total_possible
        if total_possible > 0:
            se.percentage = (total_obtained / total_possible) * 100
        else:
            se.percentage = 0.0

    # 3. Assignments (only display mark given assignments)
    assignments = StudentsAssignment.objects.filter(
        student=student,
        deleted_at__isnull=True,
        total_marks__isnull=False
    ).select_related('assignment')
    
    # 4. Payments/Fees structure (shared single source of truth)
    summary = student.get_financial_summary()
    pending_zelle_payments = [
        p for p in summary['unpaid_payments']
        if p.is_proof_pending
    ]

    from home.installments import registration_on_active_plan
    context = {
        'student': student,
        'registration_on_plan': registration_on_active_plan(student),
        'subjects': summary['subjects'],
        'exams': exams,
        'assignments': assignments,
        'payments': summary['payments'],
        'unpaid_payments': summary['unpaid_payments'],
        'pending_zelle_payments': pending_zelle_payments,
        'offline_method_choices': Payments.ADMIN_OFFLINE_METHOD_CHOICES,
        'outstanding_items': summary['outstanding_items'],
        # Installment-plan payments are adjusted on the plan page, not discounted or topped up here.
        'adjustable_items': [it for it in summary['outstanding_items'] if it.get('code') != 'FEE_PLAN'],
        'discounted_items': summary['discounted_items'],
        'course_fee': summary['course_fee'],
        'subject_fees_total': summary['subject_fees_total'],
        'retest_fees_total': summary['retest_fees_total'],
        'admin_fees_total': summary['admin_fees_total'],
        'other_fees_total': summary['other_fees_total'],
        'total_fee_expected': summary['total_fee_expected'],
        'discount': summary['discount'],
        'total_paid': summary['total_paid'],
        'balance_due': summary['balance_due'],
        'installment_plan_total': summary['installment_plan_total'],
        'covered_payment_ids': summary['covered_payment_ids'],
        'cert_status': student.get_certificate_status(),
    }
    return render(request, template_name, context)


@login_required
@require_http_methods(["POST"])
def admin_upload_student_certificates(request, student_id):
    """Upload remaining/pending certificates for a student directly from the admin detail view."""
    student = get_object_or_404(Students, id=student_id)
    saved_slots, errors = student.save_pending_certificates(request.FILES)

    if saved_slots:
        labels = ", ".join(slot["label"] for slot in saved_slots)
        messages.success(request, f"Successfully uploaded {labels} for {student.get_full_name()}.")
    if errors:
        messages.error(request, " ".join(errors))
    if not saved_slots and not errors:
        messages.warning(request, "Please select at least one pending certificate file to upload.")

    return redirect('student_detail', student_id=student.id)


@login_required
def admin_student_score_card(request, student_id):
    """View to show student scorecard inside admin panel, for PDF generation/printing"""
    from home.models import Students, StudentsExams, StudentsAssignment
    from django.db.models import Sum, Max
    from django.conf import settings
    
    student = get_object_or_404(Students, id=student_id)
    is_church_user = False

    # ---- Process Exams ----
    completed_exams = (
        StudentsExams.objects
        .filter(student=student, is_exam_ended=True, deleted_at__isnull=True)
        .exclude(is_exam_started=False, show_on_score=0)
        .select_related("exam", "exam__subject", "course", "subject", "student", "student__course_applied")
        .order_by('-end_time')
    )

    exam_data = []
    seen_exams = set()
    
    for se in completed_exams:
        exam = se.exam
        if not exam:
            continue
        if exam.id in seen_exams:
            continue
        seen_exams.add(exam.id)
        
        # Calculate Total Marks for this Exam
        total_obj_marks = exam.objective_questions.aggregate(total=Sum('marks'))['total'] or 0
        total_desc_marks = exam.descriptive_questions.aggregate(total=Sum('mark'))['total'] or 0
        total_marks = total_obj_marks + total_desc_marks
        if exam.exam_type == 'objective' and total_marks == 0:
            total_marks = 50
        
        # Calculate the highest score among all attempts for this exam dynamically
        from home.models import ObjectiveAnswers, DescriptiveAnswers
        attempts = StudentsExams.objects.filter(
            student=student,
            exam=exam,
            is_exam_ended=True,
            deleted_at__isnull=True
        )
        highest_score = 0
        for attempt in attempts:
            attempt_obtained = 0
            if exam.exam_type == 'objective' or exam.exam_type == 'both':
                obj_ans = ObjectiveAnswers.objects.filter(assignment=attempt)
                for ans in obj_ans:
                    if ans.mark:
                        attempt_obtained += float(ans.mark)
            if exam.exam_type == 'descriptive' or exam.exam_type == 'both':
                desc_ans = DescriptiveAnswers.objects.filter(assignment=attempt)
                for ans in desc_ans:
                    if ans.mark:
                        attempt_obtained += float(ans.mark)
            if attempt_obtained > highest_score:
                highest_score = attempt_obtained
                
        obtained_marks = highest_score
        
        # Check if exam has descriptive questions and whether they have been graded
        has_descriptive = exam.descriptive_questions.exists() or (total_desc_marks > 0)
        descriptive_graded = False
        if has_descriptive:
            descriptive_graded = DescriptiveAnswers.objects.filter(assignment=se, updated_at__isnull=False).exists()

        # Calculate Percentage
        percentage = (obtained_marks / float(total_marks) * 100) if total_marks > 0 else 0
        
        # Determine Grade
        if has_descriptive and not descriptive_graded:
            grade = "Submitted for Result"
        elif percentage >= 90: grade = "A+"
        elif percentage >= 80: grade = "A"
        elif percentage >= 70: grade = "B"
        elif percentage >= 60: grade = "C"
        elif percentage >= 50: grade = "D"
        else: grade = "F"

        # Check for the latest active retest attempt (not completed)
        latest_retest = StudentsExams.objects.filter(
            student=student,
            exam=exam,
            is_retest=True,
            is_exam_ended=False,
            deleted_at__isnull=True
        ).order_by('-created_at').first()
        
        retest_status = latest_retest.retest_status if latest_retest else 'none'
        retest_fee = latest_retest.retest_fee if latest_retest else None
        retest_paid = latest_retest.retest_paid if latest_retest else False
        retest_id = latest_retest.id if latest_retest else se.id

        # Determine Course Name & Subject Name
        course_name = se.course.course_name if se.course else (student.course_applied.course_name if student.course_applied else "-")
        subject_name = se.subject.subject_name if se.subject else (exam.subject.subject_name if (exam and exam.subject) else "-")

        exam_data.append({
            "id": retest_id,
            "code": exam.code,
            "exam_name": exam.exam_name,
            "course_name": course_name,
            "subject_name": subject_name,
            "total_score": round(total_marks),
            "score": round(obtained_marks),
            "percentage": round(percentage, 2),
            "grade": grade,
            "retest_status": retest_status,
            "retest_fee": str(retest_fee) if retest_fee else None,
            "retest_paid": retest_paid,
        })

    # ---- Process Assignments ----
    student_assignments = (
        StudentsAssignment.objects
        .filter(student=student, submitted_on__isnull=False, total_marks__isnull=False, deleted_at__isnull=True)
        .order_by('-submitted_on')
        .select_related("assignment", "assignment__subject", "student", "student__course_applied")
    )
    
    assignment_data = []

    for sa in student_assignments:
        assignment = sa.assignment
        total = assignment.total_score or 0
        obtained = sa.total_marks or 0
        
        percentage = (obtained / total * 100) if total > 0 else 0
        
        if percentage >= 90: grade = "A+"
        elif percentage >= 80: grade = "A"
        elif percentage >= 70: grade = "B"
        elif percentage >= 60: grade = "C"
        elif percentage >= 50: grade = "D"
        else: grade = "F"
        
        course_name = sa.student.course_applied.course_name if (sa.student and sa.student.course_applied) else "-"
        subject_name = assignment.subject.subject_name if (assignment and assignment.subject) else "-"

        assignment_data.append({
            "code": assignment.code,
            "assignment_name": assignment.assignment_name,
            "course_name": course_name,
            "subject_name": subject_name,
            "total_score": total,
            "score": obtained,
            "percentage": round(percentage, 2),
            "grade": grade
        })

    # ---- Final Score Calculation ----
    total_exam_max = sum(item['total_score'] for item in exam_data)
    total_exam_obtained = sum(item['score'] for item in exam_data)
    exam_percentage = (total_exam_obtained / total_exam_max * 100) if total_exam_max > 0 else 0
    
    if exam_percentage >= 90: exam_grade = "A+"
    elif exam_percentage >= 80: exam_grade = "A"
    elif exam_percentage >= 70: exam_grade = "B"
    elif exam_percentage >= 60: exam_grade = "C"
    elif exam_percentage >= 50: exam_grade = "D"
    else: exam_grade = "F"

    total_assign_max = sum(item['total_score'] for item in assignment_data)
    total_assign_obtained = sum(item['score'] for item in assignment_data)
    assign_percentage = (total_assign_obtained / total_assign_max * 100) if total_assign_max > 0 else 0

    if assign_percentage >= 90: assign_grade = "A+"
    elif assign_percentage >= 80: assign_grade = "A"
    elif assign_percentage >= 70: assign_grade = "B"
    elif assign_percentage >= 60: assign_grade = "C"
    elif assign_percentage >= 50: assign_grade = "D"
    else: assign_grade = "F"

    grand_total_max = total_exam_max + total_assign_max
    grand_total_obtained = total_exam_obtained + total_assign_obtained
    grand_percentage = (grand_total_obtained / grand_total_max * 100) if grand_total_max > 0 else 0
    
    if grand_percentage >= 90: grand_grade = "A+"
    elif grand_percentage >= 80: grand_grade = "A"
    elif grand_percentage >= 70: grand_grade = "B"
    elif grand_percentage >= 60: grand_grade = "C"
    elif grand_percentage >= 50: grand_grade = "D"
    else: grand_grade = "F"

    common_timezones = [
        'UTC',
        'Asia/Kolkata',
        'Asia/Dubai',
        'Asia/Singapore',
        'Europe/London',
        'America/New_York',
        'America/Chicago',
        'America/Denver',
        'America/Los_Angeles',
        'Africa/Nairobi',
        'Australia/Sydney'
    ]

    context = {
        "student": student,
        "student_exams": exam_data,
        "assignment_mark": assignment_data,
        "timezones": common_timezones,
        "is_church_user": is_church_user,
        "PAYPAL_CLIENT_ID": settings.PAYPAL_CLIENT_ID,
        "is_admin_view": True,
        "role": "student",
        
        # Summary Data
        "exam_summary": {
            "total": round(total_exam_max),
            "score": round(total_exam_obtained),
            "percentage": round(exam_percentage, 2),
            "grade": exam_grade
        },
        "assignment_summary": {
            "total": round(total_assign_max),
            "score": round(total_assign_obtained),
            "percentage": round(assign_percentage, 2),
            "grade": assign_grade
        },
        "grand_summary": {
            "total": round(grand_total_max),
            "score": round(grand_total_obtained),
            "percentage": round(grand_percentage, 2),
            "grade": grand_grade
        }
    }
    return render(request, "student/score_card.html", context)


def _finalize_manual_payment_paid(payment, note=None, method=None):
    """Mark a single payment record paid, sync linked exam/student/church statuses, and send notifications."""
    from home.logging_utils import log_payment_event
    payment.is_paid = True
    if method:
        payment.payment_method = method
    if note:
        payment.message = f"{payment.message or ''} | Manually marked paid: {note}".strip(' | ')
    payment.save()
    log_payment_event(
        "ADMIN_PAYMENT_MARKED_PAID",
        payment_id=payment.id,
        student_id=payment.student_id,
        church_admin_id=payment.church_admin_id,
        code=payment.code or "N/A",
        amount=str(payment.amount),
        note=note or "",
    )

    # If this was a retest payment, update the exam record as well
    if payment.code and payment.code.startswith("RETEST-"):
        try:
            exam_id = int(payment.code.split("-")[1])
            from home.models import StudentsExams
            student_exam = StudentsExams.objects.get(id=exam_id)
            student_exam.retest_paid = True
            student_exam.is_approved = True
            student_exam.retest_status = 'approved'
            student_exam.save()

            subject = "Retest Exam Request Approved"
            message = (
                f"Hello {student_exam.student.first_name},\n\n"
                f"Your payment for the retest fee has been received/marked, and your retest request for the exam "
                f"'{student_exam.exam.exam_name}' has been approved.\n\n"
                f"You can now take the exam at the scheduled time.\n\nBest regards,\nTrinity Theological Seminary"
            )
            from django.core.mail import send_mail
            from django.conf import settings
            send_mail(
                subject,
                message,
                settings.DEFAULT_FROM_EMAIL,
                [student_exam.student.email],
                fail_silently=True
            )
        except Exception as e:
            logger.error(f"Error updating student exam for retest payment mark paid: {e}")

    # If this was a general/registration payment, also update student status
    elif not payment.subjects_id and payment.student and payment.code not in ('ADMIN_FEE', 'STUDENT_PAY', 'FEE_PLAN'):
        student = payment.student
        if not student.is_paid:
            student.is_paid = True
            student.save()

    # If this was a church admin payment, update church admin status
    if payment.church_admin:
        try:
            ca = payment.church_admin
            ca.is_paid = True
            ca.save()
        except Exception as e:
            logger.error(f"Error activating church admin on payment mark paid: {e}")

    try:
        send_payment_receipt_email(payment, student=payment.student, church_admin=payment.church_admin)
        notify_admin_payment(payment, payment_status="Manually Marked Paid by Admin")
    except Exception as e:
        logger.error(f"Error sending manual mark payment paid notifications for payment {payment.id}: {e}")


@login_required
@require_POST
def manual_mark_paid(request, student_id):
    student = get_object_or_404(Students, id=student_id)
    from home.models import Payments
    payment_note = (request.POST.get('payment_note') or '').strip() or 'Manual payment marking'
    payment_method = (request.POST.get('payment_method') or '').strip()
    if payment_method not in dict(Payments.ADMIN_OFFLINE_METHOD_CHOICES):
        payment_method = None
    selected_items = request.POST.getlist('payment_items')
    if not selected_items and request.POST.get('payment_item'):
        selected_items = [request.POST.get('payment_item')]

    if selected_items:
        marked_count = 0
        seen_ids = set()
        for item_key in selected_items:
            p = _resolve_or_create_outstanding_payment(student, item_key)
            if p and p.id not in seen_ids:
                seen_ids.add(p.id)
                _finalize_manual_payment_paid(p, note=payment_note, method=payment_method)
                marked_count += 1

        if marked_count == 0:
            messages.error(request, "No valid unpaid payment items were found for the selection.")
            return redirect('student_ledger', student_id=student_id)

        post_summary = student.get_financial_summary()
        if not student.is_paid and post_summary["balance_due"] <= 0 and not post_summary["outstanding_items"]:
            student.is_paid = True
            student.save()

        messages.success(request, f"Marked {marked_count} selected payment item(s) as PAID successfully.")
        return redirect('student_ledger', student_id=student_id)

    # Fallback: mark registration paid when no specific items were selected (e.g., $0 course or legacy flow)
    student.is_paid = True
    student.save()

    payment = (
        Payments.objects.filter(student=student, is_paid=False, subjects_id__isnull=True, deleted_at__isnull=True)
        .exclude(code__in=['ADMIN_FEE', 'STUDENT_PAY', 'FEE_PLAN'])
        .exclude(code__startswith='RETEST-')
        .first()
    )
    if not payment:
        course_fee = student.course_applied.fees if (student.course_applied and student.course_applied.fees) else 0.00
        payment = Payments.objects.create(
            name=f"{student.first_name} {student.last_name or ''}".strip(),
            email=student.email,
            phone=student.phone_number,
            person_group="student",
            amount=course_fee,
            is_paid=True,
            student=student,
            message=payment_note
        )
        _finalize_manual_payment_paid(payment, method=payment_method)
    else:
        _finalize_manual_payment_paid(payment, note=payment_note, method=payment_method)

    messages.success(request, "Student registration marked as PAID successfully.")
    return redirect('student_ledger', student_id=student_id)


@login_required
@require_POST
def manual_mark_payment_paid(request, payment_id):
    from home.models import Payments
    payment = get_object_or_404(Payments, id=payment_id)
    _finalize_manual_payment_paid(payment)

    messages.success(request, "Transaction marked as PAID successfully.")
    if payment.student:
        return redirect('student_ledger', student_id=payment.student.id)
    return redirect('payments_view', id=payment.id)


def _resolve_or_create_outstanding_payment(student, item_key):
    """Resolve an outstanding item key (payment:<id>, course_reg, subject:<id>) to an unpaid Payments row."""
    return student.resolve_or_create_outstanding_payment(item_key)


@login_required
@require_POST
def manual_apply_discount(request, student_id):
    from decimal import Decimal, InvalidOperation
    student = get_object_or_404(Students, id=student_id)
    discount_amount_raw = (request.POST.get('discount_amount') or '').strip()
    discount_percent_raw = (request.POST.get('discount_percent') or '').strip()
    discount_reason = (request.POST.get('discount_reason') or '').strip()
    selected_items = request.POST.getlist('payment_items')
    if not selected_items and request.POST.get('payment_item'):
        selected_items = [request.POST.get('payment_item')]

    if not discount_reason:
        messages.error(request, "Please provide a reason for the discount.")
        return redirect('student_ledger', student_id=student_id)

    if not selected_items:
        messages.error(request, "Please select at least one outstanding payment item to apply the discount.")
        return redirect('student_ledger', student_id=student_id)

    discount_amount = None
    discount_percent = None
    try:
        if discount_amount_raw:
            discount_amount = Decimal(discount_amount_raw).quantize(Decimal('0.01'))
            if discount_amount <= 0:
                messages.error(request, "Discount amount must be greater than zero.")
                return redirect('student_ledger', student_id=student_id)
        elif discount_percent_raw:
            discount_percent = Decimal(discount_percent_raw)
            if discount_percent <= 0 or discount_percent > 100:
                messages.error(request, "Discount percentage must be between 0 and 100.")
                return redirect('student_ledger', student_id=student_id)
        else:
            messages.error(request, "Please enter either a discount amount or percentage.")
            return redirect('student_ledger', student_id=student_id)
    except (InvalidOperation, ValueError):
        messages.error(request, "Please enter a valid numeric discount value.")
        return redirect('student_ledger', student_id=student_id)

    target_payments = []
    seen_ids = set()
    for item_key in selected_items:
        p = _resolve_or_create_outstanding_payment(student, item_key)
        if p and p.id not in seen_ids and float(p.amount or 0) > 0:
            seen_ids.add(p.id)
            target_payments.append(p)

    if not target_payments:
        messages.error(request, "No valid unpaid payment items were found for the selection.")
        return redirect('student_ledger', student_id=student_id)

    remaining_fixed = discount_amount
    total_discounted = Decimal('0.00')
    updated_count = 0

    for payment in target_payments:
        curr_amount = Decimal(str(round(float(payment.amount or 0), 2)))
        if curr_amount <= 0:
            continue

        if discount_amount is not None:
            if remaining_fixed <= 0:
                break
            item_disc = min(curr_amount, remaining_fixed)
            remaining_fixed -= item_disc
            discount_detail = f"${item_disc:.2f}"
        else:
            item_disc = (curr_amount * (discount_percent / Decimal('100'))).quantize(Decimal('0.01'))
            item_disc = min(curr_amount, item_disc)
            discount_detail = f"{discount_percent}% (${item_disc:.2f})"

        if item_disc <= 0:
            continue

        true_original = Decimal(str(round(student.get_payment_original_amount(payment), 2)))
        new_amount = max(Decimal('0.00'), curr_amount - item_disc)
        payment.amount = new_amount

        existing_msg = (payment.message or '').strip()
        if "Discount applied:" in existing_msg and "Original:" in existing_msg:
            note = f"Discount applied: {discount_detail} (Reason: {discount_reason})"
        else:
            note = f"Discount applied: {discount_detail} (Original: ${true_original:.2f}, Reason: {discount_reason})"
        payment.message = f"{existing_msg} | {note}".strip(' | ')
        payment.save()

        total_discounted += item_disc
        updated_count += 1

    if updated_count == 0:
        messages.error(request, "Could not apply discount to the selected payment items.")
        return redirect('student_ledger', student_id=student_id)

    from home.logging_utils import log_payment_event
    log_payment_event(
        "ADMIN_DISCOUNT_APPLIED",
        admin_user=getattr(request.user, "email", request.user.id),
        student_id=student.id,
        payment_ids=[p.id for p in target_payments],
        total_discounted=f"{total_discounted:.2f}",
        reason=discount_reason,
    )
    messages.success(
        request,
        f"Discount of ${total_discounted:.2f} applied across {updated_count} item(s). Reason: {discount_reason}",
    )
    return redirect('student_ledger', student_id=student_id)


@login_required
@require_POST
def manual_revert_discount(request, student_id, payment_id):
    """Revert previously applied discount(s) on an unpaid payment record."""
    from decimal import Decimal
    from home.logging_utils import log_payment_event
    from home.models import Payments

    student = get_object_or_404(Students, id=student_id)
    payment = get_object_or_404(Payments, id=payment_id, student=student, deleted_at__isnull=True)

    if payment.is_paid:
        messages.error(request, "Cannot revert discount on an already paid transaction.")
        return redirect('student_ledger', student_id=student_id)

    msg = payment.message or ""
    if "Discount applied:" not in msg:
        messages.info(request, "No active discount found on this payment item.")
        return redirect('student_ledger', student_id=student_id)

    original_amount = Decimal(str(round(student.get_payment_original_amount(payment), 2)))
    current_amount = Decimal(str(round(float(payment.amount or 0), 2)))
    reverted_discount = max(Decimal('0.00'), original_amount - current_amount)

    cleaned_parts = [
        part.strip()
        for part in msg.split(" | ")
        if part.strip() and not part.strip().startswith("Discount applied:")
    ]
    payment.amount = original_amount
    payment.message = " | ".join(cleaned_parts)
    payment.save()

    log_payment_event(
        "ADMIN_DISCOUNT_REVERTED",
        admin_user=getattr(request.user, "email", request.user.id),
        student_id=student.id,
        payment_id=payment.id,
        reverted_discount=f"{reverted_discount:.2f}",
        restored_amount=f"{original_amount:.2f}",
    )

    messages.success(
        request,
        f"Discount of ${reverted_discount:.2f} reverted. Payable amount restored to ${original_amount:.2f}.",
    )
    return redirect('student_ledger', student_id=student_id)


@login_required
@require_POST
def manual_delete_payment(request, student_id, payment_id):
    """Soft-delete an unpaid payment transaction from the student's ledger."""
    from home.logging_utils import log_payment_event
    from home.models import Payments, StudentsExams

    student = get_object_or_404(Students, id=student_id)
    payment = get_object_or_404(Payments, id=payment_id, student=student, deleted_at__isnull=True)

    if payment.is_paid:
        log_payment_event(
            "ADMIN_PAYMENT_DELETE_REJECTED",
            level="ERROR",
            admin_user=getattr(request.user, "email", request.user.id),
            student_id=student.id,
            payment_id=payment.id,
            reason="Already paid",
        )
        messages.error(request, "Paid transactions cannot be deleted. Only unpaid amounts can be deleted.")
        return redirect('student_ledger', student_id=student_id)

    deleted_amount = str(payment.amount or "0.00")
    deleted_code = payment.code or "N/A"

    payment.deleted_at = timezone.now()
    payment.save()

    # If deleting an unpaid retest fee, clear retest_fee so sync_retest_payments_in_db does not recreate it
    if payment.code and payment.code.startswith("RETEST-"):
        try:
            exam_id = int(payment.code.split("-", 1)[1])
            StudentsExams.objects.filter(id=exam_id, student=student, is_retest=True, retest_paid=False).update(retest_fee=0)
        except Exception as retest_err:
            log_payment_event("ADMIN_RETEST_DELETE_SYNC_ERROR", level="ERROR", exc_info=True, payment_id=payment.id, error=str(retest_err))

    log_payment_event(
        "ADMIN_PAYMENT_DELETED",
        admin_user=getattr(request.user, "email", request.user.id),
        student_id=student.id,
        payment_id=payment.id,
        code=deleted_code,
        amount=deleted_amount,
    )
    messages.success(request, f"Unpaid transaction (#{payment.id}, ${float(deleted_amount):.2f}) deleted successfully.")
    return redirect('student_ledger', student_id=student_id)


@require_http_methods(["POST"])
def student_approve_action(request, student_id):
    try:
        student = get_object_or_404(Students, id=student_id)
        student.status = True
        student.active = True
        student.approve_date = timezone.now()
        
        # ----------------START APPROVAL LOGIC----------------
        # Check for linked User
        user = student.user
        password = 'password123' # Default password for new approvals

        if not user:
            # FALLBACK: Create user if it doesn't exist (Legacy compatibility)
            if student.email:
                existing_user = Users.objects.filter(email=student.email).first()
                if existing_user:
                    user = existing_user
                    student.user = user
                else:
                    # Create new user
                    user = Users()
                    user.name = f"{student.first_name} {student.last_name if student.last_name else ''}".strip()
                    user.email = student.email
                    user.username = student.email
                    user.created_at = timezone.now()
                    user.save()
                    
                    student_role = Roles.objects.filter(name__iexact='Student').first()
                    if student_role:
                        RoleUsers.objects.create(user=user, role=student_role)
                    student.user = user
        
        # Activate User and Set Password
        if user:
            user.is_active = True
            user.set_password(password)
            user.updated_at = timezone.now()
            user.save()

            # Ensure proper Role is assigned
            try:
                if not RoleUsers.objects.filter(user=user).exists():
                    role_name = 'Church User' if user.church_admin else 'Student'
                    role_obj = Roles.objects.filter(name__iexact=role_name).first()
                    if not role_obj and role_name == 'Church User':
                        role_obj = Roles.objects.filter(name__iexact='Student').first()
                    if role_obj:
                        RoleUsers.objects.create(user=user, role=role_obj)
            except Exception as role_err:
                print(f"Failed to assign role on superadmin approval: {role_err}")

            # Send Beautiful Themed Approval Email with Credentials
            try:
                send_student_approval_email(student, temp_password=password, approved_by="Administration")
            except Exception as e:
                logger.error(f"Student approval email sending failed: {str(e)}")

            # Notify Super Admin (admin@mytts.org)
            try:
                notify_admin_student_approved(
                    student,
                    approved_by="Super Admin",
                    is_church_user=bool(user.church_admin),
                )
            except Exception as admin_err:
                logger.error(f"Failed to send admin student approval notification: {str(admin_err)}")

            # Notify Corresponding Church Admin if applicable
            if user.church_admin and user.church_admin.student and user.church_admin.student.email:
                try:
                    ca_email = user.church_admin.student.email
                    ca_subject = f"Church User Approved - {student.first_name} {student.last_name}"
                    ca_message = f"""Hello {user.church_admin.student.first_name},

The registration for {student.first_name} {student.last_name} ({user.email}) under your church code has been approved by the Administration.

Best regards,
Trinity Theological Seminary"""
                    send_mail(ca_subject, ca_message, settings.DEFAULT_FROM_EMAIL, [ca_email], fail_silently=True)
                except Exception as ca_err:
                    logger.error(f"Failed to send church admin approval notification: {str(ca_err)}")
        else:
            print(f"Warning: No user linked or created for student {student.id}")
        # ----------------END APPROVAL LOGIC----------------

        student.save()
        messages.success(request, f"Student {student.first_name} has been approved and activated. Credentials sent to email.")
    except Exception as e:
         messages.error(request, f"Error during approval: {str(e)}")
         
    return redirect('student_detail', student_id=student.id)

@require_http_methods(["POST"])
def student_disapprove_action(request, student_id):
    student = get_object_or_404(Students, id=student_id)
    student.status = False
    student.save()
    messages.warning(request, f"Student {student.first_name} approval revoked.")
    return redirect('student_detail', student_id=student.id)

@require_http_methods(["POST"])
def student_activate_action(request, student_id):
    student = get_object_or_404(Students, id=student_id)
    student.active = True
    student.save()
    messages.success(request, f"Student {student.first_name} activated.")
    return redirect('student_detail', student_id=student.id)

@require_http_methods(["POST"])
def student_deactivate_action(request, student_id):
    student = get_object_or_404(Students, id=student_id)
    student.active = False
    student.save()
    messages.warning(request, f"Student {student.first_name} deactivated.")
    return redirect('student_detail', student_id=student.id)

#@login_required
def student_update(request, student_id):
    """Update student"""
    if request.method == 'POST':
        try:
            student = Students.objects.get(id=student_id)
            data = request.POST
            
            # Update fields
            student.student_id = data.get('student_id', student.student_id)
            student.first_name = data.get('first_name', student.first_name)
            student.middle_name = data.get('middle_name', '')
            student.last_name = data.get('last_name', '')
            student.email = data.get('email', '')
            student.gender = data.get('gender', '')
            student.citizenship_id = data.get('citizenship') or None
            student.phone_code = data.get('phone_code') or None
            student.phone_number = data.get('phone_number', '')
            student.date_of_birth = data.get('date_of_birth') or None
            student.mrital_status = data.get('mrital_status', '')
            student.spouse_name = data.get('spouse_name', '')
            student.children = data.get('children') or None
            student.mailing_address = data.get('mailing_address', '')
            student.city = data.get('city', '')
            student.state = data.get('state', '')
            student.country_id = data.get('country') or None
            student.zip_code = data.get('zip_code', '')
            student.timezone = data.get('timezone', 'UTC')
            student.highest_education = data.get('highest_education', '')
            student.course_applied_id = data.get('course_applied') or None
            student.associate_degree = data.get('associate_degree') or None
            student.language_id = data.get('language') or student.language_id
            student.starting_year = data.get('starting_year') or None
            student.ministerial_status = data.get('ministerial_status', '')
            student.church_affiliation = data.get('church_affiliation', '')
            student.scholarship_needed = data.get('scholarship_needed', '')
            student.currently_employed = data.get('currently_employed', '')
            student.income = data.get('income', '')
            student.affordable_amount = data.get('affordable_amount', '')
            student.message = data.get('message', '')
            # Handle Approval Status and Date
            new_status = data.get('status', '0') == '1'
            if new_status and not student.status: # transitioning to approved
                if not student.approve_date:
                    student.approve_date = timezone.now()
            
            student.status = new_status
            student.active = data.get('active', '0') == '1'
            student.updated_at = timezone.now()
            
            student.save()
            
            return JsonResponse({
                'success': True,
                'message': 'Student updated successfully'
            })
            
        except Students.DoesNotExist:
            return JsonResponse({
                'success': False,
                'message': 'Student not found'
            }, status=404)
        except Exception as e:
            print(f"Update Error: {str(e)}")  # Debug logging
            return JsonResponse({
                'success': False,
                'message': str(e)
            }, status=400)
    
    return JsonResponse({'success': False, 'message': 'Invalid request method'}, status=405)


@login_required
def student_edit_view(request, student_id):
    """View to edit all details of a student on a separate page"""
    student = get_object_or_404(Students, id=student_id)
    
    if request.method == 'POST':
        try:
            # Update text fields
            student.student_id = request.POST.get('student_id', student.student_id)
            student.first_name = request.POST.get('first_name', '')
            student.middle_name = request.POST.get('middle_name', '')
            student.last_name = request.POST.get('last_name', '')
            student.email = request.POST.get('email', '')
            student.gender = request.POST.get('gender', '')
            
            # Date of Birth
            dob = request.POST.get('date_of_birth')
            student.date_of_birth = dob if dob else None
            
            student.phone_code = request.POST.get('phone_code') or None
            student.phone_number = request.POST.get('phone_number', '')
            student.mrital_status = request.POST.get('mrital_status', '')
            student.spouse_name = request.POST.get('spouse_name', '')
            
            children = request.POST.get('children')
            student.children = int(children) if children else None
            
            # Address
            student.mailing_address = request.POST.get('mailing_address', '')
            student.city = request.POST.get('city', '')
            student.state = request.POST.get('state', '')
            student.zip_code = request.POST.get('zip_code', '')
            
            country_id = request.POST.get('country')
            student.country_id = int(country_id) if country_id else None
            
            citizenship_id = request.POST.get('citizenship')
            student.citizenship_id = int(citizenship_id) if citizenship_id else None
            
            student.timezone = request.POST.get('timezone', 'UTC')
            
            # Academic
            course_applied_id = request.POST.get('course_applied')
            student.course_applied_id = int(course_applied_id) if course_applied_id else None
            
            language_id = request.POST.get('language')
            student.language_id = int(language_id) if language_id else None
            
            student.highest_education = request.POST.get('highest_education', '')
            
            starting_year = request.POST.get('starting_year')
            student.starting_year = int(starting_year) if starting_year else None
            
            student.ministerial_status = request.POST.get('ministerial_status', '')
            student.church_affiliation = request.POST.get('church_affiliation', '')
            
            associate_degree = request.POST.get('associate_degree')
            student.associate_degree = int(associate_degree) if associate_degree else None
            
            # Financial
            student.currently_employed = request.POST.get('currently_employed', '')
            student.scholarship_needed = request.POST.get('scholarship_needed', '')
            student.income = request.POST.get('income', '')
            student.affordable_amount = request.POST.get('affordable_amount', '')
            student.message = request.POST.get('message', '')
            
            # References
            student.reference_name1 = request.POST.get('reference_name1', '')
            student.reference_email1 = request.POST.get('reference_email1', '')
            student.reference_phone1 = request.POST.get('reference_phone1', '')
            student.reference_name2 = request.POST.get('reference_name2', '')
            student.reference_email2 = request.POST.get('reference_email2', '')
            student.reference_phone2 = request.POST.get('reference_phone2', '')
            student.reference_name3 = request.POST.get('reference_name3', '')
            student.reference_email3 = request.POST.get('reference_email3', '')
            student.reference_phone3 = request.POST.get('reference_phone3', '')
            
            # Status toggles
            new_status = request.POST.get('status') == '1'
            if new_status and not student.status: # transitioning to approved
                if not student.approve_date:
                    student.approve_date = timezone.now()
            student.status = new_status
            student.active = request.POST.get('active') == '1'
            student.is_paid = request.POST.get('is_paid') == '1'
            
            # Photo - handle clear or upload
            if request.POST.get('clear_photo') == '1':
                student.photo = None
            else:
                profile_pic = request.FILES.get('photo')
                if profile_pic:
                    from django.utils.crypto import get_random_string
                    from django.core.files.storage import default_storage
                    file_path = f"uploads/students/{get_random_string(8)}_{profile_pic.name}"
                    if student.photo and default_storage.exists(student.photo):
                        try:
                            default_storage.delete(student.photo)
                        except Exception:
                            pass
                    saved_path = default_storage.save(file_path, profile_pic)
                    student.photo = saved_path
                    
            # Certificates - handle clear or upload
            for i in range(1, 6):
                cert_field = f"certificate{i}"
                if request.POST.get(f'clear_{cert_field}') == '1':
                    setattr(student, cert_field, None)
                else:
                    cert_file = request.FILES.get(cert_field)
                    if cert_file:
                        setattr(student, cert_field, cert_file)
                        
            student.updated_at = timezone.now()
            student.save()
            
            from django.contrib import messages
            messages.success(request, f"Student {student.first_name} details updated successfully.")
            return redirect('student_detail', student_id=student.id)
            
        except Exception as e:
            import traceback
            print(traceback.format_exc())
            from django.contrib import messages
            messages.error(request, f"Error updating student: {str(e)}")
            
    context = {
        'student': student,
        'countries': Countries.objects.all().order_by('name'),
        'languages': Languages.objects.filter(status=True).order_by('language_name'),
        'courses': Courses.objects.filter(status=1).order_by('course_name'),
    }
    return render(request, 'admin/students/edit.html', context)


#@login_required
def student_delete(request, student_id):
    """Delete student"""
    if request.method == 'POST':
        try:
            student = Students.objects.get(id=student_id)
            student.delete()
            
            return JsonResponse({
                'success': True,
                'message': 'Student deleted successfully'
            })
            
        except Students.DoesNotExist:
            return JsonResponse({
                'success': False,
                'message': 'Student not found'
            }, status=404)
        except Exception as e:
            print(f"Delete Error: {str(e)}")  # Debug logging
            return JsonResponse({
                'success': False,
                'message': str(e)
            }, status=400)
    
    return JsonResponse({'success': False, 'message': 'Invalid request method'}, status=405)

#@login_required
def student_toggle_active(request, student_id):
    """Toggle student active status"""
    if request.method == 'POST':
        try:
            student = Students.objects.get(id=student_id)
            student.active = not student.active
            student.updated_at = timezone.now()
            student.save()
            
            return JsonResponse({
                'success': True,
                'message': f"Student {'activated' if student.active else 'deactivated'} successfully",
                'active': student.active
            })
            
        except Students.DoesNotExist:
            return JsonResponse({
                'success': False,
                'message': 'Student not found'
            }, status=404)
        except Exception as e:
            print(f"Toggle Active Error: {str(e)}")  # Debug logging
            return JsonResponse({
                'success': False,
                'message': str(e)
            }, status=400)
    
    return JsonResponse({'success': False, 'message': 'Invalid request method'}, status=405)

@login_required
def student_toggle_approval(request, student_id):
    """Toggle student approval status"""
    if request.method == 'POST':
        try:
            student = Students.objects.get(id=student_id)
            student.status = not student.status
            
            # Set approve_date when approving
            if student.status:
                student.approve_date = timezone.now()
                student.active = True # Also set active status to True
                
                # Check for linked User
                user = student.user
                password = 'password123' # Default password for new approvals

                if not user:
                    # FALLBACK: Create user if it doesn't exist (Legacy compatibility)
                    if student.email:
                        existing_user = Users.objects.filter(email=student.email).first()
                        if existing_user:
                            user = existing_user
                            student.user = user
                        else:
                            # Create new user
                            user = Users()
                            user.name = f"{student.first_name} {student.last_name if student.last_name else ''}".strip()
                            user.email = student.email
                            user.username = student.email
                            user.created_at = timezone.now()
                            user.save()
                            
                            student_role = Roles.objects.filter(name__iexact='student').first()
                            if student_role:
                                RoleUsers.objects.create(user=user, role=student_role)
                            student.user = user
                
                # Activate User and Set Password
                if user:
                    user.is_active = True
                    user.set_password(password)
                    user.updated_at = timezone.now()
                    user.save()

                    # Ensure proper Role is assigned
                    try:
                        if not RoleUsers.objects.filter(user=user).exists():
                            role_name = 'Church User' if user.church_admin else 'Student'
                            role_obj = Roles.objects.filter(name__iexact=role_name).first()
                            if not role_obj and role_name == 'Church User':
                                role_obj = Roles.objects.filter(name__iexact='Student').first()
                            if role_obj:
                                RoleUsers.objects.create(user=user, role=role_obj)
                    except Exception as role_err:
                        print(f"Failed to assign role on toggle approval: {role_err}")

                    # Send Beautiful Themed Approval Email with Credentials
                    try:
                        send_student_approval_email(student, temp_password=password, approved_by="Super Admin")
                    except Exception as e:
                        logger.error(f"Student approval email sending failed: {str(e)}")

                    # Notify Super Admin (admin@mytts.org)
                    try:
                        notify_admin_student_approved(
                            student,
                            approved_by="Super Admin",
                            is_church_user=bool(user.church_admin),
                        )
                    except Exception as admin_err:
                        logger.error(f"Failed to send admin student approval notification: {str(admin_err)}")

                    # Notify Corresponding Church Admin if applicable
                    if user.church_admin and user.church_admin.student and user.church_admin.student.email:
                        try:
                            ca_email = user.church_admin.student.email
                            ca_subject = f"Church User Approved - {student.first_name} {student.last_name}"
                            ca_message = f"""Hello {user.church_admin.student.first_name},

The registration for {student.first_name} {student.last_name} ({user.email}) under your church code has been approved by the Administration.

Best regards,
Trinity Theological Seminary"""
                            send_mail(ca_subject, ca_message, settings.DEFAULT_FROM_EMAIL, [ca_email], fail_silently=True)
                        except Exception as ca_err:
                            logger.error(f"Failed to send church admin approval notification: {str(ca_err)}")
                else:
                    print(f"Warning: No user linked or created for student {student.id}")

            else:
                # DISAPPROVE ACTION
                student.approve_date = None
                student.active = False
                
                # Deactivate User if linked
                if student.user:
                    student.user.is_active = False
                    student.user.save()
            
            student.updated_at = timezone.now()
            student.save()
            
            return JsonResponse({
                'success': True,
                'message': f"Student {'approved' if student.status else 'disapproved'} successfully",
                'status': student.status
            })
            
        except Students.DoesNotExist:
            return JsonResponse({
                'success': False,
                'message': 'Student not found'
            }, status=404)
        except Exception as e:
            print(f"Toggle Approval Error: {str(e)}")  # Debug logging
            return JsonResponse({
                'success': False,
                'message': str(e)
            }, status=400)
    
    return JsonResponse({'success': False, 'message': 'Invalid request method'}, status=405)

#categories update delete and edit 

@login_required
def category_list(request):
    """List all categories with DataTables"""
    categories = Categories.objects.filter(
        deleted_at__isnull=True
    ).select_related('media', 'created_by').order_by('-id')
    
    return render(request, 'admin/categories/category-list.html', {
        'categories': categories
    })

@login_required
def category_create(request):
    """Create new category"""
    if request.method == 'POST':
        category_form = CategoryForm(request.POST)
        media_form = MediaLibraryForm(request.POST, request.FILES, prefix='media')
        
        if category_form.is_valid():
            category = category_form.save(commit=False)
            category.created_by = request.user
            category.updated_by = request.user
            category.created_at = timezone.now()
            
            # Handle new file upload
            if request.FILES.get('media-file'):
                if media_form.is_valid():
                    media = media_form.save(commit=False)
                    media.created_by = request.user
                    media.updated_by = request.user
                    
                    # Process the uploaded file
                    uploaded_file = request.FILES['media-file']
                    media.file_name = uploaded_file.name
                    media.file_path = uploaded_file
                    media.file_type = uploaded_file.name.split('.')[-1].lower()
                    media.file_size = f"{uploaded_file.size / 1024:.2f} KB"
                    
                    # Get dimensions for images
                    if media.file_type in ['jpg', 'jpeg', 'png', 'gif', 'webp']:
                        try:
                            img = Image.open(uploaded_file)
                            media.dimensions = f"{img.width}x{img.height}"
                            media.media_type = 'image'
                        except:
                            media.media_type = 'file'
                    else:
                        media.media_type = 'file'
                    
                    # Set thumbnail path (same as file for now)
                    media.thumb_file_path = media.file_path.url
                    media.slider_file_path = media.file_path.url
                    
                    media.save()
                    category.media = media
            
            category.save()
            messages.success(request, 'Category created successfully!')
            return redirect('category_list')
        else:
            messages.error(request, 'Please correct the errors below.')
    else:
        category_form = CategoryForm()
        media_form = MediaLibraryForm(prefix='media')
    
    return render(request, 'admin/categories/category_form.html', {
        'form': category_form,
        'media_form': media_form
    })

@login_required
def category_edit(request, category_id):
    """Edit existing category"""
    category = get_object_or_404(Categories, id=category_id, deleted_at__isnull=True)
    
    if request.method == 'POST':
        category_form = CategoryForm(request.POST, instance=category)
        media_form = MediaLibraryForm(request.POST, request.FILES, prefix='media')
        
        if category_form.is_valid():
            category = category_form.save(commit=False)
            category.updated_by = request.user
            
            # Handle new file upload
            if request.FILES.get('media-file'):
                if media_form.is_valid():
                    media = media_form.save(commit=False)
                    media.created_by = request.user
                    media.updated_by = request.user
                    
                    uploaded_file = request.FILES['media-file']
                    media.file_name = uploaded_file.name
                    media.file_path = uploaded_file
                    media.file_type = uploaded_file.name.split('.')[-1].lower()
                    media.file_size = f"{uploaded_file.size / 1024:.2f} KB"
                    
                    if media.file_type in ['jpg', 'jpeg', 'png', 'gif', 'webp']:
                        try:
                            img = Image.open(uploaded_file)
                            media.dimensions = f"{img.width}x{img.height}"
                            media.media_type = 'image'
                        except:
                            media.media_type = 'file'
                    else:
                        media.media_type = 'file'
                    
                    media.thumb_file_path = media.file_path.url
                    media.slider_file_path = media.file_path.url
                    media.save()
                    category.media = media
            
            category.save()
            messages.success(request, 'Category updated successfully!')
            return redirect('category_list')
        else:
            messages.error(request, 'Please correct the errors below.')
    else:
        category_form = CategoryForm(instance=category)
        media_form = MediaLibraryForm(prefix='media')
    
    return render(request, 'admin/categories/category_form.html', {
        'form': category_form,
        'media_form': media_form
    })

@login_required
def category_view(request, category_id):
    """View category details"""
    category = get_object_or_404(
        Categories.objects.select_related('media', 'created_by', 'updated_by'),
        id=category_id,
        deleted_at__isnull=True
    )
    
    return render(request, 'admin/categories/category_view.html', {
        'category': category
    })

@login_required
def category_delete(request, category_id):
    """Soft delete category"""
    category = get_object_or_404(Categories, id=category_id, deleted_at__isnull=True)
    category.deleted_at = timezone.now()
    category.save()
    messages.success(request, 'Category deleted successfully!')
    return redirect('category_list')

@login_required
@require_POST
def category_bulk_delete(request):
    """Soft delete multiple categories"""
    ids = request.POST.getlist('ids')
    if ids:
        Categories.objects.filter(id__in=ids).update(deleted_at=timezone.now())
        messages.success(request, f'Successfully deleted {len(ids)} categories!')
    else:
        messages.warning(request, 'No categories selected for deletion.')
    return redirect('category_list')

# videos

@login_required
def video_list(request):
    """List all videos with DataTables"""
    videos = Videos.objects.filter(
        deleted_at__isnull=True
    ).select_related('media', 'youtube', 'categories', 'created_by').order_by('-id')
    
    return render(request, 'admin/videos/video-list.html', {
        'videos': videos
    })

@login_required
def video_create(request):
    """Create new video"""
    if request.method == 'POST':
        video_form = VideoForm(request.POST)
        media_form = MediaLibraryForm(request.POST, request.FILES, prefix='media')
        youtube_form = YoutubeVideoForm(request.POST, prefix='youtube')
        
        if video_form.is_valid():
            video = video_form.save(commit=False)
            video.created_by = request.user
            video.updated_by = request.user
            video.created_at = timezone.now()
            
            # Determine upload type: media file or YouTube
            upload_type = request.POST.get('upload_type', 'media')
            
            if upload_type == 'media' and request.FILES.get('media-file'):
                # Handle media file upload
                if media_form.is_valid():
                    media = media_form.save(commit=False)
                    media.created_by = request.user
                    media.updated_by = request.user
                    
                    uploaded_file = request.FILES['media-file']
                    media.file_name = uploaded_file.name
                    media.file_path = uploaded_file
                    media.file_type = uploaded_file.name.split('.')[-1].lower()
                    media.file_size = f"{uploaded_file.size / 1024:.2f} KB"
                    
                    # Check if it's a video file
                    video_extensions = ['mp4', 'avi', 'mov', 'wmv', 'flv', 'mkv', 'webm']
                    if media.file_type in video_extensions:
                        media.media_type = 'video'
                    elif media.file_type in ['jpg', 'jpeg', 'png', 'gif', 'webp']:
                        try:
                            img = Image.open(uploaded_file)
                            media.dimensions = f"{img.width}x{img.height}"
                            media.media_type = 'image'
                        except:
                            media.media_type = 'file'
                    else:
                        media.media_type = 'file'
                    
                    media.thumb_file_path = media.file_path.url
                    media.slider_file_path = media.file_path.url
                    
                    media.save()
                    video.media = media
                    video.youtube = None
            
            elif upload_type == 'youtube':
                # Handle YouTube video
                if youtube_form.is_valid():
                    youtube = youtube_form.save(commit=False)
                    youtube.created_by = request.user
                    youtube.updated_by = request.user
                    youtube.save()
                    video.youtube = youtube
                    video.media = None
            
            video.save()
            messages.success(request, 'Video created successfully!')
            return redirect('video_list')
        else:
            messages.error(request, 'Please correct the errors below.')
    else:
        video_form = VideoForm()
        media_form = MediaLibraryForm(prefix='media')
        youtube_form = YoutubeVideoForm(prefix='youtube')
    
    # Get all categories for dropdown
    categories = Categories.objects.filter(deleted_at__isnull=True, status=True)
    
    return render(request, 'admin/videos/video_form.html', {
        'form': video_form,
        'media_form': media_form,
        'youtube_form': youtube_form,
        'categories': categories
    })

@login_required
def video_edit(request, video_id):
    """Edit existing video"""
    video = get_object_or_404(Videos, id=video_id, deleted_at__isnull=True)
    
    if request.method == 'POST':
        video_form = VideoForm(request.POST, instance=video)
        media_form = MediaLibraryForm(request.POST, request.FILES, prefix='media')
        youtube_form = YoutubeVideoForm(request.POST, prefix='youtube')
        
        if video_form.is_valid():
            video = video_form.save(commit=False)
            video.updated_by = request.user
            
            upload_type = request.POST.get('upload_type', 'media')
            
            if upload_type == 'media' and request.FILES.get('media-file'):
                if media_form.is_valid():
                    media = media_form.save(commit=False)
                    media.created_by = request.user
                    media.updated_by = request.user
                    
                    uploaded_file = request.FILES['media-file']
                    media.file_name = uploaded_file.name
                    media.file_path = uploaded_file
                    media.file_type = uploaded_file.name.split('.')[-1].lower()
                    media.file_size = f"{uploaded_file.size / 1024:.2f} KB"
                    
                    video_extensions = ['mp4', 'avi', 'mov', 'wmv', 'flv', 'mkv', 'webm']
                    if media.file_type in video_extensions:
                        media.media_type = 'video'
                    elif media.file_type in ['jpg', 'jpeg', 'png', 'gif', 'webp']:
                        try:
                            img = Image.open(uploaded_file)
                            media.dimensions = f"{img.width}x{img.height}"
                            media.media_type = 'image'
                        except:
                            media.media_type = 'file'
                    else:
                        media.media_type = 'file'
                    
                    media.thumb_file_path = media.file_path.url
                    media.slider_file_path = media.file_path.url
                    media.save()
                    video.media = media
                    video.youtube = None
            
            elif upload_type == 'youtube':
                if youtube_form.is_valid():
                    youtube = youtube_form.save(commit=False)
                    youtube.created_by = request.user
                    youtube.updated_by = request.user
                    youtube.save()
                    video.youtube = youtube
                    video.media = None
            
            video.save()
            messages.success(request, 'Video updated successfully!')
            return redirect('video_list')
        else:
            messages.error(request, 'Please correct the errors below.')
    else:
        video_form = VideoForm(instance=video)
        media_form = MediaLibraryForm(prefix='media')
        youtube_form = YoutubeVideoForm(prefix='youtube')
    
    categories = Categories.objects.filter(deleted_at__isnull=True, status=True)
    
    return render(request, 'admin/videos/video_form.html', {
        'form': video_form,
        'media_form': media_form,
        'youtube_form': youtube_form,
        'categories': categories,
        'video': video
    })

@login_required
def video_view(request, video_id):
    """View video details"""
    video = get_object_or_404(
        Videos.objects.select_related('media', 'youtube', 'categories', 'created_by', 'updated_by'),
        id=video_id,
        deleted_at__isnull=True
    )
    
    return render(request, 'admin/videos/video_view.html', {
        'video': video
    })

@login_required
def video_delete(request, video_id):
    """Soft delete video"""
    video = get_object_or_404(Videos, id=video_id, deleted_at__isnull=True)
    video.deleted_at = timezone.now()
    video.save()
    messages.success(request, 'Video deleted successfully!')
    return redirect('video_list')

@login_required
@require_POST
def video_bulk_delete(request):
    """Soft delete multiple videos"""
    ids = request.POST.getlist('ids')
    if ids:
        Videos.objects.filter(id__in=ids).update(deleted_at=timezone.now())
        messages.success(request, f'Successfully deleted {len(ids)} videos!')
    else:
        messages.warning(request, 'No videos selected for deletion.')
    return redirect('video_list')

# roles and permissions 
@login_required
def roles(request):
    roles = Roles.objects.filter(
        deleted_at__isnull=True
    ).order_by('-id')

    context = {
        "roles":roles
    }
    return render(request,"admin/roles/roles.html",context)

@login_required
def roles_create(request):
    """Create new role"""
    # Fetch all permissions
    all_permissions = Permissions.objects.all().order_by('group_name', 'name')
    
    # Group permissions by group_name
    permissions_by_group = {}
    for perm in all_permissions:
        group = perm.group_name if perm.group_name else 'Other'
        if group not in permissions_by_group:
            permissions_by_group[group] = []
        permissions_by_group[group].append(perm)

    if request.method == 'POST':
        form = RolesForm(request.POST)
        if form.is_valid():
            try:
                with transaction.atomic():
                    role = form.save(commit=False)
                    role.created_by = request.user
                    role.updated_by = request.user
                    role.created_at = timezone.now()
                    role.save()
                    
                    # Save selected permissions
                    selected_permissions = request.POST.getlist('permissions')
                    for perm_id in selected_permissions:
                        RoleHasPermissions.objects.create(
                            role=role,
                            permission_id=perm_id
                        )
                    
                    messages.success(request, 'Role created successfully!')
                    return redirect('roles')
            except Exception as e:
                messages.error(request, f'Error creating role: {str(e)}')
        else:
            messages.error(request, 'Please correct the errors below.')
    else:
        form = RolesForm()
    
    return render(request, 'admin/roles/roles_form.html', {
        'form': form,
        'action': 'Create',
        'permissions_by_group': permissions_by_group
    })

@login_required
def roles_view(request, id):
    """View role details"""
    role = get_object_or_404(
        Roles,
        id=id,
        deleted_at__isnull=True)
    
    # Get permissions assigned to this role
    assigned_permissions = RoleHasPermissions.objects.filter(
        role=role
    ).select_related('permission').order_by('permission__group_name', 'permission__name')
    
    # Group assigned permissions by group_name
    permissions_by_group = {}
    for rp in assigned_permissions:
        group = rp.permission.group_name or 'Other'
        if group not in permissions_by_group:
            permissions_by_group[group] = []
        permissions_by_group[group].append(rp.permission)
        
    return render(request, 'admin/roles/roles_view.html', {
        'role': role,
        'permissions_by_group': permissions_by_group
    })

from django.db import transaction

@login_required
def roles_edit(request, id):
    """Edit existing role and its permissions"""
    role = get_object_or_404(Roles, id=id, deleted_at__isnull=True)
    
    if request.method == 'POST':
        form = RolesForm(request.POST, instance=role)
        if form.is_valid():
            try:
                with transaction.atomic():
                    # Save the role
                    role = form.save(commit=False)
                    role.updated_by = request.user
                    role.save()
                    
                    # Get selected permissions from POST data
                    selected_permissions = request.POST.getlist('permissions')
                    
                    # Delete existing permissions for this role
                    RoleHasPermissions.objects.filter(role=role).delete()
                    
                    # Create new permissions
                    for permission_id in selected_permissions:
                        RoleHasPermissions.objects.create(
                            role=role,
                            permission_id=permission_id
                        )
                    
                    messages.success(request, 'Role and permissions updated successfully!')
                    return redirect('roles')
            except Exception as e:
                messages.error(request, f'Error updating role: {str(e)}')
        else:
            messages.error(request, 'Please correct the errors below.')
    else:
        form = RolesForm(instance=role)
    
    # Get all permissions grouped by group_name
    all_permissions = Permissions.objects.all().order_by('group_name', 'name')
    
    # Get current permissions for this role
    current_permissions = RoleHasPermissions.objects.filter(
        role=role
    ).values_list('permission_id', flat=True)
    
    # Group permissions by group_name
    permissions_by_group = {}
    for permission in all_permissions:
        if permission.group_name not in permissions_by_group:
            permissions_by_group[permission.group_name] = []
        permissions_by_group[permission.group_name].append(permission)
    
    return render(request, 'admin/roles/roles_form.html', {
        'form': form,
        'action': 'Update',
        'role': role,
        'permissions_by_group': permissions_by_group,
        'current_permissions': list(current_permissions)
    })

@login_required
def roles_delete(request, id):
    """Soft delete role"""
    role = get_object_or_404(Roles, id=id, deleted_at__isnull=True)
    role.deleted_at = timezone.now()
    role.save()
    messages.success(request, 'Role deleted successfully!')
    return redirect('roles')

@login_required
@require_POST
def roles_bulk_delete(request):
    """Soft delete multiple roles"""
    ids = request.POST.getlist('ids')
    if ids:
        Roles.objects.filter(id__in=ids).update(deleted_at=timezone.now())
        messages.success(request, f'Successfully deleted {len(ids)} roles!')
    else:
        messages.warning(request, 'No roles selected for deletion.')
    return redirect('roles')

# languages
@login_required
def languages(request):
    languages = Languages.objects.filter(
        deleted_at__isnull=True
    ).select_related('created_by').order_by('-id')
    return render(request,"admin/languages/languages_list.html",{"languages":languages})

@login_required
def language_create(request):
    form = LanguageForm()
    if request.method == "POST":
        form = LanguageForm(request.POST)
        if form.is_valid():
            language  = form.save(commit=False)
            language.created_by = request.user
            language.updated_by = request.user
            language.save()
        messages.success(request, "Language saved success...")
        return redirect("languages_list")
    context = {
        "form":form,
        'action': 'Create'
    }
    return render(request,"admin/languages/languages_form.html",context)

@login_required
def language_view(request, language_id):
    """View language details"""
    language = get_object_or_404(Languages, id=language_id, deleted_at__isnull=True)
    return render(request, 'admin/languages/language_view.html', {
        'language': language
    })

@login_required
def language_edit(request, language_id):
    """Edit existing language"""
    language = get_object_or_404(Languages, id=language_id, deleted_at__isnull=True)
    
    if request.method == 'POST':
        form = LanguageForm(request.POST, instance=language)
        if form.is_valid():
            form.save()
            messages.success(request, 'Language updated successfully!')
            return redirect('languages_list')
        else:
            messages.error(request, 'Please correct the errors below.')
    else:
        form = LanguageForm(instance=language)
    
    return render(request, 'admin/languages/languages_form.html', {
        'form': form,
        'action': 'Update'
    })

@login_required
def language_delete(request, language_id):
    """Soft delete language"""
    language = get_object_or_404(Languages, id=language_id, deleted_at__isnull=True)
    language.deleted_at = timezone.now()
    language.save()
    messages.success(request, 'Language deleted successfully!')
    return redirect('languages_list')

@login_required
@require_POST
def language_bulk_delete(request):
    """Soft delete multiple languages"""
    ids = request.POST.getlist('ids')
    if ids:
        Languages.objects.filter(id__in=ids).update(deleted_at=timezone.now())
        messages.success(request, f'Successfully deleted {len(ids)} languages!')
    else:
        messages.warning(request, 'No languages selected for deletion.')
    return redirect('languages_list')

#subjects 

# subjects

@login_required
def subjects(request):
    """List all subjects with DataTables"""
    subjects_list = Subjects.objects.filter(
        deleted_at__isnull=True
    ).select_related('created_by').order_by('-id')
    
    return render(request, 'admin/subjects/subjects_list.html', {
        'subjects': subjects_list
    })

@login_required
def subjects_export(request):
    """Export subjects to Excel"""
    subjects_list = Subjects.objects.filter(
        deleted_at__isnull=True
    ).order_by('-id')
    
    return export_to_excel(
        queryset=subjects_list,
        filename="subjects_list",
        columns=['subject_name', 'subject_code', 'subject_type', 'credit_hours', 'status', 'created_at'],
        headers=['Subject Name', 'Code', 'Type', 'Credit Hours', 'Status', 'Created At']
    )

@login_required
def subjects_create(request):
    """Create new subject"""
    if request.method == 'POST':
        form = SubjectsForm(request.POST)
        if form.is_valid():
            subject = form.save(commit=False)
            subject.created_by = request.user
            subject.updated_by = request.user
            subject.created_at = timezone.now()
            subject.save()
            messages.success(request, 'Subject created successfully!')
            return redirect('subjects_list')
        else:
            messages.error(request, 'Please correct the errors below.')
    else:
        form = SubjectsForm()
    
    return render(request, 'admin/subjects/subjects_form.html', {
        'form': form,
        'action': 'Create'
    })

@login_required
def subjects_view(request, subjects_id):
    """View subject details"""
    subject = get_object_or_404(
        Subjects.objects.select_related('created_by', 'updated_by'),
        id=subjects_id,
        deleted_at__isnull=True
    )

    VIDEO_EXTS = ('mp4', 'webm', 'ogg', 'mov', 'm4v', 'mkv', 'avi')

    # Study materials (book references)
    references = (
        BookReferences.objects
        .filter(subject=subject, deleted_at__isnull=True)
        .select_related('reference_file', 'created_by')
        .order_by('-created_at')
    )

    # Class recordings (uploads)
    recordings = []
    uploads_qs = (
        Uploads.objects
        .filter(subject=subject)
        .select_related('youtube', 'media', 'video_id', 'video_id__youtube', 'video_id__media')
        .order_by('-created_at')
    )
    for up in uploads_qs:
        kind, url, thumb = 'file', '', ''
        youtube = up.youtube or (up.video_id.youtube if up.video_id else None)
        media = up.media or (up.video_id.media if up.video_id else None)
        if youtube:
            kind = 'youtube'
            url = youtube.file_path or ''
            thumb = getattr(youtube, 'thumb_file_path', '') or ''
        elif media and media.file_path:
            url = str(media.file_path)
            ext = (media.file_type or url.rsplit('.', 1)[-1]).lower()
            kind = 'video' if ext in VIDEO_EXTS else ('pdf' if ext == 'pdf' else 'file')
        elif up.aws_url:
            url = up.aws_url
            ext = url.rsplit('.', 1)[-1].lower() if '.' in url else ''
            kind = 'video' if ext in VIDEO_EXTS else ('pdf' if ext == 'pdf' else 'file')
        recordings.append({'obj': up, 'kind': kind, 'url': url, 'thumb': thumb})

    # Assignments
    assignments = (
        Assignments.objects
        .filter(subject=subject, deleted_at__isnull=True)
        .annotate(question_count=Count('questions', distinct=True))
        .order_by('-created_at')
    )

    # Exams
    exams = (
        Exams.objects
        .filter(subject=subject, deleted_at__isnull=True)
        .annotate(
            desc_count=Count('descriptive_questions', distinct=True),
            obj_count=Count('objective_questions', distinct=True),
            attempt_count=Count('students', distinct=True),
        )
        .order_by('-created_at')
    )

    # Instructors & enrolled students
    instructors = (
        StaffsSubjects.objects
        .filter(subject=subject, deleted_at__isnull=True, staff__deleted_at__isnull=True)
        .select_related('staff')
    )
    enrollments = (
        StudentsSubjects.objects
        .filter(subject=subject, deleted_at__isnull=True)
        .select_related('student')
        .order_by('-created_at')
    )
    approved_count = sum(1 for e in enrollments if e.is_approved)

    return render(request, 'admin/subjects/subjects_view.html', {
        'subject': subject,
        'references': references,
        'recordings': recordings,
        'assignments': assignments,
        'exams': exams,
        'instructors': instructors,
        'enrollments': enrollments,
        'approved_count': approved_count,
        'pending_count': len(enrollments) - approved_count,
    })

@login_required
def subjects_edit(request, subjects_id):
    """Edit existing subject"""
    subject = get_object_or_404(Subjects, id=subjects_id, deleted_at__isnull=True)
    
    if request.method == 'POST':
        form = SubjectsForm(request.POST, instance=subject)
        if form.is_valid():
            subject = form.save(commit=False)
            subject.updated_by = request.user
            subject.save()
            messages.success(request, 'Subject updated successfully!')
            return redirect('subjects_list')
        else:
            messages.error(request, 'Please correct the errors below.')
    else:
        form = SubjectsForm(instance=subject)
    
    return render(request, 'admin/subjects/subjects_form.html', {
        'form': form,
        'action': 'Update',
        'subject': subject
    })

@login_required
def subjects_delete(request, subjects_id):
    """Soft delete subject"""
    subject = get_object_or_404(Subjects, id=subjects_id, deleted_at__isnull=True)
    subject.deleted_at = timezone.now()
    subject.save()
    messages.success(request, 'Subject deleted successfully!')
    return redirect('subjects_list')

@login_required
@require_POST
def subjects_bulk_delete(request):
    """Soft delete multiple subjects"""
    ids = request.POST.getlist('ids')
    if ids:
        Subjects.objects.filter(id__in=ids).update(deleted_at=timezone.now())
        messages.success(request, f'Successfully deleted {len(ids)} subjects!')
    else:
        messages.warning(request, 'No subjects selected for deletion.')
    return redirect('subjects_list')

# branches 

@login_required
def branches_list(request):
    branches = Branches.objects.filter(
        deleted_at__isnull=True
    ).select_related('created_by').order_by('-id')
    return render(request, "admin/branches/branches_list.html",{"branches":branches})

@login_required
def branches_view(request, branch_id):
    """View branch details"""
    branch = get_object_or_404(
        Branches.objects.select_related('created_by', 'updated_by'),
        id=branch_id,
        deleted_at__isnull=True
    )
    
    return render(request, 'admin/branches/branches_view.html', {
        'branch': branch
    })

@login_required
def branches_create(request):
    """Create new branch"""
    if request.method == 'POST':
        form = BranchesForm(request.POST)
        if form.is_valid():
            branch = form.save(commit=False)
            branch.created_by = request.user
            branch.updated_by = request.user
            branch.created_at = timezone.now()
            branch.save()
            messages.success(request, 'Branch created successfully!')
            return redirect('branches_list')
        else:
            messages.error(request, 'Please correct the errors below.')
    else:
        form = BranchesForm()
    
    return render(request, 'admin/branches/branches_form.html', {
        'form': form,
        'action': 'Create'
    })

@login_required
def branches_edit(request, branch_id):
    """Edit existing branch"""
    branch = get_object_or_404(Branches, id=branch_id, deleted_at__isnull=True)
    
    if request.method == 'POST':
        form = BranchesForm(request.POST, instance=branch)
        if form.is_valid():
            branch = form.save(commit=False)
            branch.updated_by = request.user
            branch.save()
            messages.success(request, 'Branch updated successfully!')
            return redirect('branches_list')
        else:
            messages.error(request, 'Please correct the errors below.')
    else:
        form = BranchesForm(instance=branch)
    
    return render(request, 'admin/branches/branches_form.html', {
        'form': form,
        'action': 'Update',
        'branch': branch
    })

@login_required
def branches_delete(request, branch_id):
    """Soft delete branch"""
    branch = get_object_or_404(Branches, id=branch_id, deleted_at__isnull=True)
    branch.deleted_at = timezone.now()
    branch.save()
    messages.success(request, 'Branch deleted successfully!')
    return redirect('branches_list')

@login_required
@require_POST
def branches_bulk_delete(request):
    """Soft delete multiple branches"""
    ids = request.POST.getlist('ids')
    if ids:
        Branches.objects.filter(id__in=ids).update(deleted_at=timezone.now())
        messages.success(request, f'Successfully deleted {len(ids)} branches!')
    else:
        messages.warning(request, 'No branches selected for deletion.')
    return redirect('branches_list')

#contact requests 

@login_required
def contact_list(request):
    """
    Display all contact requests
    """
    contacts = Contacts.objects.filter(deleted_at__isnull=True).order_by('-id')
    
    context = {
        'contacts': contacts,
    }
    
    return render(request, 'admin/contacts/contact_requests.html', context)

@login_required
def contact_view(request, contact_id):
    """
    View contact request details
    """
    contact = get_object_or_404(Contacts, id=contact_id, deleted_at__isnull=True)
    
    context = {
        'contact': contact,
        'page_title': 'View Contact Request'
    }
    return render(request, 'admin/contacts/contact_view.html', context)

@login_required
def contact_delete(request, id):
    """
    Soft delete a contact request by setting deleted_at timestamp
    """
    contact = get_object_or_404(Contacts, id=id)
    
    # Soft delete - set deleted_at timestamp
    contact.deleted_at = timezone.now()
    contact.save()
    
    messages.success(request, 'Contact request deleted successfully!')
    return redirect('contact_list')

@login_required
@require_POST
def contact_bulk_delete(request):
    """
    Soft delete multiple contact requests
    """
    contact_ids = request.POST.getlist('contact_ids')
    
    if contact_ids:
        # Soft delete selected contacts
        Contacts.objects.filter(id__in=contact_ids).update(deleted_at=timezone.now())
        messages.success(request, f'Successfully deleted {len(contact_ids)} contact requests!')
    else:
        messages.warning(request, 'No contact requests selected for deletion.')
        
    return redirect('contact_list')

@login_required
def contact_permanent_delete(request, id):
    """
    Permanently delete a contact request from database
    """
    contact = get_object_or_404(Contacts, id=id)
    
    # Hard delete - remove from database
    contact.delete()
    
    messages.success(request, 'Contact request permanently deleted!')
    return redirect('contact_list')

#exams 
@login_required
def exams_list(request):
    """Display all exams"""
    exams = Exams.objects.filter(deleted_at__isnull=True).order_by('-id')
    context = {
        'exams': exams,
        'page_title': 'Exams Management'
    }
    return render(request, "admin/exams/exam_list.html", context)

@login_required
def exam_create(request):
    """Create new exam with inline questions"""
    if request.method == 'POST':
        form = ExamsForm(request.POST)
        if form.is_valid():
            try:
                with transaction.atomic():
                    exam = form.save(commit=False)
                    exam.created_by = request.user
                    exam.updated_by = request.user
                    exam.created_at = timezone.now()
                    exam.code = ""  # Let save generate code
                    exam.save()
                    
                    # Process inline questions
                    question_ids = request.POST.getlist('question_id[]')
                    question_texts = request.POST.getlist('question_text[]')
                    question_marks = request.POST.getlist('question_mark[]')
                    
                    if exam.exam_type == 'descriptive':
                        for i in range(len(question_texts)):
                            q_text = question_texts[i]
                            q_mark = question_marks[i]
                            if not q_text:
                                continue
                            DescriptiveQuestions.objects.create(
                                exam=exam,
                                question=q_text,
                                mark=int(q_mark) if q_mark else 0,
                                created_at=timezone.now(),
                                created_by=request.user,
                                updated_by=request.user
                            )
                    elif exam.exam_type == 'objective':
                        option1_list = request.POST.getlist('option1[]')
                        option2_list = request.POST.getlist('option2[]')
                        option3_list = request.POST.getlist('option3[]')
                        option4_list = request.POST.getlist('option4[]')
                        answer_option_list = request.POST.getlist('answer_option[]')
                        answer_detail_list = request.POST.getlist('answer_detail[]')
                        
                        valid_count = 0
                        has_any_mark = False
                        for i in range(len(question_texts)):
                            if i < len(question_texts) and question_texts[i].strip():
                                valid_count += 1
                                q_mark = question_marks[i] if i < len(question_marks) else ""
                                try:
                                    if q_mark and float(q_mark) > 0:
                                        has_any_mark = True
                                except ValueError:
                                    pass

                        default_mark = 0.0
                        if not has_any_mark and valid_count > 0:
                            default_mark = 50.0 / valid_count

                        for i in range(len(question_texts)):
                            q_text = question_texts[i]
                            q_mark = question_marks[i] if i < len(question_marks) else ""
                            
                            opt1 = option1_list[i] if i < len(option1_list) else ""
                            opt2 = option2_list[i] if i < len(option2_list) else ""
                            opt3 = option3_list[i] if i < len(option3_list) else ""
                            opt4 = option4_list[i] if i < len(option4_list) else ""
                            ans_opt = answer_option_list[i] if i < len(answer_option_list) else "option1"
                            ans_detail = answer_detail_list[i] if i < len(answer_detail_list) else ""
                            
                            if not q_text:
                                continue

                            if not has_any_mark:
                                final_mark = default_mark
                            else:
                                try:
                                    final_mark = float(q_mark) if q_mark else 0.0
                                except ValueError:
                                    final_mark = 0.0

                            ObjectiveQuestions.objects.create(
                                exam=exam,
                                question=q_text,
                                option1=opt1,
                                option2=opt2,
                                option3=opt3,
                                option4=opt4,
                                answer_option=ans_opt,
                                answer=ans_detail,
                                marks=final_mark,
                                created_at=timezone.now(),
                                created_by=request.user,
                                updated_by=request.user
                            )
                messages.success(request, 'Exam and questions created successfully!')
                return redirect('exams_list')
            except Exception as e:
                messages.error(request, f'Failed to create exam: {str(e)}')
        else:
            messages.error(request, 'Please correct the errors below.')
    else:
        form = ExamsForm()
    
    context = {
        'form': form,
        'page_title': 'Create Exam',
        'action': 'Create',
        'questions': [],
    }
    return render(request, 'admin/exams/exam_form.html', context)

@login_required
def exam_view(request, exam_id):
    """View exam details redirects to edit page"""
    exam = get_object_or_404(Exams, id=exam_id, deleted_at__isnull=True)
    return redirect('exams_edit', exam_id=exam.id)

@login_required
def exam_edit(request, exam_id):
    """Edit existing exam and its inline questions"""
    exam = get_object_or_404(Exams, id=exam_id, deleted_at__isnull=True)
    
    if request.method == 'POST':
        form = ExamsForm(request.POST, instance=exam)
        if form.is_valid():
            try:
                with transaction.atomic():
                    exam = form.save(commit=False)
                    exam.updated_by = request.user
                    exam.save()
                    
                    # Process inline questions
                    question_ids = request.POST.getlist('question_id[]')
                    question_texts = request.POST.getlist('question_text[]')
                    question_marks = request.POST.getlist('question_mark[]')
                    
                    keep_ids = []
                    
                    if exam.exam_type == 'descriptive':
                        for i in range(len(question_texts)):
                            q_id = question_ids[i] if i < len(question_ids) else ""
                            q_text = question_texts[i]
                            q_mark = question_marks[i]
                            
                            if not q_text:
                                continue
                                
                            if q_id and q_id != "":
                                DescriptiveQuestions.objects.filter(id=q_id, exam=exam).update(
                                    question=q_text,
                                    mark=int(q_mark) if q_mark else 0,
                                    updated_at=timezone.now(),
                                    updated_by=request.user
                                )
                                keep_ids.append(int(q_id))
                            else:
                                new_q = DescriptiveQuestions.objects.create(
                                    exam=exam,
                                    question=q_text,
                                    mark=int(q_mark) if q_mark else 0,
                                    created_at=timezone.now(),
                                    created_by=request.user,
                                    updated_by=request.user
                                )
                                keep_ids.append(new_q.id)
                                
                        # Delete removed descriptive questions
                        DescriptiveQuestions.objects.filter(exam=exam).exclude(id__in=keep_ids).delete()
                        # Clear objective questions if type changed
                        ObjectiveQuestions.objects.filter(exam=exam).delete()
                        
                    elif exam.exam_type == 'objective':
                        option1_list = request.POST.getlist('option1[]')
                        option2_list = request.POST.getlist('option2[]')
                        option3_list = request.POST.getlist('option3[]')
                        option4_list = request.POST.getlist('option4[]')
                        answer_option_list = request.POST.getlist('answer_option[]')
                        answer_detail_list = request.POST.getlist('answer_detail[]')
                        
                        valid_count = 0
                        has_any_mark = False
                        for i in range(len(question_texts)):
                            if i < len(question_texts) and question_texts[i].strip():
                                valid_count += 1
                                q_mark = question_marks[i] if i < len(question_marks) else ""
                                try:
                                    if q_mark and float(q_mark) > 0:
                                        has_any_mark = True
                                except ValueError:
                                    pass

                        default_mark = 0.0
                        if not has_any_mark and valid_count > 0:
                            default_mark = 50.0 / valid_count

                        for i in range(len(question_texts)):
                            q_id = question_ids[i] if i < len(question_ids) else ""
                            q_text = question_texts[i]
                            q_mark = question_marks[i] if i < len(question_marks) else ""
                            
                            opt1 = option1_list[i] if i < len(option1_list) else ""
                            opt2 = option2_list[i] if i < len(option2_list) else ""
                            opt3 = option3_list[i] if i < len(option3_list) else ""
                            opt4 = option4_list[i] if i < len(option4_list) else ""
                            ans_opt = answer_option_list[i] if i < len(answer_option_list) else "option1"
                            ans_detail = answer_detail_list[i] if i < len(answer_detail_list) else ""
                            
                            if not q_text:
                                continue

                            if not has_any_mark:
                                final_mark = default_mark
                            else:
                                try:
                                    final_mark = float(q_mark) if q_mark else 0.0
                                except ValueError:
                                    final_mark = 0.0
                                
                            if q_id and q_id != "":
                                ObjectiveQuestions.objects.filter(id=q_id, exam=exam).update(
                                    question=q_text,
                                    option1=opt1,
                                    option2=opt2,
                                    option3=opt3,
                                    option4=opt4,
                                    answer_option=ans_opt,
                                    answer=ans_detail,
                                    marks=final_mark,
                                    updated_at=timezone.now(),
                                    updated_by=request.user
                                )
                                keep_ids.append(int(q_id))
                            else:
                                new_q = ObjectiveQuestions.objects.create(
                                    exam=exam,
                                    question=q_text,
                                    option1=opt1,
                                    option2=opt2,
                                    option3=opt3,
                                    option4=opt4,
                                    answer_option=ans_opt,
                                    answer=ans_detail,
                                    marks=final_mark,
                                    created_at=timezone.now(),
                                    created_by=request.user,
                                    updated_by=request.user
                                )
                                keep_ids.append(new_q.id)
                                
                        # Delete removed objective questions
                        ObjectiveQuestions.objects.filter(exam=exam).exclude(id__in=keep_ids).delete()
                        # Clear descriptive questions if type changed
                        DescriptiveQuestions.objects.filter(exam=exam).delete()
                        
                messages.success(request, 'Exam updated successfully!')
                return redirect('exams_list')
            except Exception as e:
                messages.error(request, f'Failed to update exam: {str(e)}')
        else:
            messages.error(request, 'Please correct the errors below.')
    else:
        form = ExamsForm(instance=exam)
    
    # Fetch questions for editing view context
    descriptive_questions = exam.descriptive_questions.all().order_by('id')
    objective_questions = exam.objective_questions.all().order_by('id')
    
    questions = []
    if exam.exam_type == 'descriptive':
        for q in descriptive_questions:
            questions.append({
                'id': q.id,
                'question': q.question,
                'mark': q.mark
            })
    elif exam.exam_type == 'objective':
        for q in objective_questions:
            questions.append({
                'id': q.id,
                'question': q.question,
                'mark': float(q.marks),
                'option1': q.option1,
                'option2': q.option2,
                'option3': q.option3,
                'option4': q.option4,
                'answer_option': q.answer_option,
                'answer_detail': q.answer
            })
            
    context = {
        'form': form,
        'exam': exam,
        'page_title': 'Edit Exam',
        'action': 'Update',
        'questions': questions
    }
    return render(request, 'admin/exams/exam_form.html', context)

@login_required
def exam_delete(request, exam_id):
    """Soft delete exam"""
    exam = get_object_or_404(Exams, id=exam_id, deleted_at__isnull=True)
    exam.deleted_at = timezone.now()
    exam.save()
    messages.success(request, 'Exam deleted successfully!')
    return redirect('exams_list')

@login_required
@require_POST
def exams_bulk_delete(request):
    """Soft delete multiple exams"""
    ids = request.POST.getlist('ids')
    if ids:
        Exams.objects.filter(id__in=ids).update(deleted_at=timezone.now())
        messages.success(request, f'Successfully deleted {len(ids)} exams!')
    else:
        messages.warning(request, 'No exams selected for deletion.')
    return redirect('exams_list')

#staffs 

# staffs

@login_required
def staffs_list(request):
    """List all staffs with DataTables"""
    staffs = Staffs.objects.filter(
        deleted_at__isnull=True
    ).select_related('created_by').order_by('-id')
    
    return render(request, 'admin/staffs/staffs_list.html', {
        'staffs': staffs
    })

@login_required
def staff_create(request):
    """Create new staff with user account and send credentials via email"""
    if request.method == 'POST':
        form = StaffForm(request.POST)
        if form.is_valid():
            # Check if email already exists
            email = form.cleaned_data.get('email')
            if Users.objects.filter(email=email).exists():
                messages.error(request, f'A user with email {email} already exists!')
                return render(request, 'admin/staffs/staffs_form.html', {
                    'form': form,
                    'action': 'Create'
                })
            
            try:
                with transaction.atomic():
                    # Create User account
                    default_password = 'teacher123'
                    staff_name = form.cleaned_data.get('staff_name')
                    
                    # Generate username from email (before @ symbol)
                    username = email.split('@')[0]
                    
                    # Check if username exists, if so, append a number
                    base_username = username
                    counter = 1
                    while Users.objects.filter(username=username).exists():
                        username = f"{base_username}{counter}"
                        counter += 1
                    
                    # Create the user
                    user = Users.objects.create_user(
                        email=email,
                        username=username,
                        name=staff_name,
                        password=default_password,
                        is_active=True,
                        created_at=timezone.now(),
                        updated_at=timezone.now()
                    )
                    
                    # Assign Teacher role
                    try:
                        teacher_role = Roles.objects.get(name='Teacher')
                        RoleUsers.objects.create(
                            user=user,
                            role=teacher_role
                        )
                    except Roles.DoesNotExist:
                        messages.warning(request, 'Teacher role not found. Please create it first.')
                        raise Exception('Teacher role does not exist')
                    
                    # Create Staff record
                    staff = form.save(commit=False)
                    staff.user = user
                    staff.created_by = request.user
                    staff.updated_by = request.user
                    staff.created_at = timezone.now()
                    staff.updated_at = timezone.now()
                    # staff_id will be auto-generated in the model's save method
                    staff.save()
                    
                    # Send email with credentials
                    send_staff_credentials_email(
                        staff_email=email,
                        staff_name=staff_name,
                        staff_id=staff.staff_id,
                        username=username,
                        password=default_password
                    )
                    
                    messages.success(
                        request, 
                        f'Staff created successfully! Staff ID: {staff.staff_id}. Credentials sent to {email}.'
                    )
                    return redirect('staffs_list')
                    
            except Exception as e:
                messages.error(request, f'Error creating staff: {str(e)}')
                return render(request, 'admin/staffs/staffs_form.html', {
                    'form': form,
                    'action': 'Create'
                })
        else:
            messages.error(request, 'Please correct the errors below.')
    else:
        form = StaffForm()
    
    return render(request, 'admin/staffs/staffs_form.html', {
        'form': form,
        'action': 'Create'
    })

def send_staff_credentials_email(staff_email, staff_name, staff_id, username, password):
    """Send email with staff credentials"""
    subject = 'Welcome to TTSTECH - Your Staff Account Credentials'
    
    message = f"""
            Dear {staff_name},

            Welcome to TTSTECH! Your staff account has been successfully created.

            Here are your login credentials:

            Staff ID: {staff_id}
            Username: {username}
            Email: {staff_email}
            Password: {password}

            Please login to the system using your email and password. We recommend changing your password after your first login for security purposes.

            Login URL: {settings.SITE_URL if hasattr(settings, 'SITE_URL') else 'Your website URL'}

            If you have any questions or need assistance, please contact the administration.

            Best regards,
            TTSTECH Administration Team
                """
    
    try:
        send_mail(
            subject=subject,
            message=message,
            from_email=settings.EMAIL_HOST_USER,
            recipient_list=[staff_email],
            fail_silently=False,
        )
    except Exception as e:
        # Log the error but don't fail the staff creation
        print(f"Error sending email: {str(e)}")
        # You might want to use proper logging here
        # import logging
        # logger = logging.getLogger(__name__)
        # logger.error(f"Failed to send credentials email to {staff_email}: {str(e)}")

@login_required
def staff_view(request, staff_id):
    """View staff details"""
    staff = get_object_or_404(
        Staffs.objects.select_related('created_by', 'updated_by'),
        id=staff_id,
        deleted_at__isnull=True
    )
    
    return render(request, 'admin/staffs/staffs_view.html', {
        'staff': staff
    })

@login_required
def staff_edit(request, staff_id):
    """Edit existing staff"""
    staff = get_object_or_404(Staffs, id=staff_id, deleted_at__isnull=True)
    
    if request.method == 'POST':
        form = StaffForm(request.POST, instance=staff)
        if form.is_valid():
            staff = form.save(commit=False)
            staff.updated_by = request.user
            staff.save()
            messages.success(request, 'Staff updated successfully!')
            return redirect('staffs_list')
        else:
            messages.error(request, 'Please correct the errors below.')
    else:
        form = StaffForm(instance=staff)
    
    return render(request, 'admin/staffs/staffs_form.html', {
        'form': form,
        'action': 'Update',
        'staff': staff
    })

@login_required
def staff_delete(request, staff_id):
    """Soft delete staff"""
    staff = get_object_or_404(Staffs, id=staff_id, deleted_at__isnull=True)
    staff.deleted_at = timezone.now()
    staff.save()
    messages.success(request, 'Staff deleted successfully!')
    return redirect('staffs_list')

# assignments 

@login_required
def assignments_list(request):
    """List all assignments with DataTables"""
    assignments = Assignments.objects.filter(
        deleted_at__isnull=True
    ).select_related('created_by').order_by('-id')
    
    return render(request, 'admin/assignments/assignments_list.html', {
        'assignments': assignments
    })

@login_required
def assignment_create(request):
    """Create new assignment"""
    from home.models import AssignmentQuestions
    from django.db import transaction
    if request.method == 'POST':
        form = AssignmentForm(request.POST)
        if form.is_valid():
            with transaction.atomic():
                assignment = form.save(commit=False)
                assignment.created_by = request.user
                assignment.updated_by = request.user
                assignment.created_at = timezone.now()
                assignment.code = ""  # Initial placeholder
                assignment.save()
                
                # Auto-populate assignment code to ID
                assignment.code = str(assignment.id)
                assignment.save(update_fields=['code'])
                
                # Process questions
                q_texts = request.POST.getlist('question_text[]')
                q_marks = request.POST.getlist('question_mark[]')
                
                for text, mark in zip(q_texts, q_marks):
                    if text.strip():
                        AssignmentQuestions.objects.create(
                            assignment=assignment,
                            question=text.strip(),
                            mark=int(mark or 0),
                            created_at=timezone.now(),
                            created_by=request.user,
                            updated_by=request.user
                        )
                
            messages.success(request, 'Assignment created successfully!')
            return redirect('assignments_list')
        else:
            messages.error(request, 'Please correct the errors below.')
    else:
        form = AssignmentForm()
    
    return render(request, 'admin/assignments/assignment_form.html', {
        'form': form,
        'action': 'Create'
    })

@login_required
def assignment_view(request, assignment_id):
    """View assignment details"""
    assignment = get_object_or_404(
        Assignments.objects.select_related('created_by', 'updated_by'),
        id=assignment_id,
        deleted_at__isnull=True
    )
    
    return render(request, 'admin/assignments/assignment_view.html', {
        'assignment': assignment
    })

@login_required
def assignment_edit(request, assignment_id):
    """Edit existing assignment"""
    from home.models import AssignmentQuestions
    from django.db import transaction
    assignment = get_object_or_404(Assignments, id=assignment_id, deleted_at__isnull=True)
    
    if request.method == 'POST':
        form = AssignmentForm(request.POST, instance=assignment)
        if form.is_valid():
            with transaction.atomic():
                assignment = form.save(commit=False)
                assignment.updated_by = request.user
                assignment.save()
                
                # Process questions
                q_ids = request.POST.getlist('question_id[]')
                q_texts = request.POST.getlist('question_text[]')
                q_marks = request.POST.getlist('question_mark[]')
                
                # Remove questions that were deleted in the UI
                submitted_q_ids = [int(qid) for qid in q_ids if qid]
                assignment.questions.exclude(id__in=submitted_q_ids).delete()
                
                for qid, text, mark in zip(q_ids, q_texts, q_marks):
                    if not text.strip():
                        continue
                    if qid:  # Update
                        AssignmentQuestions.objects.filter(id=qid).update(
                            question=text.strip(),
                            mark=int(mark or 0),
                            updated_at=timezone.now(),
                            updated_by=request.user
                        )
                    else:  # Create
                        AssignmentQuestions.objects.create(
                            assignment=assignment,
                            question=text.strip(),
                            mark=int(mark or 0),
                            created_at=timezone.now(),
                            created_by=request.user,
                            updated_by=request.user
                        )
                        
            messages.success(request, 'Assignment updated successfully!')
            return redirect('assignments_list')
        else:
            messages.error(request, 'Please correct the errors below.')
    else:
        form = AssignmentForm(instance=assignment)
    
    questions = assignment.questions.all().order_by('id')
    
    return render(request, 'admin/assignments/assignment_form.html', {
        'form': form,
        'action': 'Update',
        'assignment': assignment,
        'questions': questions
    })

@login_required
def assignment_delete(request, assignment_id):
    """Soft delete assignment"""
    assignment = get_object_or_404(Assignments, id=assignment_id, deleted_at__isnull=True)
    assignment.deleted_at = timezone.now()
    assignment.save()
    messages.success(request, 'Assignment deleted successfully!')
    return redirect('assignments_list')

# book references

@login_required
def reference_list(request):
    """List all book references with DataTables"""
    references = BookReferences.objects.filter(
        deleted_at__isnull=True
    ).select_related('created_by').order_by('-id')
    
    return render(request, 'admin/references/references_list.html', {
        'book_references': references
    })

from django.utils.text import slugify
from django.http import JsonResponse

@login_required
def reference_create(request):
    """Create new book reference"""
    if request.method == 'POST':
        form = BookReferenceForm(request.POST, request.FILES)
        if form.is_valid():
            reference = form.save(commit=False)
            
            # Auto-generate code from title
            reference.code = slugify(form.cleaned_data['title'])
            
            # Set user and timestamps
            reference.created_by = request.user
            reference.updated_by = request.user
            reference.created_at = timezone.now()
            reference.updated_at = timezone.now()
            
            # Handle PDF upload based on format
            if reference.format == 'PDF':
                new_file = request.FILES.get('new_pdf_file')
                selected_media_id = request.POST.get('selected_media_id')
                
                if new_file:
                    # Upload new PDF to MediaLibrary
                    media = MediaLibrary()
                    media.file_name = new_file.name
                    media.file_path = new_file
                    media.file_type = new_file.content_type
                    media.file_size = str(new_file.size)
                    media.media_type = 'document'
                    media.title = form.cleaned_data['title']
                    media.created_by = request.user
                    media.updated_by = request.user
                    media.thumb_file_path = 'uploads/thumbs/pdf-thumb.png'
                    media.slider_file_path = ''
                    media.save()
                    
                    reference.reference_file = media
                    
                elif selected_media_id:
                    # Link existing media
                    reference.reference_file_id = int(selected_media_id)
                
                # Clear reference_note for PDF format
                reference.reference_note = None
                
            elif reference.format == 'note':
                # Clear reference_file for note format
                reference.reference_file = None
            
            reference.save()
            messages.success(request, 'Reference created successfully!')
            return redirect('reference_list')
        else:
            messages.error(request, 'Please correct the errors below.')
    else:
        form = BookReferenceForm()
    
    return render(request, 'admin/references/reference_form.html', {
        'form': form,
        'action': 'Create'
    })

@login_required
def reference_edit(request, reference_id):
    """Edit existing reference"""
    reference = get_object_or_404(
        BookReferences, 
        id=reference_id, 
        deleted_at__isnull=True
    )
    
    if request.method == 'POST':
        form = BookReferenceForm(request.POST, request.FILES, instance=reference)
        if form.is_valid():
            reference = form.save(commit=False)
            
            # Auto-generate code from title
            reference.code = slugify(form.cleaned_data['title'])
            
            # Update user and timestamp
            reference.updated_by = request.user
            reference.updated_at = timezone.now()
            
            # Handle PDF upload based on format
            if reference.format == 'PDF':
                new_file = request.FILES.get('new_pdf_file')
                selected_media_id = request.POST.get('selected_media_id')
                
                if new_file:
                    # Upload new PDF to MediaLibrary
                    media = MediaLibrary()
                    media.file_name = new_file.name
                    media.file_path = new_file
                    media.file_type = new_file.content_type
                    media.file_size = str(new_file.size)
                    media.media_type = 'document'
                    media.title = form.cleaned_data['title']
                    media.created_by = request.user
                    media.updated_by = request.user
                    media.thumb_file_path = 'uploads/thumbs/pdf-thumb.png'
                    media.slider_file_path = ''
                    media.save()
                    
                    reference.reference_file = media
                    
                elif selected_media_id:
                    # Link existing media
                    reference.reference_file_id = int(selected_media_id)
                
                # Clear reference_note for PDF format
                reference.reference_note = None
                
            elif reference.format == 'note':
                # Clear reference_file for note format
                reference.reference_file = None
            
            reference.save()
            messages.success(request, 'Reference updated successfully!')
            return redirect('reference_list')
        else:
            messages.error(request, 'Please correct the errors below.')
    else:
        form = BookReferenceForm(instance=reference)
    
    file_exists = False
    if reference.reference_file and reference.reference_file.file_path:
        try:
            file_exists = reference.reference_file.file_path.storage.exists(reference.reference_file.file_path.name)
        except Exception:
            file_exists = False
    
    return render(request, 'admin/references/reference_form.html', {
        'form': form,
        'action': 'Update',
        'reference': reference,
        'file_exists': file_exists
    })

@login_required
def reference_view(request, reference_id):
    """View reference details"""
    reference = get_object_or_404(
        BookReferences.objects.select_related(
            'created_by', 
            'updated_by', 
            'reference_file',
        ),
        id=reference_id,
        deleted_at__isnull=True
    )
    
    file_exists = False
    if reference.reference_file and reference.reference_file.file_path:
        try:
            file_exists = reference.reference_file.file_path.storage.exists(reference.reference_file.file_path.name)
        except Exception:
            file_exists = False
            
    return render(request, 'admin/references/reference_view.html', {
        'reference': reference,
        'file_exists': file_exists
    })

def get_media_library_pdfs(request):
    """AJAX endpoint to get all PDFs from media library"""
    media_list = MediaLibrary.objects.filter(
        file_type__in=['application/pdf', 'pdf'],
        deleted_at__isnull=True
    ).order_by('-created_at')
    
    pdfs = []
    for media in media_list:
        try:
            exists = media.file_path.storage.exists(media.file_path.name)
        except Exception:
            exists = False
            
        pdfs.append({
            'id': media.id,
            'file_name': media.file_name,
            'title': media.title,
            'file_size': media.file_size,
            'url': media.file_path.url if (media.file_path and exists) else '',
            'exists': exists
        })
        
    return JsonResponse({
        'pdfs': pdfs
    })

@login_required
def reference_delete(request, reference_id):
    """Soft delete reference"""
    reference = get_object_or_404(BookReferences, id=reference_id, deleted_at__isnull=True)
    reference.deleted_at = timezone.now()
    reference.save()
    messages.success(request, 'Reference deleted successfully!')
    return redirect('reference_list')

# supports 

@login_required
def support_list(request):
    """List all support tickets"""
    support = Support.objects.filter(
        deleted_at__isnull=True
    ).select_related('created_by').order_by('-id')
    
    return render(request, 'admin/supports/support_list.html', {
        'support': support
    })

@login_required
def support_view(request, support_id):
    """View support ticket details"""
    support = get_object_or_404(Support, id=support_id)
    replies = support.replies.filter(deleted_at__isnull=True).order_by('created_at')
    
    if request.method == 'POST':
        doubt_answer = request.POST.get('doubt_answer')
        if doubt_answer:
            SupportReplies.objects.create(
                support=support,
                doubt_answer=doubt_answer,
                created_by=request.user,
                updated_by=request.user
            )
            
            # Update status to in_progress if it's currently open or pending
            if support.status in ['open', 'pending']:
                support.status = 'in_progress'
                support.save()
                
            messages.success(request, 'Reply added successfully!')
            return redirect('support_view', support_id=support_id)
    
    context = {
        'support': support,
        'replies': replies,
    }
    return render(request, 'admin/supports/support_view.html', context)

@login_required
def support_reply_delete(request, pk):
    reply = get_object_or_404(SupportReplies, id=pk)
    support_id = reply.support.id
    
    if request.method == 'POST':
        from django.utils import timezone
        reply.deleted_at = timezone.now()
        reply.save()
        messages.success(request, 'Reply deleted successfully!')
    
    return redirect('support_view', support_id=support_id)

@login_required
def support_delete(request, support_id):
    """Soft delete support ticket"""
    try:
        support = get_object_or_404(Support, id=support_id, deleted_at__isnull=True)
        support.deleted_at = timezone.now()
        support.save()
        
        messages.success(request, 'Support ticket deleted successfully!')
        return redirect('support_list')
    except Exception as e:
        messages.error(request, f'Error deleting support ticket: {str(e)}')
        return redirect('support_list')
    
#uploads

@login_required
def uploads_list(request):
    uploads = Uploads.objects.select_related(
        "subject", "subject__branches", "video_id__youtube", "video_id__media", "youtube", "media", "created_by"
    ).order_by("-id")

    context = {"uploads": uploads}
    return render(request, "admin/uploads/uploads_list.html", context)

@login_required
def uploads_create(request):
    if request.method == "POST":
        form = UploadForm(request.POST)
        if form.is_valid():
            upload = form.save(commit=False)
            upload.created_by = request.user
            upload.updated_by = request.user
            upload.save()
            messages.success(request, "Upload created successfully.")
            return redirect("uploads_list")
        else:
             messages.error(request, "Please correct the errors below.")
    else:
        form = UploadForm()

    return render(request, "admin/uploads/uploads_form.html", {
        "form": form,
        "title": "Add Upload",
    })

@login_required
def uploads_edit(request, id):
    upload = get_object_or_404(Uploads, id=id)

    if request.method == "POST":
        form = UploadForm(request.POST, instance=upload)
        if form.is_valid():
            upload = form.save(commit=False)
            upload.updated_by = request.user
            upload.save()
            messages.success(request, "Upload updated successfully.")
            return redirect("uploads_list")
        messages.error(request, "Please correct the errors below.")
    else:
        form = UploadForm(instance=upload)

    return render(request, "admin/uploads/uploads_form.html", {
        "form": form,
        "title": "Edit Upload",
        "upload": upload,
    })

@login_required
def uploads_view(request, id):
    upload = get_object_or_404(
        Uploads.objects.select_related(
            "subject", "subject__branches", "video_id__youtube", "video_id__media",
            "youtube", "media", "created_by", "updated_by",
        ),
        id=id,
    )
    return render(request, "admin/uploads/uploads_view.html", {
        "upload": upload
    })

@login_required
def uploads_delete(request, id):
    upload = get_object_or_404(Uploads, id=id)
    upload.delete()
    messages.success(request, "Upload deleted successfully.")
    return redirect("uploads_list")

# payments 

def sync_retest_payments_in_db():
    try:
        from home.models import Payments, StudentsExams
        retest_exams = StudentsExams.objects.filter(is_retest=True, retest_fee__gt=0, deleted_at__isnull=True).select_related('student', 'exam')
        for re in retest_exams:
            payment_code = f"RETEST-{re.id}"
            payment = Payments.objects.filter(code=payment_code).first()
            if not payment:
                Payments.objects.create(
                    code=payment_code,
                    name=re.student.get_full_name(),
                    email=re.student.email or '',
                    phone=re.student.phone_number or '',
                    person_group="student",
                    amount=re.retest_fee,
                    message=f"Retest payment for exam: {re.exam.exam_name}",
                    is_paid=re.retest_paid,
                    student=re.student,
                )
            else:
                # Synchronize if out of sync (preserve admin-adjusted/discounted amounts)
                changed = False
                msg = payment.message or ""
                is_admin_adjusted = ("Discount applied:" in msg) or ("Added $" in msg)
                if not is_admin_adjusted and payment.amount != re.retest_fee:
                    payment.amount = re.retest_fee
                    changed = True
                if payment.is_paid != re.retest_paid:
                    payment.is_paid = re.retest_paid
                    changed = True
                if changed:
                    payment.save()
    except Exception as e:
        logger.error(f"Error in sync_retest_payments_in_db: {e}")

@login_required
def payment_dashboard(request):
    sync_retest_payments_in_db()
    today = datetime.now().date()
    start_date_str = request.GET.get('start_date')
    end_date_str = request.GET.get('end_date')
    preset = request.GET.get('preset', 'this_month')

    if start_date_str or end_date_str:
        preset = 'custom'
        if start_date_str:
            try:
                start_date = datetime.strptime(start_date_str, '%Y-%m-%d').date()
            except ValueError:
                start_date = today.replace(day=1)
        else:
            start_date = today.replace(day=1)
        if end_date_str:
            try:
                end_date = datetime.strptime(end_date_str, '%Y-%m-%d').date()
            except ValueError:
                end_date = today
        else:
            end_date = today
    else:
        if preset == 'last_30_days':
            start_date = today - timedelta(days=30)
            end_date = today
        elif preset == 'last_month':
            last_month_end = today.replace(day=1) - timedelta(days=1)
            start_date = last_month_end.replace(day=1)
            end_date = last_month_end
        elif preset == 'this_year':
            start_date = today.replace(month=1, day=1)
            end_date = today
        elif preset == 'all_time':
            first_pay = Payments.objects.filter(deleted_at__isnull=True).order_by('created_at').first()
            start_date = first_pay.created_at.date() if first_pay and first_pay.created_at else today - timedelta(days=365)
            end_date = today
        else:
            preset = 'this_month'
            start_date = today.replace(day=1)
            end_date = today

    payments_query = Payments.objects.filter(
        deleted_at__isnull=True,
        created_at__date__gte=start_date,
        created_at__date__lte=end_date
    )

    # Paid payments
    paid_payments = payments_query.filter(is_paid=True)
    total_paid_amount = paid_payments.aggregate(Sum('amount'))['amount__sum'] or 0
    total_paid_count = paid_payments.count()
    
    # Unpaid/Pending payments
    unpaid_payments = payments_query.filter(is_paid=False)
    total_pending_amount = unpaid_payments.aggregate(Sum('amount'))['amount__sum'] or 0
    total_pending_count = unpaid_payments.count()
    
    # Average payment value
    avg_payment_value = round(float(total_paid_amount) / total_paid_count, 2) if total_paid_count > 0 else 0

    # Course-wise Payments
    course_groups = paid_payments.values(
        'student__course_applied__id',
        'student__course_applied__course_name',
        'student__course_applied__course_code'
    ).annotate(
        total_amount=Sum('amount'),
        payment_count=Count('id')
    ).order_by('-total_amount')
    
    course_wise = []
    for cg in course_groups:
        c_id = cg['student__course_applied__id']
        c_name = cg['student__course_applied__course_name'] or "Other / Administrative"
        c_code = cg['student__course_applied__course_code'] or "N/A"
        
        course_wise.append({
            'course_id': c_id,
            'course_name': c_name,
            'course_code': c_code,
            'total_amount': float(cg['total_amount'] or 0),
            'payment_count': cg['payment_count']
        })

    # Church-wise / Church User Payments
    paid_payments_detail = paid_payments.select_related(
        'church_admin',
        'student__user__church_admin'
    )
    
    church_groups = {}
    for pay in paid_payments_detail:
        church_obj = None
        if pay.church_admin:
            church_obj = pay.church_admin
        elif pay.student and pay.student.user and pay.student.user.church_admin:
            church_obj = pay.student.user.church_admin
        
        c_id = church_obj.id if church_obj else None
        c_name = church_obj.name_of_church if church_obj else "Independent Students"
        c_pastor = church_obj.name_of_paster if church_obj else "N/A"
        
        if c_id not in church_groups:
            church_groups[c_id] = {
                'church_id': c_id,
                'church_name': c_name,
                'pastor_name': c_pastor,
                'total_amount': 0.0,
                'payment_count': 0
            }
        
        church_groups[c_id]['total_amount'] += float(pay.amount or 0)
        church_groups[c_id]['payment_count'] += 1
        
    church_wise = sorted(church_groups.values(), key=lambda x: x['total_amount'], reverse=True)

    # Date-wise payments (Daily collection trend & User Trend)
    daily_payments = paid_payments.values('created_at__date').annotate(
        total_amount=Sum('amount'),
        payment_count=Count('id'),
        unique_users=Count('student', distinct=True)
    ).order_by('created_at__date')
    
    trend_labels = []
    trend_amounts = []
    trend_counts = []
    trend_users = []
    
    for dp in daily_payments:
        date_str = dp['created_at__date'].strftime('%Y-%m-%d')
        trend_labels.append(date_str)
        trend_amounts.append(float(dp['total_amount'] or 0))
        trend_counts.append(dp['payment_count'])
        trend_users.append(dp['unique_users'])

    chart_data = {
        'labels': trend_labels,
        'amounts': trend_amounts,
        'counts': trend_counts,
        'users': trend_users
    }
    chart_data_json = json.dumps(chart_data)
    filtered_payments = payments_query.order_by('-id')

    context = {
        'start_date': start_date.strftime('%Y-%m-%d'),
        'end_date': end_date.strftime('%Y-%m-%d'),
        'preset': preset,
        'total_paid_amount': total_paid_amount,
        'total_paid_count': total_paid_count,
        'total_pending_amount': total_pending_amount,
        'total_pending_count': total_pending_count,
        'avg_payment_value': avg_payment_value,
        'course_wise': course_wise,
        'church_wise': church_wise,
        'chart_data_json': chart_data_json,
        'payments': filtered_payments,
        'page_title': 'Payment Analytics Dashboard'
    }

    return render(request, "admin/payments/payments_dashboard.html", context)

# Where a payment came from, in the order the KPI cards show them.
PAYMENT_SOURCES = (
    ("student", "Student (logged in)", "fa-user-graduate"),
    ("guest", "Guest / Donor", "fa-user"),
    ("applicant", "Applicant", "fa-file-signature"),
    ("church", "Church", "fa-church"),
    ("fee_plan", "Installment plan", "fa-calendar-check"),
    ("admin", "Recorded by admin", "fa-user-shield"),
)
PAYMENT_SOURCE_LABELS = {key: label for key, label, _ in PAYMENT_SOURCES}


def _payment_source(p):
    """Bucket one payment by who paid and through which form."""
    code = (p.code or "").upper()
    group = (p.person_group or "").strip().lower()
    if code == "FEE_PLAN":
        return "fee_plan"
    if code == "ADMIN_FEE":
        return "admin"
    if p.church_admin_id or group in ("church", "church_admin"):
        return "church"
    if group == "applicant":
        return "applicant"
    if p.student_id or group == "student":
        return "student"
    return "guest"


def _payment_type_label(p):
    """What the payment was for, read from its code."""
    code = (p.code or "").upper()
    if code.startswith("RETEST-"):
        return "Exam retest"
    return {
        "FEE_PLAN": "Installment",
        "ADMIN_FEE": "Offline payment",
        "STUDENT_PAY": "Online payment",
        "GUEST_PAY": "Online payment",
    }.get(code, "")


def _payment_status(p):
    if p.is_paid:
        return "paid"
    if p.is_proof_pending:
        return "verify"
    return "pending"


def _payment_source_q():
    """One DB filter per source, mirroring _payment_source(): each excludes the sources before it."""
    from django.db.models import Q
    rules = [
        ("fee_plan", Q(code__iexact="FEE_PLAN")),
        ("admin", Q(code__iexact="ADMIN_FEE")),
        ("church", Q(church_admin__isnull=False) | Q(person_group__iexact="church") | Q(person_group__iexact="church_admin")),
        ("applicant", Q(person_group__iexact="applicant")),
        ("student", Q(student__isnull=False) | Q(person_group__iexact="student")),
    ]
    out, earlier = {}, Q()
    for key, rule in rules:
        out[key] = rule & ~earlier if earlier else rule
        earlier = earlier | rule
    out["guest"] = ~earlier
    return out


def _payment_status_q():
    from django.db.models import Q
    no_proof = Q(zelle_screenshot__isnull=True) | Q(zelle_screenshot="")
    return {
        "paid": Q(is_paid=True),
        "verify": Q(is_paid=False) & ~no_proof,
        "pending": Q(is_paid=False) & no_proof,
    }


@login_required
def payments_list(request):
    from django.db.models import Count, Sum
    sync_retest_payments_in_db()
    base = Payments.objects.filter(deleted_at__isnull=True)
    source_q = _payment_source_q()
    status_q = _payment_status_q()

    # Every KPI in one query: a count and a collected total per source, plus the status counts.
    aggs = {"all_count": Count("id"), "all_paid": Sum("amount", filter=status_q["paid"]),
            "pending_amount": Sum("amount", filter=~status_q["paid"])}
    for key in source_q:
        aggs[f"{key}_count"] = Count("id", filter=source_q[key])
        aggs[f"{key}_paid"] = Sum("amount", filter=source_q[key] & status_q["paid"])
    for key in status_q:
        aggs[f"st_{key}"] = Count("id", filter=status_q[key])
    totals = base.aggregate(**aggs)

    zero = 0
    kpis = [{"key": "all", "label": "All payments", "icon": "fa-layer-group",
             "count": totals["all_count"], "paid": totals["all_paid"] or zero}]
    kpis += [{"key": key, "label": label, "icon": icon,
              "count": totals[f"{key}_count"], "paid": totals[f"{key}_paid"] or zero}
             for key, label, icon in PAYMENT_SOURCES]
    status_counts = {key: totals[f"st_{key}"] for key in status_q}

    source_filter = request.GET.get("source", "all")
    if source_filter not in {k["key"] for k in kpis}:
        source_filter = "all"
    status_filter = request.GET.get("status", "all")
    if status_filter not in ("all", *status_q):
        status_filter = "all"
    try:
        start_page = max(int(request.GET.get("page", 1)), 1)
    except ValueError:
        start_page = 1

    return render(request, "admin/payments/payments_list.html", {
        "kpis": kpis,
        "total_count": totals["all_count"],
        "status_counts": status_counts,
        "total_paid": totals["all_paid"] or zero,
        "pending_amount": totals["pending_amount"] or zero,
        "source_filter": source_filter,
        "status_filter": status_filter,
        "start_page": start_page,
    })


def _payment_row(p):
    """The cells of one payments-table row, as HTML for DataTables."""
    from django.utils.html import format_html
    from django.utils.safestring import mark_safe
    view_url = reverse("payments_view", args=[p.id])
    delete_url = reverse("payments_delete", args=[p.id])

    contact = p.email or ""
    if p.phone:
        contact = f"{contact} · {p.phone}" if contact else p.phone
    payer = format_html('<a href="{}" class="p-name">{}</a><div class="p-sub">{}</div>', view_url, p.name or "—", contact)
    student = p.student if p.student_id else None  # None too when the FK points at a deleted student
    if student is not None:
        sid = f" · {student.student_id}" if student.student_id else ""
        payer += format_html(
            '<a href="{}" class="p-link" title="Open student profile"><i class="fas fa-user-graduate"></i> {}{}</a>',
            reverse("student_detail", args=[student.pk]), str(student), sid,
        )

    source = _payment_source(p)
    type_label = _payment_type_label(p)
    source_html = format_html('<span class="src k-{}">{}</span>', source, PAYMENT_SOURCE_LABELS[source])
    if type_label:
        source_html += format_html('<span class="p-type">{}</span>', type_label)

    status = _payment_status(p)
    status_text = {"paid": "Paid", "verify": "Verify proof", "pending": "Pending"}[status]
    status_html = format_html('<span class="st st-{}">{}</span><span class="p-method">{}</span>',
                              status, status_text, p.payment_method_label)

    date_html = format_html('<div class="p-date">{}', p.created_at.strftime("%b %d, %Y") if p.created_at else "—")
    if p.is_paid and p.updated_at:
        date_html += format_html("<small>Paid {}</small>", p.updated_at.strftime("%b %d, %Y"))
    date_html += mark_safe("</div>")

    actions = format_html(
        '<div class="row-actions">'
        '<a href="{}" class="ra-btn ra-view" title="View payment" aria-label="View payment {}"><i class="fas fa-eye"></i></a>'
        '<button type="submit" class="ra-btn ra-del" formaction="{}" title="Delete payment" aria-label="Delete payment {}" '
        'data-name="{}"><i class="fas fa-trash"></i></button></div>',
        view_url, p.id, delete_url, p.id, p.name or "this payer",
    )

    return {
        "id": p.id,
        "check": format_html('<input type="checkbox" name="ids" class="bulk-checkbox" value="{}" aria-label="Select payment {}">', p.id, p.id),
        "payer": payer,
        "source": source_html,
        "amount": f"${p.amount:,.2f}" if p.amount else "—",
        "status": status_html,
        "date": date_html,
        "actions": actions,
    }


@login_required
def payments_datatable(request):
    """Server-side paging for the payments table: filter, search, sort and slice in the database."""
    from django.db.models import Q
    from django.http import JsonResponse

    def _int(name, default):
        try:
            return int(request.GET.get(name, default))
        except (TypeError, ValueError):
            return default

    draw = _int("draw", 1)
    start = max(_int("start", 0), 0)
    length = min(max(_int("length", 25), 1), 100)

    base = Payments.objects.filter(deleted_at__isnull=True)
    qs = base
    source = request.GET.get("source", "all")
    source_q = _payment_source_q()
    if source in source_q:
        qs = qs.filter(source_q[source])
    status = request.GET.get("status", "all")
    status_q = _payment_status_q()
    if status in status_q:
        qs = qs.filter(status_q[status])
    records_total = qs.count()  # total in the current view, before the search box

    term = (request.GET.get("search[value]") or "").strip()
    if term:
        qs = qs.filter(
            Q(name__icontains=term) | Q(email__icontains=term) | Q(phone__icontains=term)
            | Q(code__icontains=term) | Q(payment_method__icontains=term)
            | Q(student__student_id__icontains=term) | Q(student__first_name__icontains=term)
            | Q(student__last_name__icontains=term) | Q(zelle_reference__icontains=term)
        )
    records_filtered = qs.count() if term else records_total

    order_fields = {1: "name", 3: "amount", 4: "is_paid", 5: "created_at"}
    col = _int("order[0][column]", -1)
    if col in order_fields:
        field = order_fields[col]
        if request.GET.get("order[0][dir]") == "desc":
            field = "-" + field
        qs = qs.order_by(field, "-id")
    else:
        qs = qs.order_by("-id")  # newest first

    page = qs.select_related("student")[start:start + length]
    return JsonResponse({
        "draw": draw,
        "recordsTotal": records_total,
        "recordsFiltered": records_filtered,
        "data": [_payment_row(p) for p in page],
    })

@login_required
def payments_view(request, id):
    payment = get_object_or_404(
        Payments.objects.select_related("student", "church_admin", "subjects_id", "fee_account"),
        id=id, deleted_at__isnull=True,
    )
    # determine a sensible "paid date" — we use updated_at if the record is marked paid, otherwise -
    paid_date = payment.updated_at if payment.is_paid else None
    source = _payment_source(payment)

    # The student this payment belongs to: linked directly, or through its installment plan.
    student = payment.student or (payment.fee_account.student if payment.fee_account_id else None)

    line_items = list(payment.subjects.select_related("subject").all())
    allocations = list(
        payment.installment_allocations.select_related("installment").order_by("installment__sequence")
    )

    # Other payments by the same student, so the admin can jump between them.
    related_payments = []
    if student:
        related_payments = list(
            Payments.objects.filter(student=student, deleted_at__isnull=True)
            .exclude(id=payment.id).order_by("-id")[:8]
        )

    return render(request, "admin/payments/payments_view.html", {
        "payment": payment,
        "paid_date": paid_date,
        "source": source,
        "source_label": PAYMENT_SOURCE_LABELS[source],
        "type_label": _payment_type_label(payment),
        "status_key": _payment_status(payment),
        "student": student,
        "line_items": line_items,
        "allocations": allocations,
        "related_payments": related_payments,
    })

@login_required
def payments_delete(request, id):
    payment = get_object_or_404(Payments, id=id, deleted_at__isnull=True)
    # soft-delete: set deleted_at so other parts of app that check deleted_at stay consistent
    payment.deleted_at = timezone.now()
    payment.save()
    messages.success(request, "Payment deleted successfully.")
    return redirect("payments_list")

@login_required
def users_list(request):
    user_type = request.GET.get('type')
    if user_type == 'church':
        from home.models import Students
        qs = Students.objects.filter(user__church_admin__isnull=False).select_related('user', 'user__church_admin').order_by("-id")
        
        try:
            per_page = int(request.GET.get("per_page", 25))
        except ValueError:
            per_page = 25
        if per_page <= 0:
            per_page = 25

        paginator = Paginator(qs, per_page)
        page = request.GET.get("page", 1)
        try:
            page_obj = paginator.page(page)
        except PageNotAnInteger:
            page_obj = paginator.page(1)
        except EmptyPage:
            page_obj = paginator.page(paginator.num_pages)

        get_params = request.GET.copy()
        if "page" in get_params:
            del get_params["page"]
        querystring = get_params.urlencode()

        context = {
            "page_obj": page_obj,
            "paginator": paginator,
            "is_paginated": page_obj.has_other_pages(),
            "per_page": per_page,
            "querystring": querystring,
            "page_title": "Church Users",
        }
        return render(request, "admin/users/church_students_list.html", context)
    else:
        base_qs = Users.objects.filter(deleted_at__isnull=True, church_admin__isnull=True)
        page_title = "Normal Users"

        # ---- Role KPIs (counts per role, on the same base set as the list) ----
        role_counts = {
            row["user_roles__role_id"]: row["c"]
            for row in base_qs.filter(user_roles__isnull=False)
            .values("user_roles__role_id")
            .annotate(c=Count("id", distinct=True))
        }
        role_icons = {
            "admin": ("fa-user-shield", "purple"),
            "assistant admin": ("fa-user-cog", "blue"),
            "teacher": ("fa-chalkboard-teacher", "yellow"),
            "student": ("fa-user-graduate", "blue"),
            "church user": ("fa-church", "pink"),
            "guest": ("fa-user-clock", "yellow"),
            "content manager": ("fa-edit", "purple"),
        }
        all_roles = Roles.objects.filter(deleted_at__isnull=True).order_by("id")
        role_kpis = []
        for r in all_roles:
            icon, color = role_icons.get((r.name or "").strip().lower(), ("fa-user-tag", "blue"))
            role_kpis.append({
                "id": r.id,
                "name": r.name,
                "count": role_counts.get(r.id, 0),
                "icon": icon,
                "color": color,
            })
        total_users_count = base_qs.count()
        no_role_count = base_qs.filter(user_roles__isnull=True).count()

        # ---- Role filter ----
        qs = base_qs
        selected_role = (request.GET.get("role") or "").strip()
        selected_role_name = ""
        if selected_role == "none":
            qs = qs.filter(user_roles__isnull=True)
            selected_role_name = "No Role"
        elif selected_role.isdigit():
            qs = qs.filter(user_roles__role_id=int(selected_role)).distinct()
            selected_role_name = next((k["name"] for k in role_kpis if str(k["id"]) == selected_role), "")
        else:
            selected_role = ""

        # ---- Search ----
        search_q = (request.GET.get("q") or "").strip()
        if search_q:
            qs = qs.filter(Q(name__icontains=search_q) | Q(username__icontains=search_q) | Q(email__icontains=search_q))

        # ---- Sorting ----
        sort = request.GET.get("sort") or "newest"
        sort_map = {
            "newest": ["-id"],
            "oldest": ["id"],
            "name": ["name", "id"],
            "name_desc": ["-name", "-id"],
            "role": [],
            "role_desc": [],
        }
        if sort not in sort_map:
            sort = "newest"
        if sort.startswith("role"):
            from django.db.models import F, Min
            qs = qs.annotate(first_role_name=Min("user_roles__role__name"))
            role_order = F("first_role_name").asc(nulls_last=True) if sort == "role" else F("first_role_name").desc(nulls_last=True)
            qs = qs.order_by(role_order, "name")
        else:
            qs = qs.order_by(*sort_map[sort])

        qs = qs.prefetch_related("user_roles__role")

        try:
            per_page = int(request.GET.get("per_page", 25))
        except ValueError:
            per_page = 25
        if per_page <= 0:
            per_page = 25

        paginator = Paginator(qs, per_page)
        page = request.GET.get("page", 1)
        try:
            page_obj = paginator.page(page)
        except PageNotAnInteger:
            page_obj = paginator.page(1)
        except EmptyPage:
            page_obj = paginator.page(paginator.num_pages)

        get_params = request.GET.copy()
        if "page" in get_params:
            del get_params["page"]
        querystring = get_params.urlencode()

        context = {
            "page_obj": page_obj,
            "paginator": paginator,
            "is_paginated": page_obj.has_other_pages(),
            "per_page": per_page,
            "querystring": querystring,
            "page_title": page_title,
            "role_kpis": role_kpis,
            "total_users_count": total_users_count,
            "no_role_count": no_role_count,
            "selected_role": selected_role,
            "selected_role_name": selected_role_name,
            "sort": sort,
            "search_q": search_q,
        }
        return render(request, "admin/users/users_list.html", context)

@login_required
def users_create(request):
    if request.method == 'POST':
        try:
            name = request.POST.get('name')
            username = request.POST.get('username')
            email = request.POST.get('email')
            password = request.POST.get('password')
            role_id = request.POST.get('role')

            if not all([name, username, email, password, role_id]):
                messages.error(request, 'All fields are required.')
                return redirect('users_create')

            if Users.objects.filter(email=email).exists():
                messages.error(request, 'Email already exists.')
                return redirect('users_create')

            if Users.objects.filter(username=username).exists():
                messages.error(request, 'Username already exists.')
                return redirect('users_create')

            with transaction.atomic():
                user = Users.objects.create_user(
                    email=email,
                    username=username,
                    password=password,
                    name=name,
                    created_at=timezone.now(),
                    updated_at=timezone.now(),
                    is_active=True
                )
                
                role = Roles.objects.get(id=role_id)
                RoleUsers.objects.create(user=user, role=role)

            messages.success(request, 'User created successfully.')
            return redirect('users_list')

        except Exception as e:
            messages.error(request, f'Error creating user: {str(e)}')
            return redirect('users_create')

    roles = Roles.objects.filter(deleted_at__isnull=True)
    return render(request, "admin/users/users_create.html", {'roles': roles})

@login_required
def users_edit(request, id):
    user_edit = get_object_or_404(Users, id=id, deleted_at__isnull=True)
    
    # Get current role
    try:
        current_role = user_edit.user_roles.first().role
        current_role_id = current_role.id if current_role else None
    except Exception:
        current_role_id = None

    if request.method == 'POST':
        name = request.POST.get('name')
        username = request.POST.get('username')
        email = request.POST.get('email')
        password = request.POST.get('password')
        role_id = request.POST.get('role')
        is_active = request.POST.get('is_active') == 'true'

        if not all([name, username, email, role_id]):
            messages.error(request, 'Name, Username, Email and Role are required.')
            return redirect('users_edit', id=id)

        # Check unique email/username excluding current user
        if Users.objects.filter(email=email).exclude(id=id).exists():
            messages.error(request, 'Email already exists.')
            return redirect('users_edit', id=id)

        if Users.objects.filter(username=username).exclude(id=id).exists():
            messages.error(request, 'Username already exists.')
            return redirect('users_edit', id=id)

        try:
            with transaction.atomic():
                user_edit.name = name
                user_edit.username = username
                user_edit.email = email
                user_edit.is_active = is_active
                if password:
                    user_edit.set_password(password)
                user_edit.updated_at = timezone.now()
                user_edit.save()
                
                # Update role
                role = Roles.objects.get(id=role_id)
                RoleUsers.objects.filter(user=user_edit).delete()
                RoleUsers.objects.create(user=user_edit, role=role)

            messages.success(request, 'User updated successfully.')
            return redirect('users_list')

        except Exception as e:
            messages.error(request, f'Error updating user: {str(e)}')
            return redirect('users_edit', id=id)

    roles = Roles.objects.filter(deleted_at__isnull=True)
    return render(request, "admin/users/users_edit.html", {
        'user_edit': user_edit,
        'roles': roles,
        'current_role_id': current_role_id
    })

@login_required
def users_view(request, id):
    user = get_object_or_404(
        Users.objects.select_related('church_admin'), id=id, deleted_at__isnull=True
    )
    # Records this login account is linked to, so the page can jump to them.
    linked_students = list(
        Students.objects.filter(user=user)
        .select_related('course_applied')
        .order_by('-id')
    )
    linked_staff = Staffs.objects.filter(user=user, deleted_at__isnull=True).first()
    roles = [ur.role.name for ur in user.user_roles.select_related('role') if ur.role]
    # Churches this user administers (their student record is the church's primary admin).
    managed_churches = list(
        ChurchAdmins.objects.filter(student__user=user, deleted_at__isnull=True).order_by('-id')
    )
    return render(request, "admin/users/users_view.html", {
        "user": user,
        "linked_students": linked_students,
        "primary_student": linked_students[0] if linked_students else None,
        "linked_staff": linked_staff,
        "roles": roles,
        "managed_churches": managed_churches,
        "now": timezone.now(),
    })

@login_required
def users_delete(request, id):
    user = get_object_or_404(Users, id=id, deleted_at__isnull=True)
    user.deleted_at = timezone.now()  # Soft delete
    user.is_active = False
    user.save()
    messages.success(request, "User deleted successfully.")
    return redirect("users_list")

# Church Login Codes

@login_required
def church_code_list(request):
    """List all church login codes"""
    codes = ChurchLoginCodeSettings.objects.filter(deleted_at__isnull=True).order_by('-id')
    return render(request, 'admin/church_codes/church_code_list.html', {
        'codes': codes,
        'page_title': 'Church Login Codes'
    })

@login_required
def church_code_create(request):
    """Create new church login code"""
    if request.method == 'POST':
        form = ChurchLoginCodeSettingsForm(request.POST)
        if form.is_valid():
            code = form.save(commit=False)
            code.created_at = timezone.now()
            # code.created_by = request.user # If model has this field
            # code.updated_by = request.user
            code.save()
            messages.success(request, 'Church Login Code created successfully!')
            return redirect('church_code_list')
        else:
            messages.error(request, 'Please correct the errors below.')
    else:
        form = ChurchLoginCodeSettingsForm()
    
    return render(request, 'admin/church_codes/church_code_form.html', {
        'form': form,
        'page_title': 'Create Church Login Code',
        'action': 'Create'
    })

@login_required
def church_code_edit(request, code_id):
    """Edit church login code"""
    code = get_object_or_404(ChurchLoginCodeSettings, id=code_id, deleted_at__isnull=True)
    
    if request.method == 'POST':
        form = ChurchLoginCodeSettingsForm(request.POST, instance=code)
        if form.is_valid():
            code = form.save(commit=False)
            code.updated_at = timezone.now()
            # code.updated_by = request.user
            code.save()
            messages.success(request, 'Church Login Code updated successfully!')
            return redirect('church_code_list')
        else:
            messages.error(request, 'Please correct the errors below.')
    else:
        form = ChurchLoginCodeSettingsForm(instance=code)
    
    return render(request, 'admin/church_codes/church_code_form.html', {
        'form': form,
        'page_title': 'Edit Church Login Code',
        'code': code,
        'action': 'Update'
    })

@login_required
def church_code_delete(request, code_id):
    """Soft delete church login code"""
    code = get_object_or_404(ChurchLoginCodeSettings, id=code_id, deleted_at__isnull=True)
    code.deleted_at = timezone.now()
    code.save()
    messages.success(request, 'Church Login Code deleted successfully!')
    return redirect('church_code_list')

# Church Admins

@login_required
def church_admin_list(request):
    """List all church admins"""
    admins = ChurchAdmins.objects.filter(deleted_at__isnull=True).order_by('-id')
    return render(request, 'admin/church_admins/church_admin_list.html', {
        'admins': admins,
        'page_title': 'Church Admins'
    })

@login_required
def church_admin_create(request):
    """Create new church admin"""
    if request.method == 'POST':
        form = ChurchAdminForm(request.POST)
        if form.is_valid():
            admin = form.save(commit=False)
            admin.created_at = timezone.now()
            
            # Auto-generate code
            # Format: CH-TIMESTAMP-RANDOM
            timestamp = timezone.now().strftime('%Y%m%d%H%M%S')
            admin.code = f"CH-{timestamp}"
            
            admin.save()
            messages.success(request, 'Church Admin created successfully!')
            return redirect('church_admin_list')
        else:
            messages.error(request, 'Please correct the errors below.')
    else:
        form = ChurchAdminForm()
    
    return render(request, 'admin/church_admins/church_admin_form.html', {
        'form': form,
        'page_title': 'Create Church Admin',
        'action': 'Create'
    })

@login_required
def church_admin_delete(request, admin_id):
    """Soft delete church admin"""
    admin = get_object_or_404(ChurchAdmins, id=admin_id, deleted_at__isnull=True)
    admin.deleted_at = timezone.now()
    admin.save()
    messages.success(request, 'Church Admin deleted successfully!')
    return redirect('church_admin_list')

# ============= CHURCH CODES USAGE VIEWS =============

@login_required

def church_codes_usage_list(request):

    """List of Church Admins using codes"""

    per_page = int(request.GET.get('per_page', 10))

    page_number = request.GET.get('page')

    # Filter for active records

    admins = ChurchAdmins.objects.filter(deleted_at__isnull=True).select_related(

        'church_code', 

        'church_code__branches',

        'student'

    ).order_by('-id')

    paginator = Paginator(admins, per_page)

    page_obj = paginator.get_page(page_number)

    context = {

        'page_obj': page_obj,

        'per_page': per_page,

        'page_title': 'Church Admins'

    }

    return render(request, "admin/church_codes/list.html", context)

@login_required
def church_codes_usage_view(request, admin_id):
    """Detailed view for a single Church Admin"""
    
    admin = get_object_or_404(
        ChurchAdmins.objects.select_related('church_code', 'church_code__branches', 'student'), 
        id=admin_id, 
        deleted_at__isnull=True
    )
    
    # Attempt to fetch the associated user login info
    user_info = Users.objects.filter(church_admin=admin, deleted_at__isnull=True).first()
    
    # Fetch registered users linked to this admin, excluding the admin's own student record
    registered_students = Students.objects.filter(
        user__church_admin=admin,
        user__deleted_at__isnull=True
    ).select_related('user')
    
    if admin.student:
        registered_students = registered_students.exclude(id=admin.student.id)
        
    registered_students = registered_students.order_by('-created_at')
    
    context = {
        'admin': admin,
        'user_info': user_info,
        'registered_students': registered_students,
        'page_title': 'View Church Admin'
    }
    
    return render(request, "admin/church_codes/view.html", context)


@login_required

def church_codes_usage_delete(request, admin_id):

    """Soft delete church admin usage"""

    try:

        admin = get_object_or_404(ChurchAdmins, id=admin_id, deleted_at__isnull=True)

        admin.deleted_at = timezone.now()

        admin.save()

        messages.success(request, "Church Admin deleted successfully.")

    except Exception as e:

        messages.error(request, f"Error deleting Church Admin: {str(e)}")

    return redirect('church_codes_usage_list')


@login_required
def church_admin_toggle_payment(request, admin_id):
    """Toggle payment status (paid/waived) for a church admin"""
    try:
        admin = get_object_or_404(ChurchAdmins, id=admin_id, deleted_at__isnull=True)
        admin.is_paid = not admin.is_paid
        admin.save()
        status = "Paid/Waived" if admin.is_paid else "Unpaid"

        # Notify Seminary Admin (admin@mytts.org)
        try:
            notify_admin_student_registration(
                student=admin.student,
                registration_type=f"Church Admin Payment Status ({status})",
                details=[
                    ("Church Name", admin.name_of_church or "N/A"),
                    ("Church Code", admin.code or "N/A"),
                    ("Payment Status", status),
                    ("Max Users", str(admin.max_user_no or "N/A")),
                ],
                action_path="/menu/admin/church-codes",
            )
        except Exception as mail_err:
            logger.error(f"Error sending church admin payment toggle notification: {mail_err}")

        messages.success(request, f"Payment status updated to {status}.")
    except Exception as e:
        messages.error(request, f"Error updating payment status: {str(e)}")

    return redirect('church_codes_usage_list')



#@login_required

def application_list_view(request):
    """Render application management page (Applicants)"""
    context = {
        'countries': Countries.objects.all().order_by('name'),
        'languages': Languages.objects.filter(status=True).order_by('language_name'),
        'courses': Courses.objects.filter(status=1).order_by('course_name'),
    }
    return render(request, 'admin/applications/list.html', context)

# Student Books Refined Workflow
@login_required
def student_books_list(request):
    """Render student books management page"""
    courses = Courses.objects.filter(status=1).order_by('course_name')
    context = {
        'page_title': 'Student Books Management',
        'courses': courses,
    }
    return render(request, 'admin/students/books_list.html', context)

@login_required
def student_books_datatable(request):
    """DataTables server-side processing for student books"""
    try:
        draw = int(request.GET.get('draw', 1))
        start = int(request.GET.get('start', 0))
        length = int(request.GET.get('length', 10))
        search_value = request.GET.get('search[value]', '')
        
        books_query = StudentsBooks.objects.filter(deleted_at__isnull=True).select_related('student', 'book') # Removed updated_by to prevent INNER JOIN exclusion

        # Status Filter
        status_filter = request.GET.get('status', '')
        if status_filter == 'pending':
            books_query = books_query.filter(is_approved=False)
        elif status_filter == 'approved':
            books_query = books_query.filter(is_approved=True)

        if search_value:
            books_query = books_query.filter(
                Q(student__first_name__icontains=search_value) |
                Q(student__last_name__icontains=search_value) |
                Q(book__title__icontains=search_value) | 
                Q(student__student_id__icontains=search_value)
            )
        
        # Newest first unless the user sorted a column
        ordering = datatable_ordering(request, {
            'student_name': 'student__first_name',
            'book_title': 'book__title',
            'status': 'is_approved',
            'updated_by': 'updated_by__username',
        })
        
        total_records = StudentsBooks.objects.filter(deleted_at__isnull=True).count()
        filtered_records = books_query.count()
        data_list = books_query.order_by(*ordering)[start:start+length]
        
        data = []
        for item in data_list:
            student_name = f"{item.student.first_name} {item.student.last_name or ''}"
            if item.student.student_id:
                 student_name += f" ({item.student.student_id})"
            
            # Safely get updated_by
            updated_by_name = '-'
            if item.updated_by_id:
                try:
                    updated_by_name = item.updated_by.username
                except:
                    pass
                 
            updated_date = item.updated_at.strftime('%Y-%m-%d') if item.updated_at else ''
            updated_info = f"{updated_by_name}<br><small>{updated_date}</small>"
            
            # Status Badge
            if item.is_approved:
                status_badge = '<span class="badge bg-success">Approved</span>'
            else:
                status_badge = '<span class="badge bg-warning text-dark">Pending</span>'

            actions = '<div class="action-buttons">'
            
            # Approve Button (only if pending)
            if not item.is_approved:
                actions += f'''
                    <button class="btn-action btn-success" onclick="toggleApproval({item.id})" title="Approve">
                        <i class="fas fa-check"></i>
                    </button>
                '''
            else:
                actions += f'''
                    <button class="btn-action btn-warning" onclick="toggleApproval({item.id})" title="Revoke Approval">
                        <i class="fas fa-times"></i>
                    </button>
                '''

            actions += f'''
                    <button class="btn-action btn-delete" onclick="deleteStudentBook({item.id})" title="Delete">
                        <i class="fas fa-trash"></i>
                    </button>
                </div>
            '''
            
            data.append({
            'checkbox': f'<input type="checkbox" name="ids" class="bulk-checkbox" value="{item.id}">',
            'id': item.id,
                'student_name': student_name,
                'book_title': item.book.title if item.book else 'Unknown Book',
                'status': status_badge,
                'updated_by': updated_info,
                'actions': actions
            })
            
        return JsonResponse({'draw': draw, 'recordsTotal': total_records, 'recordsFiltered': filtered_records, 'data': data})
        
    except Exception as e:
        with open('debug_tables_log.txt', 'a') as f:
            f.write(f"Error: {str(e)}\n")
        print(f"DataTables Error: {str(e)}")
        return JsonResponse({'error': str(e), 'data': []})

@login_required
def ajax_get_students_by_course(request, course_id):
    """Fetch students for a specific course"""
    students = Students.objects.filter(course_applied_id=course_id, active=1, status=1).values('id', 'first_name', 'last_name', 'student_id')
    return JsonResponse({'success': True, 'students': list(students)})


@login_required
def ajax_get_books_by_subject(request, subject_id):
    """Fetch books for a specific subject"""
    books = BookReferences.objects.filter(subject_id=subject_id, deleted_at__isnull=True).values('id', 'title', 'auther_name')
    return JsonResponse({'success': True, 'books': list(books)})

@login_required
@require_POST
def student_books_bulk_assign(request):
    """Bulk assign books to a student"""
    try:
        student_id = request.POST.get('student')
        book_ids = request.POST.getlist('books[]')
        
        if not student_id or not book_ids:
            return JsonResponse({'success': False, 'message': 'Student and Books are required'}, status=400)
            
        student = get_object_or_404(Students, id=student_id)
        
        created_count = 0
        skipped_count = 0
        
        with transaction.atomic():
            for book_id in book_ids:
                if StudentsBooks.objects.filter(student=student, book_id=book_id, deleted_at__isnull=True).exists():
                    skipped_count += 1
                    continue
                
                StudentsBooks.objects.create(
                    student=student,
                    book_id=book_id,
                    created_by=request.user,
                    updated_by=request.user,
                    created_at=timezone.now(),
                    updated_at=timezone.now()
                )
                created_count += 1
                
        message = f'Successfully assigned {created_count} books.'
        if skipped_count > 0:
            message += f' ({skipped_count} were already assigned and skipped).'
            
        return JsonResponse({'success': True, 'message': message})
    except Exception as e:
        return JsonResponse({'success': False, 'message': str(e)}, status=400)

@login_required
@require_POST
def student_books_delete(request, id):
    """Soft delete student book assignment"""
    try:
        sb = get_object_or_404(StudentsBooks, id=id)
        sb.deleted_at = timezone.now()
        sb.updated_by = request.user
        sb.save()
        return JsonResponse({'success': True, 'message': 'Assignment deleted successfully'})
    except Exception as e:
        return JsonResponse({'success': False, 'message': str(e)}, status=400)

@login_required
def student_books_toggle_approval(request, id):
    try:
        book = StudentsBooks.objects.get(id=id)
        book.is_approved = not book.is_approved
        book.save()
        return JsonResponse({'success': True, 'message': 'Status updated successfully'})
    except StudentsBooks.DoesNotExist:
        return JsonResponse({'success': False, 'message': 'Book assignment not found'})
    except Exception as e:
        return JsonResponse({'success': False, 'message': str(e)})

# Student Subjects Workflow
@login_required
def student_subjects_list(request):
    """Render student subjects management page"""
    courses = Courses.objects.filter(status=1).order_by('course_name')
    context = {
        'page_title': 'Student Subjects Management',
        'courses': courses,
    }
    return render(request, 'admin/students/subjects_list.html', context)

@login_required
def student_subjects_datatable(request):
    """DataTables server-side processing for student subjects"""
    draw = int(request.GET.get('draw', 1))
    start = int(request.GET.get('start', 0))
    length = int(request.GET.get('length', 10))
    search_value = request.GET.get('search[value]', '')
    
    query = StudentsSubjects.objects.filter(deleted_at__isnull=True).select_related('student', 'subject', 'updated_by')

    # Status Filter
    status_filter = request.GET.get('status', '')
    if status_filter == 'pending':
        query = query.filter(is_approved=False)
    elif status_filter == 'approved':
        query = query.filter(is_approved=True)

    if search_value:
        query = query.filter(
            Q(student__first_name__icontains=search_value) |
            Q(student__last_name__icontains=search_value) |
            Q(subject__subject_name__icontains=search_value) | 
            Q(student__student_id__icontains=search_value)
        )
    
    # Adjust column ordering index because of S.No column at 0
    # 0: S.No (not sortable usually, or map to id)
    # 1: Student Name
    # 2: Subject Name
    # 3: Status
    # 4: Updated By
    
    # Newest first unless the user sorted a column
    ordering = datatable_ordering(request, {
        'student_name': 'student__first_name',
        'subject_name': 'subject__subject_name',
        'status': 'is_approved',
        'updated_by': 'updated_by__username',
    })
    
    total_records = StudentsSubjects.objects.filter(deleted_at__isnull=True).count()
    filtered_records = query.count()
    data_list = query.order_by(*ordering)[start:start+length]
    
    data = []
    for i, item in enumerate(data_list):
        student_name = f"{item.student.first_name} {item.student.last_name or ''}"
        if item.student.student_id:
             student_name += f" ({item.student.student_id})"
             
        updated_by = item.updated_by.username if item.updated_by else '-'
        updated_date = item.updated_at.strftime('%Y-%m-%d') if item.updated_at else ''
        updated_info = f"{updated_by}<br><small>{updated_date}</small>"
        
        # Status Badge
        if item.is_approved:
            status_badge = '<span class="badge bg-success">Approved</span>'
        else:
            status_badge = '<span class="badge bg-warning text-dark">Pending</span>'

        # Actions
        actions = '<div class="action-buttons">'
        
        # Approve Button (only if pending)
        if not item.is_approved:
            actions += f'''
                <button class="btn-action btn-success" onclick="toggleApproval({item.id})" title="Approve">
                    <i class="fas fa-check"></i>
                </button>
            '''
        else:
             # Optionally allow un-approve? User said "if approved show approved other wise pending and an option to approve"
             # So maybe only need button for pending. But ability to toggle back is usually good.
             # I'll stick to toggle logic but icon might differ. For now, let's allow toggle back to pending with a different icon or just keep it simple.
             # User specifically asked: "if approved show approved other wise pending and an option to approve".
             # So maybe once approved, just show "Approved" status, or maybe allow Unapprove?
             # I will implement toggle.
             actions += f'''
                <button class="btn-action btn-warning" onclick="toggleApproval({item.id})" title="Revoke Approval">
                    <i class="fas fa-times"></i>
                </button>
            '''

        actions += f'''
                <button class="btn-action btn-delete" onclick="deleteStudentSubject({item.id})" title="Delete">
                    <i class="fas fa-trash"></i>
                </button>
            </div>
        '''
        
        data.append({
            'checkbox': f'<input type="checkbox" name="ids" class="bulk-checkbox" value="{item.id}">',
            'id': item.id,
            'sno': start + i + 1,
            'student_name': student_name,
            'subject_name': item.subject.subject_name if item.subject else 'Unknown Subject',
            'status': status_badge,
            'updated_by': updated_info,
            'actions': actions
        })
        
    return JsonResponse({'draw': draw, 'recordsTotal': total_records, 'recordsFiltered': filtered_records, 'data': data})

@login_required
def student_subjects_toggle_approval(request, id):
    try:
        subject = StudentsSubjects.objects.get(id=id)
        subject.is_approved = not subject.is_approved
        subject.updated_by = request.user
        subject.save()
        
        # Auto-assign textbooks when a subject is approved
        if subject.is_approved:
            from home.models import BookReferences, StudentsBooks
            books = BookReferences.objects.filter(subject=subject.subject, status=True, deleted_at__isnull=True)
            for book in books:
                StudentsBooks.objects.get_or_create(
                    student=subject.student,
                    book=book,
                    defaults={
                        'is_approved': True,
                        'created_by': request.user,
                        'updated_by': request.user
                    }
                )
        
        return JsonResponse({'success': True, 'message': 'Status updated successfully'})
    except StudentsSubjects.DoesNotExist:
        return JsonResponse({'success': False, 'message': 'Subject assignment not found'})
    except Exception as e:
        return JsonResponse({'success': False, 'message': str(e)})

@login_required
def ajax_get_available_subjects(request, student_id):
    """Fetch subjects NOT yet assigned to this student, but available in their course's branch"""
    try:
        student = get_object_or_404(Students, id=student_id)
        
        assigned_subject_ids = StudentsSubjects.objects.filter(student=student, deleted_at__isnull=True).values_list('subject_id', flat=True)
        
        # Get all available subjects that are not assigned to the student
        # Filtering by course removed as no direct link found between Course and Subject/Branch
        available_subjects = Subjects.objects.filter(
            deleted_at__isnull=True
        ).exclude(id__in=assigned_subject_ids).values('id', 'subject_name', 'subject_code').distinct().order_by('subject_name')
        
        return JsonResponse({'success': True, 'subjects': list(available_subjects)}, safe=False)
    except Exception as e:
        print(f"Error in ajax_get_available_subjects: {e}")
        return JsonResponse({'success': False, 'message': str(e), 'subjects': []})

@login_required
@require_POST
def student_subjects_bulk_assign(request):
    """Bulk assign subjects to a student"""
    try:
        student_id = request.POST.get('student')
        subject_ids = request.POST.getlist('subjects[]')
        
        if not student_id or not subject_ids:
            return JsonResponse({'success': False, 'message': 'Student and Subjects are required'}, status=400)
            
        student = get_object_or_404(Students, id=student_id)
        
        created_count = 0
        skipped_count = 0
        
        with transaction.atomic():
            for subject_id in subject_ids:
                if StudentsSubjects.objects.filter(student=student, subject_id=subject_id, deleted_at__isnull=True).exists():
                    skipped_count += 1
                    continue
                
                StudentsSubjects.objects.create(
                    student=student,
                    subject_id=subject_id,
                    is_approved=True,
                    created_by=request.user,
                    updated_by=request.user,
                    created_at=timezone.now(),
                    updated_at=timezone.now()
                )
                created_count += 1
                
                # Auto-assign uploads when a subject is assigned
                from home.models import Uploads, StudentsUploads
                uploads = Uploads.objects.filter(subject_id=subject_id, status=True)
                for upload in uploads:
                    StudentsUploads.objects.get_or_create(
                        student=student,
                        upload=upload,
                        defaults={
                            'created_by': request.user,
                            'updated_by': request.user
                        }
                    )
                
                # Auto-assign textbooks when a subject is assigned
                from home.models import BookReferences, StudentsBooks
                books = BookReferences.objects.filter(subject_id=subject_id, status=True, deleted_at__isnull=True)
                for book in books:
                    StudentsBooks.objects.get_or_create(
                        student=student,
                        book=book,
                        defaults={
                            'is_approved': True,
                            'created_by': request.user,
                            'updated_by': request.user
                        }
                    )
                
        message = f'Successfully assigned {created_count} subjects.'
        if skipped_count > 0:
            message += f' ({skipped_count} were already assigned and skipped).'
            
        return JsonResponse({'success': True, 'message': message})
    except Exception as e:
        return JsonResponse({'success': False, 'message': str(e)}, status=400)

@login_required
@require_POST
def student_subjects_delete(request, id):
    """Soft delete student subject assignment"""
    try:
        ss = get_object_or_404(StudentsSubjects, id=id)
        ss.deleted_at = timezone.now()
        ss.updated_by = request.user
        ss.save()
        return JsonResponse({'success': True, 'message': 'Subject assignment deleted successfully'})
    except Exception as e:
        return JsonResponse({'success': False, 'message': str(e)}, status=400)

@login_required
def application_list_view(request):
    """Render application management page (Applicants)"""
    context = {
        'countries': Countries.objects.all().order_by('name'),
        'languages': Languages.objects.filter(status=True).order_by('language_name'),
        'courses': Courses.objects.filter(status=1).order_by('course_name'),
    }
    return render(request, 'admin/applications/list.html', context)

# Student Instructors Workflow
@login_required
def student_instructors_list(request):
    """Render student instructors management page"""
    courses = Courses.objects.filter(status=1).order_by('course_name')
    context = {
        'page_title': 'Student Instructors Management',
        'courses': courses,
    }
    return render(request, 'admin/students/instructors_list.html', context)

@login_required
def student_instructors_datatable(request):
    """DataTables server-side processing for student instructors"""
    draw = int(request.GET.get('draw', 1))
    start = int(request.GET.get('start', 0))
    length = int(request.GET.get('length', 10))
    search_value = request.GET.get('search[value]', '')
    
    query = StudentsInstructor.objects.filter(deleted_at__isnull=True).select_related('student', 'instructor', 'subject', 'updated_by')

    if search_value:
        query = query.filter(
            Q(student__first_name__icontains=search_value) |
            Q(student__last_name__icontains=search_value) |
            Q(instructor__staff_name__icontains=search_value) | 
            Q(subject__subject_name__icontains=search_value) | 
            Q(student__student_id__icontains=search_value)
        )
    
    # Newest first unless the user sorted a column
    ordering = datatable_ordering(request, {
        'student_name': 'student__first_name',
        'subject_name': 'subject__subject_name',
        'instructor_name': 'instructor__staff_name',
        'updated_by': 'updated_by__username',
    })
    
    total_records = StudentsInstructor.objects.filter(deleted_at__isnull=True).count()
    filtered_records = query.count()
    data_list = query.order_by(*ordering)[start:start+length]
    
    data = []
    for item in data_list:
        student_name = f"{item.student.first_name} {item.student.last_name or ''}"
        if item.student.student_id:
             student_name += f" ({item.student.student_id})"
             
        updated_by = item.updated_by.username if item.updated_by else '-'
        updated_date = item.updated_at.strftime('%Y-%m-%d') if item.updated_at else ''
        updated_info = f"{updated_by}<br><small>{updated_date}</small>"
        
        actions = f'''
            <div class="btn-group" role="group">
        
        <div class="btn-group" role="group">
            <button id="btnGroupDrop{item.id}" type="button" class="btn btn-secondary btn-sm dropdown-toggle" data-bs-toggle="dropdown" aria-haspopup="true" aria-expanded="false">
                Actions
            </button>
            <div class="dropdown-menu" aria-labelledby="btnGroupDrop{item.id}">
                <button class="dropdown-item dropdown-item" style="width:100%; text-align:left; background:none; border:none;" onclick="deleteStudentInstructor({item.id})" title="Delete">
                    <i class="fas fa-trash mr-2 text-danger"></i> <span class="text-danger">Delete</span>
                </button>
            </div>
        </div>
    </div>
        '''
        
        data.append({
            'checkbox': f'<input type="checkbox" name="ids" class="bulk-checkbox" value="{item.id}">',
            'id': item.id,
            'student_name': student_name,
            'subject_name': item.subject.subject_name if item.subject else 'General / No Subject',
            'instructor_name': item.instructor.staff_name if item.instructor else 'Unknown Instructor',
            'updated_by': updated_info,
            'actions': actions
        })
        
    return JsonResponse({'draw': draw, 'recordsTotal': total_records, 'recordsFiltered': filtered_records, 'data': data})

@login_required
def ajax_get_assigned_subjects_by_student(request, student_id):
    """Fetch subjects assigned to a specific student from StudentsSubjects"""
    student = get_object_or_404(Students, id=student_id)
    
    show_all = request.GET.get('all') == '1'
    
    if show_all:
        from home.models import Subjects
        subjects = Subjects.objects.filter(deleted_at__isnull=True).values(
            'id', 
            'subject_name', 
            'subject_code'
        ).distinct().order_by('subject_name')
        
        subject_list = [{
            'id': s['id'],
            'name': f"{s['subject_name']} ({s['subject_code']})"
        } for s in subjects]
    else:
        # Get subjects from StudentsSubjects model for this student
        subjects = StudentsSubjects.objects.filter(
            student=student, 
            deleted_at__isnull=True
        ).select_related('subject').values(
            'subject__id', 
            'subject__subject_name', 
            'subject__subject_code'
        ).distinct()
        
        # Format for JSON
        subject_list = [{
            'id': s['subject__id'],
            'name': f"{s['subject__subject_name']} ({s['subject__subject_code']})"
        } for s in subjects]
    
    return JsonResponse({'success': True, 'subjects': subject_list})

@login_required
def ajax_get_available_instructors(request, student_id, subject_id):
    """Fetch instructors assigned to a specific subject (via StaffsSubjects) 
    and NOT yet assigned to this student for THIS subject"""
    student = get_object_or_404(Students, id=student_id)
    subject = get_object_or_404(Subjects, id=subject_id)
    
    # Get IDs of instructors already assigned to this student for this subject
    assigned_instructor_ids = StudentsInstructor.objects.filter(
        student=student, 
        subject=subject,
        deleted_at__isnull=True
    ).values_list('instructor_id', flat=True)
    
    # Get staff linked to this subject via StaffsSubjects
    subject_staff_ids = StaffsSubjects.objects.filter(
        subject=subject,
        deleted_at__isnull=True
    ).values_list('staff_id', flat=True)
    
    # Filter active staff who are linked to the subject and not yet assigned to the student for it
    available_instructors = Staffs.objects.filter(
        id__in=subject_staff_ids,
        status=True, 
        deleted_at__isnull=True
    ).exclude(id__in=assigned_instructor_ids).values('id', 'staff_name', 'staff_id', 'title').distinct()
    
    return JsonResponse({'success': True, 'instructors': list(available_instructors)})

@login_required
@require_POST
def student_instructors_bulk_assign(request):
    """Bulk assign instructors to a student for a specific subject"""
    try:
        student_id = request.POST.get('student')
        subject_id = request.POST.get('subject')
        instructor_ids = request.POST.getlist('instructors[]')
        
        if not student_id or not subject_id or not instructor_ids:
            return JsonResponse({'success': False, 'message': 'Student, Subject and Instructors are required'}, status=400)
            
        student = get_object_or_404(Students, id=student_id)
        subject = get_object_or_404(Subjects, id=subject_id)
        
        created_count = 0
        skipped_count = 0
        
        with transaction.atomic():
            for instructor_id in instructor_ids:
                if StudentsInstructor.objects.filter(student=student, subject=subject, instructor_id=instructor_id, deleted_at__isnull=True).exists():
                    skipped_count += 1
                    continue
                
                StudentsInstructor.objects.create(
                    student=student,
                    subject=subject,
                    instructor_id=instructor_id,
                    created_by=request.user,
                    updated_by=request.user
                )
                created_count += 1
                
        message = f'Successfully assigned {created_count} instructors for {subject.subject_name}.'
        if skipped_count > 0:
            message += f' ({skipped_count} were already assigned and skipped).'
            
        return JsonResponse({'success': True, 'message': message})
    except Exception as e:
        return JsonResponse({'success': False, 'message': str(e)}, status=400)

@login_required
@require_POST
def student_instructors_delete(request, id):
    """Soft delete student instructor assignment"""
    try:
        si = get_object_or_404(StudentsInstructor, id=id)
        si.deleted_at = timezone.now()
        si.updated_by = request.user
        si.save()
        return JsonResponse({'success': True, 'message': 'Instructor assignment deleted successfully'})
    except Exception as e:
        return JsonResponse({'success': False, 'message': str(e)}, status=400)

# Student Uploads Workflow
@login_required
def student_uploads_list(request):
    """Render student uploads management page"""
    courses = Courses.objects.filter(status=1).order_by('course_name')
    context = {
        'page_title': 'Student Uploads Management',
        'courses': courses,
    }
    return render(request, 'admin/students/uploads_list.html', context)

@login_required
def student_uploads_datatable(request):
    """DataTables server-side processing for student uploads"""
    draw = int(request.GET.get('draw', 1))
    start = int(request.GET.get('start', 0))
    length = int(request.GET.get('length', 10))
    search_value = request.GET.get('search[value]', '')
    
    query = StudentsUploads.objects.filter(deleted_at__isnull=True).select_related(
        'student', 'upload', 'upload__subject', 'updated_by'
    )

    if search_value:
        query = query.filter(
            Q(student__first_name__icontains=search_value) |
            Q(student__last_name__icontains=search_value) |
            Q(upload__upload_name__icontains=search_value) | 
            Q(upload__subject__subject_name__icontains=search_value) | 
            Q(student__student_id__icontains=search_value)
        )
    
    # Newest first unless the user sorted a column
    ordering = datatable_ordering(request, {
        'student_name': 'student__first_name',
        'subject_name': 'upload__subject__subject_name',
        'upload_name': 'upload__upload_name',
        'updated_by': 'updated_by__username',
    })
    
    total_records = StudentsUploads.objects.filter(deleted_at__isnull=True).count()
    filtered_records = query.count()
    data_list = query.order_by(*ordering)[start:start+length]
    
    data = []
    for item in data_list:
        student_name = f"{item.student.first_name} {item.student.last_name or ''}"
        if item.student.student_id:
             student_name += f" ({item.student.student_id})"
             
        updated_by = item.updated_by.username if item.updated_by else '-'
        updated_date = item.updated_at.strftime('%Y-%m-%d') if item.updated_at else ''
        updated_info = f"{updated_by}<br><small>{updated_date}</small>"
        
        upload_type = 'Other'
        if item.upload:
            if item.upload.media:
                upload_type = 'Media'
            elif item.upload.video_id:
                upload_type = 'Video'
            elif item.upload.youtube:
                upload_type = 'YouTube'

        actions = f'''
            <div class="btn-group" role="group">
        
        <div class="btn-group" role="group">
            <button id="btnGroupDrop{item.id}" type="button" class="btn btn-secondary btn-sm dropdown-toggle" data-bs-toggle="dropdown" aria-haspopup="true" aria-expanded="false">
                Actions
            </button>
            <div class="dropdown-menu" aria-labelledby="btnGroupDrop{item.id}">
                <button class="dropdown-item dropdown-item" style="width:100%; text-align:left; background:none; border:none;" onclick="deleteStudentUpload({item.id})" title="Delete">
                    <i class="fas fa-trash mr-2 text-danger"></i> <span class="text-danger">Delete</span>
                </button>
            </div>
        </div>
    </div>
        '''
        
        data.append({
            'checkbox': f'<input type="checkbox" name="ids" class="bulk-checkbox" value="{item.id}">',
            'id': item.id,
            'student_name': student_name,
            'subject_name': item.upload.subject.subject_name if item.upload and item.upload.subject else 'General',
            'upload_name': f'<div><strong>{item.upload.upload_name if item.upload else "Unknown"}</strong><div class="small text-muted">{item.upload.code if item.upload else ""}</div></div>',
            'type': upload_type,
            'updated_by': updated_info,
            'actions': actions
        })
        
    return JsonResponse({'draw': draw, 'recordsTotal': total_records, 'recordsFiltered': filtered_records, 'data': data})

@login_required
def ajax_get_available_uploads(request, student_id, subject_id):
    """Fetch uploads linked to a subject and NOT yet assigned to this student"""
    student = get_object_or_404(Students, id=student_id)
    subject = get_object_or_404(Subjects, id=subject_id)
    
    # Get IDs of uploads already assigned to this student
    assigned_upload_ids = StudentsUploads.objects.filter(
        student=student, 
        deleted_at__isnull=True
    ).values_list('upload_id', flat=True)
    
    # Get uploads linked to this subject
    available_uploads = Uploads.objects.filter(
        subject=subject,
        status=True
    ).exclude(id__in=assigned_upload_ids).values('id', 'upload_name', 'code', 'format').distinct()
    
    return JsonResponse({'success': True, 'uploads': list(available_uploads)})

@login_required
@require_POST
def student_uploads_bulk_assign(request):
    """Bulk assign uploads to a student"""
    try:
        student_id = request.POST.get('student')
        upload_ids = request.POST.getlist('uploads[]')
        
        if not student_id or not upload_ids:
            return JsonResponse({'success': False, 'message': 'Student and Uploads are required'}, status=400)
            
        student = get_object_or_404(Students, id=student_id)
        
        created_count = 0
        skipped_count = 0
        
        with transaction.atomic():
            for upload_id in upload_ids:
                if StudentsUploads.objects.filter(student=student, upload_id=upload_id, deleted_at__isnull=True).exists():
                    skipped_count += 1
                    continue
                
                StudentsUploads.objects.create(
                    student=student,
                    upload_id=upload_id,
                    created_by=request.user,
                    updated_by=request.user
                )
                created_count += 1
                
                # Auto-assign subject if not assigned
                from home.models import Uploads, StudentsSubjects
                upload = Uploads.objects.filter(id=upload_id).first()
                if upload and upload.subject:
                    StudentsSubjects.objects.get_or_create(
                        student=student,
                        subject=upload.subject,
                        deleted_at__isnull=True,
                        defaults={
                            'created_by': request.user,
                            'updated_by': request.user,
                            'created_at': timezone.now(),
                            'updated_at': timezone.now(),
                            'is_approved': True
                        }
                    )
                
        message = f'Successfully assigned {created_count} uploads.'
        if skipped_count > 0:
            message += f' ({skipped_count} were already assigned and skipped).'
            
        return JsonResponse({'success': True, 'message': message})
    except Exception as e:
        return JsonResponse({'success': False, 'message': str(e)}, status=400)

@login_required
@require_POST
def student_uploads_delete(request, id):
    """Soft delete student upload assignment"""
    try:
        su = get_object_or_404(StudentsUploads, id=id)
        su.deleted_at = timezone.now()
        return JsonResponse({'success': True, 'message': 'Upload assignment deleted successfully'})
    except Exception as e:
        return JsonResponse({'success': False, 'message': str(e)}, status=400)

# Student Exams Workflow
@login_required
def student_exams_list(request):
    """Render student exams management page"""
    courses = Courses.objects.filter(status=1).order_by('course_name')
    
    # Minimal curated set of common timezones to keep the selection simple and clear
    common_timezones = [
        'UTC',
        'Asia/Kolkata',        # India Standard Time
        'Asia/Dubai',          # Gulf Standard Time
        'Asia/Singapore',      # Singapore Standard Time
        'Europe/London',       # Western European / Greenwich Mean Time
        'America/New_York',    # Eastern Standard Time
        'America/Chicago',     # Central Standard Time
        'America/Denver',      # Mountain Standard Time
        'America/Los_Angeles', # Pacific Standard Time
        'Africa/Nairobi',      # East Africa Time
        'Australia/Sydney'     # Australian Eastern Standard Time
    ]

    context = {
        'page_title': 'Student Submitted Exams Management',
        'courses': courses,
        'timezones': common_timezones,
    }
    return render(request, 'admin/students/exams_list.html', context)

@login_required
def student_exams_datatable(request):
    """DataTables server-side processing for student exams"""
    draw = int(request.GET.get('draw', 1))
    start = int(request.GET.get('start', 0))
    length = int(request.GET.get('length', 10))
    search_value = request.GET.get('search[value]', '')
    
    query = StudentsExams.objects.filter(deleted_at__isnull=True).select_related(
        'student', 'course', 'subject', 'exam', 'updated_by'
    )

    if search_value:
        query = query.filter(
            Q(student__first_name__icontains=search_value) |
            Q(student__last_name__icontains=search_value) |
            Q(exam__exam_name__icontains=search_value) | 
            Q(subject__subject_name__icontains=search_value) | 
            Q(course__course_name__icontains=search_value) |
            Q(student__student_id__icontains=search_value)
        )
    
    # Newest first unless the user sorted a column
    ordering = datatable_ordering(request, {
        'student_name': 'student__first_name',
        'course_name': 'course__course_name',
        'subject_name': 'subject__subject_name',
        'exam_name': 'exam__exam_name',
        'start_time': 'start_time',
        'status': 'is_approved',
        'valuation_status': 'is_exam_ended',
        'updated_by': 'updated_by__username',
    })
    
    total_records = StudentsExams.objects.filter(deleted_at__isnull=True).count()
    filtered_records = query.count()
    data_list = query.order_by(*ordering)[start:start+length]
    
    # Pre-fetch graded assignments for batch valuation check
    item_ids = [item.id for item in data_list]
    graded_assignments = set(
        DescriptiveAnswers.objects.filter(
            assignment_id__in=item_ids,
            updated_at__isnull=False
        ).values_list('assignment_id', flat=True)
    )

    data = []
    for item in data_list:
        student_name = f"{item.student.first_name} {item.student.last_name or ''}"
        if item.student.student_id:
             student_name += f" ({item.student.student_id})"
             
        updated_by = item.updated_by.username if item.updated_by else '-'
        updated_date = item.updated_at.strftime('%Y-%m-%d') if item.updated_at else ''
        updated_info = f"{updated_by}<br><small>{updated_date}</small>"
        
        if item.start_time:
            local_dt = convert_to_timezone(item.start_time, item.timezone)
            start_time = f"{local_dt.strftime('%Y-%m-%d %H:%M')} ({item.timezone})"
        else:
            start_time = '-'
        
        # Status Badge
        if item.is_approved:
            status = '<span class="badge bg-success">Approved</span>'
        else:
            status = '<span class="badge bg-warning">Pending</span>'

        # Valuation Status Badge
        if not item.exam:
            valuation_status = '<span class="badge bg-secondary">-</span>'
        elif not item.is_exam_ended:
            valuation_status = '<span class="badge bg-secondary">Pending Exam</span>'
        elif item.exam.exam_type == 'objective':
            valuation_status = '<span class="badge bg-success" title="Automatic valuation for objective type"><i class="fas fa-check-circle"></i> Completed (Auto)</span>'
        else:
            # descriptive or both
            if item.id in graded_assignments:
                valuation_status = '<span class="badge bg-success" title="Manual valuation completed"><i class="fas fa-check-circle"></i> Valuation Complete</span>'
            else:
                valuation_status = '<span class="badge bg-warning text-dark" title="Manual valuation required for descriptive type"><i class="fas fa-exclamation-triangle"></i> Pending Manual Valuation</span>'

        # Conditional action buttons based on approval status
        primary_btn = ''
        dropdown_items = ''
        
        # Primary Button Logic
        if item.is_approved:
            primary_btn = f'''
                <button class="btn btn-info btn-sm view-btn mr-1" onclick="viewAnswerSheet({item.id})" title="View Answer Sheet">
                    <i class="fas fa-eye"></i>
                </button>
            '''
        else:
             primary_btn = f'''
                <button class="btn btn-info btn-sm view-btn mr-1" onclick="editExam({item.id})" title="Edit Exam">
                    <i class="fas fa-edit"></i>
                </button>
            '''
            
        # Dropdown Items Logic
        # Toggle Approval
        approval_icon = 'times-circle' if item.is_approved else 'check-circle'
        approval_color = 'text-warning' if item.is_approved else 'text-success'
        approval_text = 'Revoke Approval' if item.is_approved else 'Approve'
        
        dropdown_items += f'''
            <a class="dropdown-item" href="#" onclick="toggleApproval({item.id}); return false;">
                <i class="fas fa-{approval_icon} mr-2 {approval_color}"></i> {approval_text}
            </a>
        '''
        
        if item.is_retest and item.retest_fee and item.retest_fee > 0 and not item.retest_paid:
            dropdown_items += f'''
                <a class="dropdown-item" href="#" onclick="markRetestPaid({item.id}); return false;">
                    <i class="fas fa-hand-holding-usd mr-2 text-success"></i> Mark Paid Offline
                </a>
            '''
            
        dropdown_items += f'''
            <a class="dropdown-item" href="#" onclick="editExam({item.id}); return false;">
                <i class="fas fa-edit mr-2 text-primary"></i> Reschedule / Edit Time
            </a>
        '''
        
        # Delete Item
        dropdown_items += f'''
            <div class="dropdown-divider"></div>
            <a class="dropdown-item" href="#" onclick="deleteStudentExam({item.id}); return false;">
                <i class="fas fa-trash mr-2 text-danger"></i> <span class="text-danger">Delete</span>
            </a>
        '''

        actions = f'''
            <div class="btn-group" role="group">
                {primary_btn}
                <div class="btn-group" role="group">
                    <button id="btnGroupDrop{item.id}" type="button" class="btn btn-secondary btn-sm dropdown-toggle" data-bs-toggle="dropdown" aria-haspopup="true" aria-expanded="false">
                        Actions
                    </button>
                    <div class="dropdown-menu" aria-labelledby="btnGroupDrop{item.id}">
                        {dropdown_items}
                    </div>
                </div>
            </div>
        '''
        
        # Calculate total marks if exam is approved
        marks_display = '-'
        if item.is_approved:
            total_obtained = 0
            total_possible = 0
            
            if item.exam.exam_type == 'objective' or item.exam.exam_type == 'both':
                # Obtained
                objective_answers = ObjectiveAnswers.objects.filter(assignment=item)
                for ans in objective_answers:
                    if ans.mark:
                        total_obtained += ans.mark
                # Possible
                total_possible += item.exam.objective_questions.aggregate(total=Sum('marks'))['total'] or 0
                
            if item.exam.exam_type == 'descriptive' or item.exam.exam_type == 'both':
                # Obtained
                descriptive_answers = DescriptiveAnswers.objects.filter(assignment=item)
                for ans in descriptive_answers:
                    if ans.mark: 
                        total_obtained += ans.mark
                # Possible
                total_possible += item.exam.descriptive_questions.aggregate(total=Sum('mark'))['total'] or 0
                
            if item.exam.exam_type == 'objective' and total_possible == 0:
                total_possible = 50
                
            marks_display = f'{total_obtained}/{total_possible}'

        data.append({
            'checkbox': f'<input type="checkbox" name="ids" class="bulk-checkbox" value="{item.id}">',
            'id': item.id,
            'student_name': student_name,
            'course_name': item.course.course_name if item.course else '-',
            'subject_name': item.subject.subject_name if item.subject else '-',
            'exam_name': f"{item.exam.exam_name} (Retest - Attempt {item.attempt_number})" if item.exam and item.is_retest else (item.exam.exam_name if item.exam else 'Unknown Exam'),
            'start_time': start_time,
            'duration': f'{item.exam_duration} min',
            'status': status,
            'valuation_status': valuation_status,
            'marks': marks_display,
            'updated_by': updated_info,
            'actions': actions
        })
        
    return JsonResponse({'draw': draw, 'recordsTotal': total_records, 'recordsFiltered': filtered_records, 'data': data})

@login_required
def ajax_get_available_exams(request, student_id, subject_id):
    """Fetch exams linked to a subject and NOT yet assigned to this student"""
    student = get_object_or_404(Students, id=student_id)
    subject = get_object_or_404(Subjects, id=subject_id)
    
    # Get IDs of exams already assigned to this student
    assigned_exam_ids = StudentsExams.objects.filter(
        student=student, 
        deleted_at__isnull=True
    ).values_list('exam_id', flat=True)
    
    # Get exams linked to this subject
    available_exams = Exams.objects.filter(
        subject=subject,
        deleted_at__isnull=True
    ).exclude(id__in=assigned_exam_ids).values('id', 'exam_name', 'code').distinct()
    
    return JsonResponse({'success': True, 'exams': list(available_exams)})

@login_required
@require_POST
def student_exams_bulk_assign(request):
    """Assign an exam to a student with date and time"""
    try:
        student_id = request.POST.get('student')
        subject_id = request.POST.get('subject')
        exam_id = request.POST.get('exam')
        exam_date = request.POST.get('exam_date')
        start_time_str = request.POST.get('start_time')
        timezone_val = request.POST.get('timezone', 'UTC')
        duration = int(request.POST.get('duration', 120))
        if duration < 120:
            duration = 120
        retest_fee_val = request.POST.get('retest_fee')
        
        if not student_id or not exam_id or not exam_date or not start_time_str:
            return JsonResponse({'success': False, 'message': 'All fields are required'}, status=400)
            
        student = get_object_or_404(Students, id=student_id)
        subject = get_object_or_404(Subjects, id=subject_id) if subject_id else None
        course = student.course_applied if hasattr(student, 'course_applied') else None
        
        # Parse start_time
        try:
            start_time_combined_str = f"{exam_date} {start_time_str}"
            start_time_obj = datetime.strptime(start_time_combined_str, '%Y-%m-%d %H:%M')
            start_time_obj = localize_datetime(start_time_obj, timezone_val)
        except ValueError as ve:
             return JsonResponse({'success': False, 'message': f'Invalid date or time format: {str(ve)}'}, status=400)
        
        # Calculate end_time
        end_time_obj = start_time_obj + timedelta(minutes=duration)
        
        if StudentsExams.objects.filter(student=student, exam_id=exam_id, deleted_at__isnull=True).exists():
            return JsonResponse({'success': False, 'message': 'This exam is already assigned to the student.'}, status=400)
        
        student_user = student.user
        role = student_user.user_roles.first().role.name if student_user.user_roles.exists() else None
        is_church_user = (role == "Church User")
        
        is_approved = True
        is_retest = False
        retest_status = 'none'
        retest_fee = 0.00
        email_sent = False
        
        if retest_fee_val:
            from decimal import Decimal
            fee = Decimal(retest_fee_val)
            if fee > 0:
                is_approved = False
                is_retest = True
                retest_status = 'pending'
                retest_fee = fee
        
        with transaction.atomic():
            student_exam = StudentsExams.objects.create(
                student=student,
                course=course,
                subject=subject,
                exam_id=exam_id,
                start_time=start_time_obj,
                end_time=end_time_obj,
                timezone=timezone_val,
                exam_duration=duration,
                show_on_score=1,
                is_approved=is_approved,
                is_retest=is_retest,
                retest_status=retest_status,
                retest_fee=retest_fee,
                created_by=request.user,
                updated_by=request.user
            )
            
            if is_retest and retest_fee > 0:
                subject_email = "Exam Fee Decided"
                message = (
                    f"Hello {student.first_name},\n\n"
                    f"An exam '{student_exam.exam.exam_name}' has been assigned to you.\n"
                    f"An exam fee of ${retest_fee} has been set.\n\n"
                    f"Please login to your student portal, go to the scorecard or exam hall page, and pay the fee using PayPal to activate your exam.\n\n"
                    f"Best regards,\n"
                    f"Trinity Theological Seminary"
                )
                send_mail(
                    subject_email,
                    message,
                    settings.DEFAULT_FROM_EMAIL,
                    [student.email],
                    fail_silently=True
                )
                email_sent = True
                
        msg = 'Exam assigned successfully.'
        if email_sent:
            msg += ' Student has been notified of the exam fee via email.'
        return JsonResponse({'success': True, 'message': msg})
    except Exception as e:
        return JsonResponse({'success': False, 'message': str(e)}, status=400)

@login_required
@require_POST
def student_exams_delete(request, id):
    """Soft delete student exam assignment"""
    try:
        se = get_object_or_404(StudentsExams, id=id)
        se.deleted_at = timezone.now()
        se.updated_by = request.user
        se.save()
        return JsonResponse({'success': True, 'message': 'Exam assignment deleted successfully'})
    except Exception as e:
        return JsonResponse({'success': False, 'message': str(e)}, status=400)

@login_required
def view_answer_sheet(request, exam_id):

    """Display answer sheet for a specific student exam"""

    student_exam = get_object_or_404(StudentsExams, id=exam_id, deleted_at__isnull=True)
    exam = student_exam.exam
    # Get all questions for this exam
    objective_questions = []
    descriptive_questions = []

    if exam.exam_type == 'objective' or exam.exam_type == 'both':
        # Get objective questions
        obj_questions = ObjectiveQuestions.objects.filter(exam=exam).order_by('id')

        for question in obj_questions:
            # Get student's answer for this question
            answer = ObjectiveAnswers.objects.filter(

                assignment=student_exam,

                question=question

            ).first()
            
            objective_questions.append({

                'question': question,

                'answer': answer

            })

    

    if exam.exam_type == 'descriptive' or exam.exam_type == 'both':

        # Get descriptive questions

        desc_questions = DescriptiveQuestions.objects.filter(exam=exam).order_by('id')

        for question in desc_questions:

            # Get student's answer for this question

            answer = DescriptiveAnswers.objects.filter(

                assignment=student_exam,

                question=question

            ).first()

            

            descriptive_questions.append({

                'question': question,

                'answer': answer

            })

    

    context = {

        'student_exam': student_exam,

        'objective_questions': objective_questions,

        'descriptive_questions': descriptive_questions,

    }

    

    return render(request, 'admin/students/answer_sheet.html', context)



def _save_marks(request, answers, mark_field, max_mark, whole_only=False):
    """
    Validate and save the marks posted from an answer sheet, all or nothing.

    Body: {"marks": [{"id", "type", "marks"}]}. `answers` maps "type:id" to the answers of that sheet.
    Returns an error JsonResponse, or None once saved.
    """
    try:
        rows = {f"{row['type']}:{row['id']}": row['marks'] for row in json.loads(request.body)['marks']}
    except (ValueError, KeyError, TypeError):
        rows = {}
    if not rows:
        return JsonResponse({'success': False, 'message': 'No marks to update.'}, status=400)

    errors, changed = {}, []
    for key, raw in rows.items():
        answer = answers.get(key)
        if answer is None:
            errors[key] = 'Answer not found on this sheet'
            continue
        try:
            mark = Decimal(str(raw))
        except InvalidOperation:
            mark = None
        if mark is None or not mark.is_finite() or mark < 0:
            errors[key] = 'Enter a valid mark'
            continue
        current = getattr(answer, mark_field)
        if current is not None and Decimal(str(current)) == mark:
            continue  # unchanged, so older marks above the maximum don't block the rest
        limit = max_mark(answer)
        if limit is not None and mark > limit:
            errors[key] = f'Marks cannot exceed {limit}'
        elif whole_only and mark != mark.to_integral_value():
            errors[key] = 'Enter a whole number'
        else:
            setattr(answer, mark_field, mark if whole_only else float(mark))
            changed.append(answer)

    if errors:
        return JsonResponse({
            'success': False,
            'message': 'Nothing saved. Please correct the highlighted marks.',
            'errors': errors,
        }, status=400)
    for answer in changed:
        answer.updated_at = timezone.now()
        answer.save()
    return None


@login_required
@require_POST
def update_answer_marks(request, exam_id):
    """Save one or all marks of a student's exam answer sheet"""
    student_exam = get_object_or_404(StudentsExams, id=exam_id, deleted_at__isnull=True)
    answers = {f'objective:{a.id}': a for a in
               ObjectiveAnswers.objects.filter(assignment=student_exam).select_related('question')}
    answers.update({f'descriptive:{a.id}': a for a in
                    DescriptiveAnswers.objects.filter(assignment=student_exam).select_related('question')})

    with transaction.atomic():
        # Exam marks are stored without decimals
        error = _save_marks(
            request, answers, 'mark',
            lambda a: a.question.marks if isinstance(a, ObjectiveAnswers) else a.question.mark,
            whole_only=True,
        )
    if error:
        return error
    # The post_save signal on the answers recalculates the exam score
    student_exam.refresh_from_db()
    return JsonResponse({'success': True, 'message': 'Marks updated successfully', 'total': student_exam.show_on_score})


# Student Submitted Exams Views

@login_required
def student_submitted_exams_datatable(request):
    """DataTables server-side processing for student's submitted exams"""
    draw = int(request.GET.get('draw', 1))
    start = int(request.GET.get('start', 0))
    length = int(request.GET.get('length', 10))
    search_value = request.GET.get('search[value]', '')
    order_column_index = int(request.GET.get('order[0][column]', 0))
    order_direction = request.GET.get('order[0][dir]', 'desc')
    # Get current student
    try:
        student = Students.objects.get(user=request.user, deleted_at__isnull=True)
    except Students.DoesNotExist:
        return JsonResponse({'draw': draw, 'recordsTotal': 0, 'recordsFiltered': 0, 'data': []})
    # Query exams for this student
    query = StudentsExams.objects.filter(
        student=student,
        deleted_at__isnull=True

    ).select_related('exam', 'course', 'subject')
    if search_value:
        query = query.filter(
            Q(exam__exam_name__icontains=search_value) |

            Q(subject__subject_name__icontains=search_value) |

            Q(course__course_name__icontains=search_value)

        )

    # Ordering
    order_col = '-created_at'

    if order_column_index == 0:

        order_col = 'exam__exam_name'

    elif order_column_index == 1:

        order_col = 'subject__subject_name'

    elif order_column_index == 2:

        order_col = 'course__course_name'

    elif order_column_index == 3:

        order_col = 'start_time'



    if order_direction == 'desc' and not order_col.startswith('-'):

        order_col = '-' + order_col

    total_records = StudentsExams.objects.filter(student=student, deleted_at__isnull=True).count()
    filtered_records = query.count()
    data_list = query.order_by(order_col)[start:start+length]
    data = []
    for item in data_list:
        start_time = item.start_time.strftime('%Y-%m-%d %H:%M') if item.start_time else '-'
        # Determine status
        if item.is_exam_ended:
            status = '<span class="status-badge status-ended">Ended</span>'
        elif item.is_exam_started:
            status = '<span class="status-badge status-started">In Progress</span>'
        elif item.is_approved:
            status = '<span class="status-badge status-approved">Approved</span>'
        elif item.is_rescheduled:
            status = '<span class="status-badge status-rescheduled">Rescheduled</span>'
        else:
            status = '<span class="status-badge status-pending">Pending</span>'
        # Calculate total marks if available
        from django.db.models import Sum

        obj_marks = ObjectiveAnswers.objects.filter(assignment=item).aggregate(total=Sum('mark'))['total'] or 0
        desc_marks = DescriptiveAnswers.objects.filter(assignment=item).aggregate(total=Sum('mark'))['total'] or 0
        total_marks = float(obj_marks) + float(desc_marks)
        marks_display = f'{total_marks:.1f}' if total_marks > 0 else '-'
        # Actions - always show view answer sheet button
        actions = f'''

            <div class="btn-group" role="group">
        <button class="btn btn-info btn-sm mr-1" onclick="viewAnswerSheet({item.id})" title="View Answer Sheet">
                    <i class="bi bi-eye"></i>
                </button>
        <div class="btn-group" role="group">
            <button id="btnGroupDrop{item.id}" type="button" class="btn btn-secondary btn-sm dropdown-toggle" data-bs-toggle="dropdown" aria-haspopup="true" aria-expanded="false">
                Actions
            </button>
            <div class="dropdown-menu" aria-labelledby="btnGroupDrop{item.id}">
                
            </div>
        </div>
    </div>

        '''
        data.append({
            'checkbox': f'<input type="checkbox" name="ids" class="bulk-checkbox" value="{item.id}">',
            'id': item.id,
        
            'exam_name': item.exam.exam_name if item.exam else 'Unknown Exam',
            'subject_name': item.subject.subject_name if item.subject else '-',
            'course_name': item.course.course_name if item.course else '-',
            'start_time': start_time,
            'duration': f'{item.exam_duration} min',
            'status': status,
            'marks': marks_display,
            'actions': actions

        })
    return JsonResponse({'draw': draw, 'recordsTotal': total_records, 'recordsFiltered': filtered_records, 'data': data})

# Student Submitted Exams Views
@login_required
def student_submitted_exams_list(request):
    """Render student submitted exams page for admin"""
    context = {
        'page_title': 'Student Submitted Exams',
    }
    return render(request, 'admin/students/student_submitted_exams.html', context)

@login_required
def student_submitted_exams_datatable(request):
    """DataTables server-side processing for all students' submitted exams"""
    draw = int(request.GET.get('draw', 1))
    start = int(request.GET.get('start', 0))
    length = int(request.GET.get('length', 10))
    search_value = request.GET.get('search[value]', '')
    
    # Query all exams
    query = StudentsExams.objects.filter(
        deleted_at__isnull=True
    ).select_related('student', 'exam', 'course', 'subject')

    if search_value:
        query = query.filter(
            Q(student__first_name__icontains=search_value) |
            Q(student__last_name__icontains=search_value) |
            Q(exam__exam_name__icontains=search_value) |
            Q(subject__subject_name__icontains=search_value) |
            Q(course__course_name__icontains=search_value)
        )
    
    # Newest first unless the user sorted a column
    ordering = datatable_ordering(request, {
        'student_name': 'student__first_name',
        'exam_name': 'exam__exam_name',
        'subject_name': 'subject__subject_name',
        'course_name': 'course__course_name',
        'start_time': 'start_time',
        'duration': 'exam_duration',
        'status': 'is_exam_ended',
    })
    
    total_records = StudentsExams.objects.filter(deleted_at__isnull=True).count()
    filtered_records = query.count()
    data_list = query.order_by(*ordering)[start:start+length]
    
    data = []
    for item in data_list:
        student_name = f"{item.student.first_name} {item.student.last_name}" if item.student else "Unknown Student"
        start_time = item.start_time.strftime('%Y-%m-%d %H:%M') if item.start_time else '-'
        
        # Determine status
        if item.is_exam_ended:
            status = '<span class="status-badge status-ended">Ended</span>'
        elif item.is_exam_started:
            status = '<span class="status-badge status-started">In Progress</span>'
        elif item.is_approved:
            status = '<span class="status-badge status-approved">Approved</span>'
        elif item.is_rescheduled:
            status = '<span class="status-badge status-rescheduled">Rescheduled</span>'
        else:
            status = '<span class="status-badge status-pending">Pending</span>'
        
        # Calculate total marks if available
        from django.db.models import Sum
        obj_marks = ObjectiveAnswers.objects.filter(assignment=item).aggregate(total=Sum('mark'))['total'] or 0
        desc_marks = DescriptiveAnswers.objects.filter(assignment=item).aggregate(total=Sum('mark'))['total'] or 0
        total_marks = float(obj_marks) + float(desc_marks)
        
        marks_display = f'{total_marks:.1f}' if total_marks > 0 else '-'
        
        # Actions - view answer sheet button
        actions = f'''
            <div class="btn-group" role="group">
        <button class="btn btn-info btn-sm mr-1" onclick="viewAnswerSheet({item.id})" title="View Answer Sheet">
                    <i class="bi bi-eye"></i> 
                </button>
        <div class="btn-group" role="group">
            <button id="btnGroupDrop{item.id}" type="button" class="btn btn-secondary btn-sm dropdown-toggle" data-bs-toggle="dropdown" aria-haspopup="true" aria-expanded="false">
                Actions
            </button>
            <div class="dropdown-menu" aria-labelledby="btnGroupDrop{item.id}">
                
            </div>
        </div>
    </div>
        '''   
        data.append({
            'checkbox': f'<input type="checkbox" name="ids" class="bulk-checkbox" value="{item.id}">',
            'id': item.id,
            'student_name': student_name,
            'exam_name': item.exam.exam_name if item.exam else 'Unknown Exam',
            'subject_name': item.subject.subject_name if item.subject else '-',
            'course_name': item.course.course_name if item.course else '-',
            'start_time': start_time,
            'duration': f'{item.exam_duration} min',
            'status': status,
            'marks': marks_display,
            'actions': actions
        })
        
    return JsonResponse({'draw': draw, 'recordsTotal': total_records, 'recordsFiltered': filtered_records, 'data': data})


@login_required
def student_assignment_list(request, submitted_only=False):
    """Render student assignment list page for Admin"""
    courses = Courses.objects.filter(status=1).order_by('course_name')
    page_title = 'Student Submitted Assignments' if submitted_only else 'Student Assignments'
    context = {
        'page_title': page_title,
        'courses': courses,
        'submitted_only': submitted_only,
    }
    return render(request, 'admin/students/student_assignment_list.html', context)

@login_required
def student_assignment_datatable(request):
    """DataTables server-side processing for all student assignments (Admin)"""
    draw = int(request.GET.get('draw', 1))
    start = int(request.GET.get('start', 0))
    length = int(request.GET.get('length', 10))
    search_value = request.GET.get('search[value]', '')
    
    # Query ALL assignments
    query = StudentsAssignment.objects.filter(
        deleted_at__isnull=True
    ).select_related('student', 'assignment', 'assignment__subject')

    submitted_only = request.GET.get('submitted_only') == 'true'
    
    if submitted_only:
        query = query.filter(submitted_on__isnull=False)

    if search_value:
        query = query.filter(
            Q(student__first_name__icontains=search_value) |
            Q(student__last_name__icontains=search_value) |
            Q(assignment__assignment_name__icontains=search_value) |
            Q(assignment__subject__subject_name__icontains=search_value)
        )

    # Ordering
    
    # Newest first unless the user sorted a column
    ordering = datatable_ordering(request, {
        'student_name': 'student__first_name',
        'assignment_name': 'assignment__assignment_name',
        'subject_name': 'assignment__subject__subject_name',
        'status': 'submitted_on',
    })
    if submitted_only and ordering == ['-id']:
        ordering = ['-submitted_on', '-id']  # most recent submission first
    
    total_records = StudentsAssignment.objects.filter(deleted_at__isnull=True).count()
    filtered_records = query.count()
    data_list = query.order_by(*ordering)[start:start+length]

    data = []
    data = []
    for index, item in enumerate(data_list):
        student_name = f"{item.student.first_name} {item.student.last_name}" if item.student else "Unknown"
        action_btn = ''
        delete_btn = ''
        status = ''

        # Determine status
        if item.submitted_on:
            status = '<span class="status-badge status-approved">Submitted</span>'
            # View Button
            action_btn = f'''
                <button class="btn-action btn-view" onclick="viewAnswerSheet({item.id})" title="View Answer Sheet">
                    <i class="bi bi-eye"></i> 
                </button>
            '''
        else:
            status = '<span class="status-badge status-pending">Pending</span>'
        
        # Delete Button (Now available for ALL assignments as per request)
        delete_btn = f'''<button class="btn-action btn-delete" onclick="deleteAssignment({item.id})" title="Delete Assignment">
                <i class="bi bi-trash"></i>
            </button>
        '''

        # Serial Number Calculation
        sno = start + index + 1

        data.append({
            'checkbox': f'<input type="checkbox" name="ids" class="bulk-checkbox" value="{item.id}">',
            'id': item.id,
            'sno': sno,
            'student_name': student_name,
            'assignment_name': item.assignment.assignment_name if item.assignment else 'Unknown',
            'subject_name': item.assignment.subject.subject_name if (item.assignment and item.assignment.subject) else '-',
            'status': status,
            'actions': f'<div class="action-buttons">{action_btn} {delete_btn}</div>'
        })
        
    return JsonResponse({'draw': draw, 'recordsTotal': total_records, 'recordsFiltered': filtered_records, 'data': data})

@login_required
def view_assignment_answer_sheet(request, id):
    """Display answer sheet for a student assignment"""
    student_assignment = get_object_or_404(StudentsAssignment, id=id, deleted_at__isnull=True)
    
    # Get answers
    answers = AssignmentAnswers.objects.filter(
        assignment=student_assignment.assignment, 
        student=student_assignment.student
    ).select_related('question').order_by('id')
    
    context = {
        'student_assignment': student_assignment,
        'answers': answers,
    }
    return render(request, 'admin/students/assignment_answer_sheet.html', context)

@login_required
def student_assignment_edit(request, id):
    """Placeholder for editing student assignment"""
    return HttpResponse("Edit functionality to be implemented.")

@csrf_exempt
@login_required
def student_assignment_delete(request, id):
    """Soft delete student assignment"""
    if request.method == 'POST':
        try:
            assignment = StudentsAssignment.objects.get(id=id)
            assignment.deleted_at = timezone.now()
            assignment.save()
            return JsonResponse({'success': True, 'message': 'Assignment deleted successfully.'})
        except StudentsAssignment.DoesNotExist:
            return JsonResponse({'success': False, 'message': 'Assignment not found.'})
    return JsonResponse({'success': False, 'message': 'Invalid request method.'})

@login_required
@require_POST
def update_assignment_marks(request, id):
    """Save one or all marks of a student's assignment answer sheet, then its total"""
    student_assignment = get_object_or_404(StudentsAssignment, id=id, deleted_at__isnull=True)
    sheet = AssignmentAnswers.objects.filter(
        assignment=student_assignment.assignment,
        student=student_assignment.student,
    )
    answers = {f'assignment:{a.id}': a for a in sheet.select_related('question')}

    with transaction.atomic():
        error = _save_marks(request, answers, 'marks_optained', lambda a: a.question.mark if a.question else None)
        if error:
            return error
        total = sheet.aggregate(total=Sum('marks_optained'))['total'] or 0
        student_assignment.total_marks = total
        student_assignment.save()
    return JsonResponse({'success': True, 'message': 'Marks updated successfully', 'total': total})

@login_required
@require_POST
def student_assignments_assign(request):
    """Assign an assignment to a student"""
    try:
        student_id = request.POST.get('student_id')
        assignment_id = request.POST.get('assignment_id')
        submission_date = request.POST.get('submission_date') # Due date
        
        if not all([student_id, assignment_id, submission_date]):
             return JsonResponse({'success': False, 'message': 'Missing required fields.'})
             
        student = Students.objects.get(id=student_id)
        assignment = Assignments.objects.get(id=assignment_id)
        
        # Check if already assigned (optional, but good practice)
        # Using submitted_on to track completion, so duplicate assignment might be weird if not completed.
        # But let's allow re-assignment or check existence.
        
        # Create assignment record
        StudentsAssignment.objects.create(
            student=student,
            assignment=assignment,
            submission_date=submission_date, # This is the "Submit on or before"
            created_by=request.user,
            updated_by=request.user # Assuming model might use these or just ignore if not in model
        )
        
        return JsonResponse({'success': True, 'message': 'Assignment assigned successfully.'})
        
    except Exception as e:
        return JsonResponse({'success': False, 'message': str(e)})

@login_required
def ajax_get_students_by_course(request, course_id=None):
    """Get active students for a course"""
    try:
        # If course_id is passed as arg (from url), use it. Else try GET param.
        if course_id is None:
            course_id = request.GET.get('course_id')
            
        # Students model does NOT have deleted_at. Use active=True.
        students = Students.objects.filter(course_applied_id=course_id, active=True).order_by('first_name', 'last_name').values('id', 'first_name', 'last_name', 'student_id')
        return JsonResponse({'students': list(students)})
    except Exception as e:
        import traceback
        print(traceback.format_exc())
        return JsonResponse({'error': str(e)}, status=400)

@login_required
def ajax_get_subjects_by_student(request, student_id=None):
    """Get subjects for a student"""
    try:
        if student_id is None:
            student_id = request.GET.get('student_id')

        # Use StudentsSubjects to find subjects assigned to the student
        # StudentsSubjects HAS deleted_at
        student_subjects = StudentsSubjects.objects.filter(
            student_id=student_id, 
            deleted_at__isnull=True
        ).select_related('subject')
        
        subjects = []
        for ss in student_subjects:
            if ss.subject:
                subjects.append({
                    'id': ss.subject.id, 
                    'name': ss.subject.subject_name,
                    'subject_name': ss.subject.subject_name,
                    'subject_code': ss.subject.subject_code
                })
                
        return JsonResponse({'subjects': subjects})
    except Exception as e:
        return JsonResponse({'error': str(e)}, status=400)

@login_required
def ajax_get_assignments_by_subject(request):
    """Get assignments for a subject"""
    subject_id = request.GET.get('subject_id')
    # Assignments HAS deleted_at
    assignments = Assignments.objects.filter(subject_id=subject_id, deleted_at__isnull=True).values('id', 'assignment_name')
    return JsonResponse({'assignments': list(assignments)})

@login_required
def media_library_json(request):
    """
    Returns a JSON list of media files for the media selector.
    Supports pagination and search.
    """
    page_number = request.GET.get('page', 1)
    search_query = request.GET.get('search', '')
    
    media_list = MediaLibrary.objects.all().order_by('-created_at')

    kind_filter = request.GET.get('kind', '')
    if kind_filter in MEDIA_KIND_ALIASES:
        media_list = media_list.filter(_media_type_filter_q(kind_filter))

    if search_query:
        media_list = media_list.filter(file_name__icontains=search_query)

    per_page = 18 # 6x3 grid
    paginator = Paginator(media_list, per_page)
    
    try:
        page_obj = paginator.page(page_number)
    except PageNotAnInteger:
        page_obj = paginator.page(1)
    except EmptyPage:
        # If page is out of range, return empty list (for infinite scroll/load more)
        page_obj = []

    data = []
    has_next = False
    next_page_number = None

    if hasattr(page_obj, 'has_next'):
        has_next = page_obj.has_next()
        if has_next:
            next_page_number = page_obj.next_page_number()

    if page_obj:
        for media in page_obj:
            media_url = ''
            if media.file_path:
                try:
                    media_url = media.file_path.url
                except:
                    media_url = ''

            kind = _media_kind(media)
            if kind == 'image':
                thumb_url = _media_thumb_url(media, media_url, kind)
            elif kind == 'video':
                thumb_url = media_url
            else:
                thumb_url = ''

            data.append({
                'id': media.id,
                'name': media.file_name or media.title or f"Media #{media.id}",
                'url': media_url,
                'thumb': thumb_url,
                'type': media.media_type or ('video' if media.file_type in ['mp4', 'webm', 'mov', 'avi'] else 'image'),
                'file_type': media.file_type or '',
                'dimensions': media.dimensions,
                'size': media.file_size
            })
            
    return JsonResponse({
        'success': True,
        'data': data,
        'has_next': has_next,
        'next_page': next_page_number
    })

@login_required
@require_POST
def media_library_upload_json(request):
    """
    Handles AJAX file uploads for the media library selector.
    """
    if 'file' in request.FILES:
        try:
            uploaded_file = request.FILES['file']
            
            media = MediaLibrary()
            media.file_name = uploaded_file.name
            media.file_path = uploaded_file
            media.file_type = uploaded_file.name.split('.')[-1].lower()
            media.file_size = f"{uploaded_file.size / 1024:.2f} KB"
            media.created_by = request.user
            media.updated_by = request.user
            media.created_at = timezone.now()
            
            # Dimension check for images
            if media.file_type in ['jpg', 'jpeg', 'png', 'gif', 'webp']:
                try:
                    img = Image.open(uploaded_file)
                    media.dimensions = f"{img.width}x{img.height}"
                    media.media_type = 'image'
                except:
                    media.media_type = 'file'
            elif media.file_type in ['mp4', 'avi', 'mov', 'wmv', 'flv', 'mkv', 'webm']:
                 media.media_type = 'video'
            else:
                media.media_type = 'file'
                
            # Set required thumbnail and slider paths
            media.thumb_file_path = media.file_path.url if hasattr(media.file_path, 'url') else ''
            media.slider_file_path = ''
            
            media.save()
            
            # Return the new media object data
            return JsonResponse({
                'success': True,
                'media': {
                    'id': media.id,
                    'name': media.file_name,
                    'url': media.file_path.url,
                    'thumb': media.file_path.url if media.media_type == 'image' else '/static/admin/img/file-icon.png'
                }
            })
            
        except Exception as e:
            return JsonResponse({'success': False, 'message': str(e)})
            
    return JsonResponse({'success': False, 'message': 'No file provided'})

# --- Video Library JSON API ---

@login_required
def video_library_json(request):
    """
    Returns a JSON list of videos for the selector.
    """
    page_number = request.GET.get('page', 1)
    search_query = request.GET.get('search', '')
    
    videos_list = Videos.objects.filter(deleted_at__isnull=True).order_by('-created_at')
    
    if search_query:
        videos_list = videos_list.filter(title__icontains=search_query)
        
    per_page = 12
    paginator = Paginator(videos_list, per_page)
    
    try:
        page_obj = paginator.page(page_number)
    except (PageNotAnInteger, EmptyPage):
        page_obj = []

    data = []
    has_next = False
    next_page_number = None

    if hasattr(page_obj, 'has_next'):
        has_next = page_obj.has_next()
        if has_next:
            next_page_number = page_obj.next_page_number()

    if page_obj:
        for video in page_obj:
            thumb_url = ''
            video_url = '#'
            vtype = 'video'
            
            if video.media:
                if video.media.thumb_file_path:
                    thumb_url = video.media.thumb_file_path
                elif video.media.file_path:
                    try:
                        thumb_url = video.media.file_path.url
                    except:
                        pass
                if video.media.file_path:
                    try:
                        video_url = video.media.file_path.url
                    except:
                        pass
                vtype = 'video'
            elif video.youtube:
                video_url = video.youtube.file_path or ''
                vtype = 'youtube'
                if video.youtube.thumb_file_path:
                    thumb_url = video.youtube.thumb_file_path
                elif video_url:
                    import re
                    yt_match = re.search(r'(?:v=|\/embed\/|\/1\/|\/v\/|https:\/\/youtu\.be\/|\/e\/)([^"&?\/\s]{11})', video_url)
                    if yt_match:
                        thumb_url = f"https://img.youtube.com/vi/{yt_match.group(1)}/hqdefault.jpg"

            data.append({
                'id': video.id,
                'title': video.title or f"Video #{video.id}",
                'thumb': thumb_url,
                'url': video_url,
                'type': vtype,
                'description': video.description or ''
            })
            
    return JsonResponse({
        'success': True,
        'data': data,
        'has_next': has_next,
        'next_page': next_page_number
    })

@login_required
@require_POST
def video_library_create_json(request):
    """
    Handles AJAX creation of a new Video.
    """
    try:
        title = request.POST.get('title')
        description = request.POST.get('description', '')
        upload_type = request.POST.get('upload_type', 'media')
        
        if not title:
            return JsonResponse({'success': False, 'message': 'Title is required'})

        video = Videos(
            title=title,
            description=description,
            created_by=request.user,
            updated_by=request.user,
            created_at=timezone.now()
        )
        
        with transaction.atomic():
            if upload_type == 'media':
                if 'video_file' in request.FILES:
                    uploaded_file = request.FILES['video_file']
                    media = MediaLibrary(
                        file_name=uploaded_file.name,
                        file_path=uploaded_file,
                        file_type=uploaded_file.name.split('.')[-1].lower(),
                        file_size=f"{uploaded_file.size / 1024:.2f} KB",
                        created_by=request.user,
                        updated_by=request.user,
                        created_at=timezone.now(),
                        media_type='video'
                    )
                    media.thumb_file_path = media.file_path.url if hasattr(media.file_path, 'url') else ''
                    media.save()
                    video.media = media
                else:
                    return JsonResponse({'success': False, 'message': 'Video file is required'})
            
            elif upload_type == 'youtube':
                youtube_url = request.POST.get('youtube_url')
                if youtube_url:
                    yt = YoutubeVideos(
                        file_path=youtube_url,
                        created_by=request.user,
                        updated_by=request.user,
                        created_at=timezone.now()
                    )
                    # Extract ID and Thumb
                    import re
                    video_id_match = re.search(r'(?:v=|\/)([0-9A-Za-z_-]{11}).*', youtube_url)
                    if video_id_match:
                        vid_id = video_id_match.group(1)
                        yt.thumb_file_path = f"https://img.youtube.com/vi/{vid_id}/mqdefault.jpg"
                    else:
                        yt.thumb_file_path = '/static/admin/img/youtube-icon.png'
                    
                    yt.save()
                    video.youtube = yt
                else:
                     return JsonResponse({'success': False, 'message': 'YouTube URL is required'})

            video.save()
        
        thumb_url = '/static/admin/img/video-icon.png'
        if video.media: thumb_url = video.media.thumb_file_path
        elif video.youtube: thumb_url = video.youtube.thumb_file_path

        return JsonResponse({
            'success': True,
            'video': {
                'id': video.id,
                'title': video.title,
                'thumb': thumb_url,
                'url': video.media.file_path.url if video.media else video.youtube.file_path,
                'type': 'video' if video.media else 'youtube',
            }
        })

    except Exception as e:
        return JsonResponse({'success': False, 'message': str(e)})


# --- YouTube Library JSON API ---

@login_required
def youtube_library_json(request):
    """
    Returns a JSON list of YouTube videos.
    """
    page_number = request.GET.get('page', 1)
    search_query = request.GET.get('search', '')
    
    yt_list = YoutubeVideos.objects.filter(deleted_at__isnull=True).order_by('-created_at')
    
    if search_query:
        yt_list = yt_list.filter(file_path__icontains=search_query)
        
    per_page = 12
    paginator = Paginator(yt_list, per_page)
    
    try:
        page_obj = paginator.page(page_number)
    except (PageNotAnInteger, EmptyPage):
        page_obj = []

    data = []
    has_next = False
    next_page_number = None

    if hasattr(page_obj, 'has_next'):
        has_next = page_obj.has_next()
        if has_next:
            next_page_number = page_obj.next_page_number()

    if page_obj:
        for yt in page_obj:
            yt_url = yt.file_path or ''
            thumb_url = yt.thumb_file_path or ''
            if not thumb_url and yt_url:
                import re
                yt_match = re.search(r'(?:v=|\/embed\/|\/1\/|\/v\/|https:\/\/youtu\.be\/|\/e\/)([^"&?\/\s]{11})', yt_url)
                if yt_match:
                    thumb_url = f"https://img.youtube.com/vi/{yt_match.group(1)}/hqdefault.jpg"

            data.append({
                'id': yt.id,
                'url': yt_url,
                'thumb': thumb_url,
                'name': yt_url,
                'type': 'youtube'
            })
            
    return JsonResponse({
        'success': True,
        'data': data,
        'has_next': has_next,
        'next_page': next_page_number
    })

@login_required
@require_POST
def youtube_library_create_json(request):
    """
    Handles AJAX creation of a new YouTube video.
    """
    try:
        url = request.POST.get('url')
        if not url:
            return JsonResponse({'success': False, 'message': 'URL is required'})
            
        yt = YoutubeVideos(
            file_path=url,
            created_by=request.user,
            updated_by=request.user,
            created_at=timezone.now()
        )
        
        # Extract ID and Thumb
        import re
        video_id_match = re.search(r'(?:v=|\/)([0-9A-Za-z_-]{11}).*', url)
        if video_id_match:
            vid_id = video_id_match.group(1)
            yt.thumb_file_path = f"https://img.youtube.com/vi/{vid_id}/mqdefault.jpg"
        else:
             yt.thumb_file_path = '/static/admin/img/youtube-icon.png'
            
        yt.save()
        
        return JsonResponse({
            'success': True,
            'youtube': {
                'id': yt.id,
                'url': yt.file_path,
                'thumb': yt.thumb_file_path,
                'name': yt.file_path
            }
        })
    except Exception as e:
        return JsonResponse({'success': False, 'message': str(e)})

# Question Management Views

@login_required
def question_descriptive_create(request, exam_id):
    """Create descriptive question"""
    exam = get_object_or_404(Exams, id=exam_id)
    
    if request.method == 'POST':
        form = DescriptiveQuestionsForm(request.POST)
        if form.is_valid():
            question = form.save(commit=False)
            question.exam = exam
            question.created_by = request.user
            question.updated_by = request.user
            question.created_at = timezone.now()
            question.save()
            if request.headers.get('x-requested-with') == 'XMLHttpRequest':
                return JsonResponse({
                    'success': True,
                    'message': 'Question added successfully!',
                    'data': {
                        'id': question.id,
                        'question': question.question,
                        'mark': question.mark,
                        'edit_url': reverse('question_descriptive_edit', args=[question.id]),
                        'delete_url': reverse('question_descriptive_delete', args=[question.id]),
                    }
                })
            messages.success(request, 'Question added successfully!')
            return redirect('exams_edit', exam_id=exam_id)
        else:
            if request.headers.get('x-requested-with') == 'XMLHttpRequest':
                return JsonResponse({
                    'success': False,
                    'message': 'Please correct the errors below.',
                    'errors': form.errors.get_json_data()
                })
            messages.error(request, 'Please correct the errors below.')
            return redirect('exams_edit', exam_id=exam_id)
    
    return redirect('exams_edit', exam_id=exam_id)

@login_required
def question_descriptive_edit(request, question_id):
    """Edit descriptive question"""
    question = get_object_or_404(DescriptiveQuestions, id=question_id)
    
    if request.method == 'POST':
        form = DescriptiveQuestionsForm(request.POST, instance=question)
        if form.is_valid():
            question = form.save(commit=False)
            question.updated_by = request.user
            question.updated_at = timezone.now()
            question.save()
            if request.headers.get('x-requested-with') == 'XMLHttpRequest':
                return JsonResponse({
                    'success': True,
                    'message': 'Question updated successfully!',
                    'data': {
                        'id': question.id,
                        'question': question.question,
                        'mark': question.mark,
                    }
                })
            messages.success(request, 'Question updated successfully!')
            return redirect('exams_edit', exam_id=question.exam.id)
        else:
            if request.headers.get('x-requested-with') == 'XMLHttpRequest':
                return JsonResponse({
                    'success': False,
                    'message': 'Please correct the errors below.',
                    'errors': form.errors.get_json_data()
                })
    
    return redirect('exams_edit', exam_id=question.exam.id)

@login_required
def question_descriptive_delete(request, question_id):
    """Delete descriptive question"""
    question = get_object_or_404(DescriptiveQuestions, id=question_id)
    exam_id = question.exam.id
    question.delete()
    if request.headers.get('x-requested-with') == 'XMLHttpRequest':
        return JsonResponse({
            'success': True,
            'message': 'Question deleted successfully!'
        })
    messages.success(request, 'Question deleted successfully!')
    return redirect('exams_edit', exam_id=exam_id)

@login_required
def question_objective_create(request, exam_id):
    """Create objective question"""
    exam = get_object_or_404(Exams, id=exam_id)
    
    if request.method == 'POST':
        form = ObjectiveQuestionsForm(request.POST)
        if form.is_valid():
            question = form.save(commit=False)
            question.exam = exam
            question.created_by = request.user
            question.updated_by = request.user
            question.created_at = timezone.now()
            question.save()
            if request.headers.get('x-requested-with') == 'XMLHttpRequest':
                return JsonResponse({
                    'success': True,
                    'message': 'Question added successfully!',
                    'data': {
                        'id': question.id,
                        'question': question.question,
                        'option1': question.option1,
                        'option2': question.option2,
                        'option3': question.option3,
                        'option4': question.option4,
                        'answer_option': question.answer_option,
                        'answer': question.answer,
                        'marks': float(question.marks),
                        'edit_url': reverse('question_objective_edit', args=[question.id]),
                        'delete_url': reverse('question_objective_delete', args=[question.id]),
                    }
                })
            messages.success(request, 'Question added successfully!')
            return redirect('exams_edit', exam_id=exam_id)
        else:
            if request.headers.get('x-requested-with') == 'XMLHttpRequest':
                return JsonResponse({
                    'success': False,
                    'message': 'Please correct the errors below.',
                    'errors': form.errors.get_json_data()
                })
            messages.error(request, 'Please correct the errors below.')
            return redirect('exams_edit', exam_id=exam_id)
            
    return redirect('exams_edit', exam_id=exam_id)

@login_required
def question_objective_edit(request, question_id):
    """Edit objective question"""
    question = get_object_or_404(ObjectiveQuestions, id=question_id)
    
    if request.method == 'POST':
        form = ObjectiveQuestionsForm(request.POST, instance=question)
        if form.is_valid():
            question = form.save(commit=False)
            question.updated_by = request.user
            question.updated_at = timezone.now()
            question.save()
            if request.headers.get('x-requested-with') == 'XMLHttpRequest':
                return JsonResponse({
                    'success': True,
                    'message': 'Question updated successfully!',
                    'data': {
                        'id': question.id,
                        'question': question.question,
                        'option1': question.option1,
                        'option2': question.option2,
                        'option3': question.option3,
                        'option4': question.option4,
                        'answer_option': question.answer_option,
                        'answer': question.answer,
                        'marks': float(question.marks),
                    }
                })
            messages.success(request, 'Question updated successfully!')
            return redirect('exams_edit', exam_id=question.exam.id)
        else:
            if request.headers.get('x-requested-with') == 'XMLHttpRequest':
                return JsonResponse({
                    'success': False,
                    'message': 'Please correct the errors below.',
                    'errors': form.errors.get_json_data()
                })
            
    return redirect('exams_edit', exam_id=question.exam.id)

@login_required
def question_objective_delete(request, question_id):
    """Delete objective question"""
    question = get_object_or_404(ObjectiveQuestions, id=question_id)
    exam_id = question.exam.id
    question.delete()
    if request.headers.get('x-requested-with') == 'XMLHttpRequest':
        return JsonResponse({
            'success': True,
            'message': 'Question deleted successfully!'
        })
    messages.success(request, 'Question deleted successfully!')
    return redirect('exams_edit', exam_id=exam_id)



@login_required
def student_exams_toggle_approval(request, id):
    if request.method == 'POST':
        try:
            student_exam = StudentsExams.objects.get(id=id)
            student_exam.is_approved = not student_exam.is_approved
            
            if student_exam.is_retest:
                student_exam.retest_status = 'approved' if student_exam.is_approved else 'pending'
                
            student_exam.updated_by = request.user
            student_exam.save()
            
            if student_exam.is_approved:
                # Send approval email to student
                subject = "Retest Exam Request Approved"
                message = f"Hello {student_exam.student.first_name},\n\nYour retest request for the exam '{student_exam.exam.exam_name}' has been approved.\n\nYou can now take the exam at the scheduled time.\n\nBest regards,\nTrinity Theological Seminary"
                send_mail(
                    subject,
                    message,
                    settings.DEFAULT_FROM_EMAIL,
                    [student_exam.student.email],
                    fail_silently=True
                )
            
            status = 'approved' if student_exam.is_approved else 'revoked'
            return JsonResponse({'success': True, 'message': f'Exam approval {status} successfully'})
        except StudentsExams.DoesNotExist:
            return JsonResponse({'success': False, 'message': 'Exam not found'})
        except Exception as e:
            return JsonResponse({'success': False, 'message': str(e)})
    return JsonResponse({'success': False, 'message': 'Invalid request method'})

@login_required
def student_exams_get(request, id):
    try:
        student_exam = StudentsExams.objects.get(id=id)
        
        exam_date = ''
        start_time = ''
        if student_exam.start_time:
            local_dt = convert_to_timezone(student_exam.start_time, student_exam.timezone)
            exam_date = local_dt.strftime('%Y-%m-%d')
            start_time = local_dt.strftime('%H:%M')

        student_user = student_exam.student.user
        role = student_user.user_roles.first().role.name if student_user.user_roles.exists() else None
        is_church_user = (role == "Church User")

        data = {
            'id': student_exam.id,
            'exam_date': exam_date,
            'start_time': start_time,
            'duration': student_exam.exam_duration,
            'timezone': student_exam.timezone,
            'is_retest': student_exam.is_retest,
            'retest_fee': str(student_exam.retest_fee or '0.00'),
            'is_church_user': is_church_user,
            'is_approved': student_exam.is_approved
        }
        return JsonResponse({'success': True, 'data': data})
    except StudentsExams.DoesNotExist:
        return JsonResponse({'success': False, 'message': 'Exam not found'})
    except Exception as e:
        return JsonResponse({'success': False, 'message': str(e)})

@login_required
def student_exams_update(request, id):
    if request.method == 'POST':
        try:
            student_exam = StudentsExams.objects.get(id=id)
            
            exam_date = request.POST.get('exam_date')
            start_time = request.POST.get('start_time')
            duration = request.POST.get('duration')
            timezone_val = request.POST.get('timezone')
            retest_fee_val = request.POST.get('retest_fee')
            
            tz_val = timezone_val or student_exam.timezone or 'UTC'
            if start_time and exam_date:
                # Combine date and time
                combined_dt_str = f"{exam_date} {start_time}"
                naive_start_time = datetime.strptime(combined_dt_str, '%Y-%m-%d %H:%M')
                student_exam.start_time = localize_datetime(naive_start_time, tz_val)
            
            if duration:
                student_exam.exam_duration = int(duration)
                
            if timezone_val:
                student_exam.timezone = timezone_val

            if not student_exam.is_exam_ended and student_exam.start_time and student_exam.exam_duration:
                student_exam.end_time = student_exam.start_time + timedelta(minutes=student_exam.exam_duration)
            
            # Update retest fee if applicable
            email_sent = False
            if student_exam.is_retest:
                student_user = student_exam.student.user
                role = student_user.user_roles.first().role.name if student_user.user_roles.exists() else None
                is_church_user = (role == "Church User")
                
                if retest_fee_val is not None:
                    from decimal import Decimal
                    new_fee = Decimal(retest_fee_val) if retest_fee_val else Decimal('0.00')
                    old_fee = student_exam.retest_fee
                    student_exam.retest_fee = new_fee
                    
                    # Create or update pending Payments record
                    from home.models import Payments
                    payment_code = f"RETEST-{student_exam.id}"
                    
                    if new_fee > 0:
                        payment, created = Payments.objects.get_or_create(
                            code=payment_code,
                            defaults={
                                'name': student_exam.student.get_full_name(),
                                'email': student_exam.student.email or '',
                                'phone': student_exam.student.phone_number or '',
                                'person_group': "student",
                                'amount': new_fee,
                                'message': f"Retest payment for exam: {student_exam.exam.exam_name}",
                                'is_paid': False,
                                'student': student_exam.student,
                            }
                        )
                        if not created:
                            # Update amount if not paid yet
                            if not payment.is_paid:
                                payment.amount = new_fee
                                payment.save()
                    else:
                        # If fee is set to 0, delete any pending unpaid payments
                        Payments.objects.filter(code=payment_code, is_paid=False).delete()
                    
                    # Notify student if the fee is suggested/updated (and greater than 0)
                    if new_fee > 0 and (old_fee is None or new_fee != old_fee):
                        subject = "Retest Exam Fee Decided"
                        message = (
                            f"Hello {student_exam.student.first_name},\n\n"
                            f"Your retest request for the exam '{student_exam.exam.exam_name}' has been reviewed.\n"
                            f"A retest fee of ${new_fee} has been set.\n\n"
                            f"Please login to your student portal, go to the scorecard page, and pay the fee using PayPal to activate your retest.\n\n"
                            f"Best regards,\n"
                            f"Trinity Theological Seminary"
                        )
                        send_mail(
                            subject,
                            message,
                            settings.DEFAULT_FROM_EMAIL,
                            [student_exam.student.email],
                            fail_silently=True
                        )
                        email_sent = True
            
            student_exam.updated_by = request.user
            student_exam.save()
            
            msg = 'Exam updated successfully.'
            if email_sent:
                msg += ' Student has been notified of the fee via email.'
            return JsonResponse({'success': True, 'message': msg})
        except StudentsExams.DoesNotExist:
            return JsonResponse({'success': False, 'message': 'Exam not found'})
        except Exception as e:
            return JsonResponse({'success': False, 'message': str(e)})
    return JsonResponse({'success': False, 'message': 'Invalid request method'})

@login_required
def mark_student_exam_retest_paid(request, id):
    if request.method == 'POST':
        try:
            student_exam = StudentsExams.objects.get(id=id)
            if not student_exam.is_retest or not student_exam.retest_fee or student_exam.retest_paid:
                return JsonResponse({'success': False, 'message': 'Invalid retest record or already paid.'}, status=400)
                
            with transaction.atomic():
                student_exam.retest_paid = True
                student_exam.is_approved = True
                student_exam.retest_status = 'approved'
                student_exam.updated_by = request.user
                student_exam.save()
                
                # Create corresponding Payments record so it reflects in payment history, dashboard, ledgers, etc.
                Payments.objects.create(
                    code=f"RETEST-{student_exam.id}",
                    name=student_exam.student.get_full_name(),
                    email=student_exam.student.email or '',
                    phone=student_exam.student.phone_number or '',
                    person_group="student",
                    amount=student_exam.retest_fee,
                    message=f"Retest payment for exam: {student_exam.exam.exam_name} (Marked paid manually)",
                    is_paid=True,
                    student=student_exam.student,
                )
                
                # Send approval email to student
                subject = "Retest Exam Request Approved"
                message = f"Hello {student_exam.student.first_name},\n\nYour offline payment for the retest fee has been received and your retest request for the exam '{student_exam.exam.exam_name}' has been approved.\n\nYou can now take the exam at the scheduled time.\n\nBest regards,\nTrinity Theological Seminary"
                
                send_mail(
                    subject,
                    message,
                    settings.DEFAULT_FROM_EMAIL,
                    [student_exam.student.email],
                    fail_silently=True
                )
                
            return JsonResponse({'success': True, 'message': 'Retest marked as paid and approved successfully'})
        except StudentsExams.DoesNotExist:
            return JsonResponse({'success': False, 'message': 'Retest record not found'}, status=404)
        except Exception as e:
            return JsonResponse({'success': False, 'message': str(e)}, status=500)
    return JsonResponse({'success': False, 'message': 'Invalid request method'}, status=405)

@login_required
def student_subjects_update(request, id):
    if request.method == 'POST':
        try:
            student_subject = StudentsSubjects.objects.get(id=id)
            
            subject_id = request.POST.get('subject_id')
            
            if subject_id:
                subject = get_object_or_404(Subjects, id=subject_id)
                student_subject.subject = subject
            
            student_subject.updated_by = request.user
            student_subject.save()
            
            return JsonResponse({'success': True, 'message': 'Subject updated successfully'})
        except StudentsSubjects.DoesNotExist:
            return JsonResponse({'success': False, 'message': 'Subject assignment not found'})
        except Exception as e:
            return JsonResponse({'success': False, 'message': str(e)})
    return JsonResponse({'success': False, 'message': 'Invalid request method'})

@login_required
def church_admin_applications_list(request):
    """
    List all church admin applications.
    """
    applications = list(
        ChurchAdminApplication.objects.select_related('student', 'church_code_settings').order_by('-id')
    )
    active_admins = list(
        ChurchAdmins.objects.filter(deleted_at__isnull=True)
        .select_related('student', 'church_code', 'church_code__branches')
        .order_by('-id')
    )

    # Link each approved application to the church admin record it created,
    # so the row can open that admin's detail page.
    admin_by_key = {}
    for admin in active_admins:
        key = (admin.student_id, (admin.name_of_church or '').strip().lower())
        admin_by_key.setdefault(key, admin)
    for app in applications:
        app.church_admin = None
        if app.status == 'approved':
            app.church_admin = admin_by_key.get(
                (app.student_id, (app.name_of_church or '').strip().lower())
            )

    tab = request.GET.get('tab', 'applications')
    if tab not in ('applications', 'active'):
        tab = 'applications'

    return render(request, 'admin/church_admin_applications.html', {
        'applications': applications,
        'active_admins': active_admins,
        'pending_count': sum(1 for a in applications if a.status == 'pending'),
        'active_tab': tab,
        'page_title': 'Church Admin Applications'
    })

@login_required
@require_POST
def approve_church_admin(request, application_id):
    """
    Approve a church admin application and create the ChurchAdmins record.
    """
    application = get_object_or_404(ChurchAdminApplication, id=application_id)
    
    if application.status != 'pending':
        return JsonResponse({'success': False, 'message': 'Application is already processed.'}, status=400)
    
    try:
        with transaction.atomic():
            # Create ChurchAdmins record
            from django.utils.crypto import get_random_string
            from home.models import ChurchAdmins
            
            church_code = get_random_string(6).upper()
            
            church_admin = ChurchAdmins.objects.create(
                student=application.student,
                name_of_church=application.name_of_church,
                name_of_paster=application.name_of_pastor,
                church_address=application.church_address,
                church_code=application.church_code_settings,
                code=church_code,
                amount=application.church_code_settings.amount if application.church_code_settings else 0.0,
                max_user_no=application.church_code_settings.max_user_no if application.church_code_settings else 0,
                current_user_no=1, # The admin themselves
                created_at=timezone.now(),
                updated_at=timezone.now(),
            )
            
            # Application status update
            application.status = 'approved'
            application.save()
            
            # Send Email
            subject = "Church Admin Application Approved"
            message = f"Hello {application.student.first_name},\n\nYour application to become a Church Admin for {application.name_of_church} has been approved.\n\nYour Church Code is: {church_code}\n\nYou can now log in as a Church Admin using your existing credentials.\n\nBest regards,\nTrinity Theological Seminary"
            
            send_mail(
                subject,
                message,
                settings.DEFAULT_FROM_EMAIL,
                [application.student.email],
                fail_silently=True
            )
            
            return JsonResponse({'success': True, 'message': 'Application approved successfully!'})
            
    except Exception as e:
        logger.error(f"Error approving church admin application: {e}")
        return JsonResponse({'success': False, 'message': str(e)}, status=500)

@login_required
@require_POST
def reject_church_admin(request, application_id):
    """
    Reject a church admin application.
    """
    application = get_object_or_404(ChurchAdminApplication, id=application_id)
    reason = request.POST.get('reason', 'No reason provided.')
    
    if application.status != 'pending':
        return JsonResponse({'success': False, 'message': 'Application is already processed.'}, status=400)
    
    application.status = 'rejected'
    application.rejection_reason = reason
    application.save()
    
    # Send Email
    subject = "Church Admin Application Update"
    message = f"Hello {application.student.first_name},\n\nWe regret to inform you that your application for the Church Admin role has been rejected.\n\nReason: {reason}\n\nBest regards,\nTrinity Theological Seminary"
    
    send_mail(
        subject,
        message,
        settings.DEFAULT_FROM_EMAIL,
        [application.student.email],
        fail_silently=True
    )
    
    return JsonResponse({'success': True, 'message': 'Application rejected successfully.'})


@login_required
def get_church_admin_application_details(request, application_id):
    """
    Fetch application details for viewing in a modal (AJAX)
    """
    try:
        app = ChurchAdminApplication.objects.get(id=application_id)
        data = {
            'id': app.id,
            'student_name': f"{app.student.first_name} {app.student.last_name}",
            'church_name': app.name_of_church,
            'pastor_name': app.name_of_pastor or "N/A",
            'church_address': app.church_address or "N/A",
            'package_name': app.church_code_settings.name,
            'package_price': str(app.church_code_settings.amount),
            'status': app.status,
            'rejection_reason': app.rejection_reason or "",
            'created_at': app.created_at.strftime('%Y-%m-%d %H:%M'),
        }
        return JsonResponse({'success': True, 'data': data})
    except ChurchAdminApplication.DoesNotExist:
        return JsonResponse({'success': False, 'message': 'Application not found'}, status=404)
    except Exception as e:
        return JsonResponse({'success': False, 'message': str(e)}, status=500)


def _can_bulk_upload(user):
    """The Admin role, or any role granted the 'bulk-upload-users' permission in Roles & Permissions."""
    from menu.templatetags.admin_tags import has_permission
    return has_permission(user, 'bulk-upload-users')


@login_required
def bulk_upload_church_users(request):
    """
    View for bulk uploading Church Admins and Church Users from the administrator panel.
    """
    if not _can_bulk_upload(request.user):
        messages.error(request, "You do not have permission to access the bulk upload page.")
        return redirect('users_list')

    import csv
    import io
    import uuid
    from django.utils.crypto import get_random_string
    from home.models import Users, Roles, RoleUsers, Students, ChurchAdmins, ChurchLoginCodeSettings, Payments, Languages, Countries

    packages = ChurchLoginCodeSettings.objects.filter(deleted_at__isnull=True).select_related('branches').order_by('-id')
    generated_password = get_random_string(10)
    report = None
    selected_upload_type = 'church_admin'

    if request.method == 'POST':
        upload_type = request.POST.get('upload_type', 'church_admin')
        selected_upload_type = upload_type
        common_password = request.POST.get('common_password', generated_password)
        default_package_id = request.POST.get('default_package_id')
        csv_file = request.FILES.get('csv_file')

        if not csv_file:
            messages.error(request, "Please upload an Excel or CSV file.")
        else:
            filename = csv_file.name.lower()
            rows_dict = []
            try:
                if filename.endswith('.csv'):
                    # Read CSV data and decode (handle UTF-8 with BOM)
                    file_data = csv_file.read().decode('utf-8-sig')
                    io_string = io.StringIO(file_data)
                    reader = csv.DictReader(io_string)
                    if reader.fieldnames:
                        reader.fieldnames = [str(h).strip().lower() for h in reader.fieldnames if h]
                    for row in reader:
                        cleaned_row = {str(k).strip().lower(): (str(v).strip() if v is not None else '') for k, v in row.items() if k}
                        rows_dict.append(cleaned_row)
                elif filename.endswith('.xlsx') or filename.endswith('.xls'):
                    import openpyxl
                    wb = openpyxl.load_workbook(csv_file, data_only=True)
                    ws = wb.active
                    excel_rows = list(ws.iter_rows(values_only=True))
                    if len(excel_rows) > 0:
                        # Clean headers (case-insensitive and trimmed)
                        headers = [str(cell).strip().lower() if cell is not None else '' for cell in excel_rows[0]]
                        headers = [h for h in headers if h]
                        
                        for r in excel_rows[1:]:
                            row_dict = {}
                            for idx, cell in enumerate(r):
                                if idx < len(headers):
                                    row_dict[headers[idx]] = str(cell).strip() if cell is not None else ''
                            if any(row_dict.values()):
                                rows_dict.append(row_dict)
                else:
                    messages.error(request, "Unsupported file format. Please upload an Excel (.xlsx/.xls) or CSV file.")
                    return redirect('bulk_upload_church_users')

                total_rows = 0
                success_count = 0
                failed_count = 0
                details = []

                default_language = Languages.objects.filter(language_name__iexact='English').first() or Languages.objects.first()
                default_timezone = getattr(settings, 'TIME_ZONE', 'UTC')

                for row_idx, row in enumerate(rows_dict, start=1):
                    total_rows += 1
                    
                    # Clean the row dict keys and values (keys lowercased and trimmed)
                    row = {str(k).strip().lower(): (str(v).strip() if v is not None else '') for k, v in row.items() if k}
                    
                    if upload_type in ('church_admin', 'church_user'):
                        raw_email = row.get('email', '')
                        email = raw_email.strip().lower()
                        first_name = row.get('first_name', '').strip()
                        last_name = row.get('last_name', '').strip()
                        
                        row_report = {
                            'row_number': row_idx,
                            'email': raw_email or 'N/A',
                            'name': f"{first_name} {last_name}".strip() or 'N/A',
                            'type_info': 'Church Admin' if upload_type == 'church_admin' else 'Church User',
                            'status': 'failed',
                            'message': ''
                        }

                        # Row validation
                        if not email:
                            row_report['message'] = "Missing email address."
                            details.append(row_report)
                            failed_count += 1
                            continue
                        if not first_name:
                            row_report['message'] = "Missing first_name."
                            details.append(row_report)
                            failed_count += 1
                            continue

                        # Check unique email in Users & Students case-insensitively
                        if Users.objects.filter(email__iexact=email).exists() or Students.objects.filter(email__iexact=email).exists():
                            row_report['message'] = f"Account with email {raw_email} already registered."
                            details.append(row_report)
                            failed_count += 1
                            continue

                        if upload_type == 'church_admin':
                            name_of_church = row.get('name_of_church', '').strip()
                            if not name_of_church:
                                row_report['message'] = "Missing name_of_church."
                                details.append(row_report)
                                failed_count += 1
                                continue

                            # Resolve package
                            package_id = row.get('church_code_id') or row.get('plan_id')
                            package_obj = None
                            if package_id:
                                package_obj = ChurchLoginCodeSettings.objects.filter(id=package_id, deleted_at__isnull=True).first()

                            if not package_obj:
                                row_report['message'] = "Missing or invalid church_code_id (Plan/Setting ID)."
                                details.append(row_report)
                                failed_count += 1
                                continue

                            # Resolve church code
                            code = row.get('code', '').strip()
                            if code:
                                if ChurchAdmins.objects.filter(code__iexact=code, deleted_at__isnull=True).exists():
                                    row_report['message'] = f"Church code '{code}' already in use."
                                    details.append(row_report)
                                    failed_count += 1
                                    continue
                            else:
                                code = get_random_string(6).upper()
                                while ChurchAdmins.objects.filter(code__iexact=code, deleted_at__isnull=True).exists():
                                    code = get_random_string(6).upper()

                            name_of_paster = row.get('name_of_paster', '').strip() or None
                            church_address = row.get('church_address', '').strip() or None

                            # DB Insertions inside transaction
                            try:
                                with transaction.atomic():
                                    student_id = f"CHA{uuid.uuid4().hex[:8].upper()}"
                                    student = Students.objects.create(
                                        student_id=student_id,
                                        first_name=first_name,
                                        last_name=last_name,
                                        email=email,
                                        language=default_language,
                                        timezone=default_timezone,
                                        status=True,
                                        active=True,
                                        is_paid=True,
                                        approve_date=timezone.now()
                                    )

                                    church_admin_obj = ChurchAdmins.objects.create(
                                        student=student,
                                        name_of_church=name_of_church,
                                        name_of_paster=name_of_paster,
                                        church_address=church_address,
                                        church_code=package_obj,
                                        code=code,
                                        amount=package_obj.amount,
                                        max_user_no=package_obj.max_user_no,
                                        current_user_no=1,
                                        is_paid=True,
                                        created_at=timezone.now(),
                                        updated_at=timezone.now()
                                    )

                                    user = Users.objects.create_user(
                                        email=email,
                                        username=student_id,
                                        password=common_password,
                                        name=f"{first_name} {last_name}".strip(),
                                        church_admin=church_admin_obj,
                                        is_active=True,
                                        created_at=timezone.now(),
                                        updated_at=timezone.now()
                                    )

                                    student.user = user
                                    student.save()

                                row_report['status'] = 'success'
                                row_report['message'] = f"Created Church Admin. Code: {code}"
                                success_count += 1
                            except Exception as inner_ex:
                                row_report['message'] = f"Database insertion error: {str(inner_ex)}"
                                failed_count += 1

                        elif upload_type == 'church_user':
                            church_code = row.get('church_code', '').strip()
                            if not church_code:
                                row_report['message'] = "Missing church_code."
                                details.append(row_report)
                                failed_count += 1
                                continue

                            # Fetch Church Admin (case-insensitive code)
                            church_admin_obj = ChurchAdmins.objects.filter(code__iexact=church_code, deleted_at__isnull=True).first()
                            if not church_admin_obj:
                                row_report['message'] = f"Church code '{church_code}' does not exist."
                                details.append(row_report)
                                failed_count += 1
                                continue

                            # Check User Limit
                            if church_admin_obj.max_user_no > 0 and church_admin_obj.current_user_no >= church_admin_obj.max_user_no:
                                row_report['message'] = f"User limit ({church_admin_obj.max_user_no}) reached for church code '{church_code}'."
                                details.append(row_report)
                                failed_count += 1
                                continue

                            # DB Insertions inside transaction
                            try:
                                with transaction.atomic():
                                    student_id = f"CHU{uuid.uuid4().hex[:8].upper()}"
                                    student = Students.objects.create(
                                        student_id=student_id,
                                        first_name=first_name,
                                        last_name=last_name,
                                        email=email,
                                        language=default_language,
                                        timezone=default_timezone,
                                        status=True,
                                        active=True,
                                        is_paid=True,
                                        approve_date=timezone.now()
                                    )

                                    user = Users.objects.create_user(
                                        email=email,
                                        username=student_id,
                                        password=common_password,
                                        name=f"{first_name} {last_name}".strip(),
                                        church_admin=church_admin_obj,
                                        is_active=True,
                                        created_at=timezone.now(),
                                        updated_at=timezone.now()
                                    )

                                    student.user = user
                                    student.save()

                                    # Assign role
                                    church_user_role = Roles.objects.filter(name="Church User").first()
                                    if church_user_role:
                                        RoleUsers.objects.create(user=user, role=church_user_role)

                                    # Increment user count
                                    church_admin_obj.current_user_no = (church_admin_obj.current_user_no or 0) + 1
                                    church_admin_obj.save()

                                row_report['status'] = 'success'
                                row_report['message'] = f"Created Church User under church '{church_admin_obj.name_of_church}'."
                                success_count += 1
                            except Exception as inner_ex:
                                row_report['message'] = f"Database insertion error: {str(inner_ex)}"
                                failed_count += 1

                        details.append(row_report)

                    elif upload_type == 'assign_exams':
                        raw_student_email = row.get('student_email', '')
                        student_email = raw_student_email.strip().lower()
                        exam_code = row.get('exam_code', '').strip()
                        
                        row_report = {
                            'row_number': row_idx,
                            'email': raw_student_email or 'N/A',
                            'name': f"Exam Code: {exam_code or 'N/A'}",
                            'type_info': 'Assign Exam',
                            'status': 'failed',
                            'message': ''
                        }

                        if not student_email:
                            row_report['message'] = "Missing student_email."
                            details.append(row_report)
                            failed_count += 1
                            continue
                        if not exam_code:
                            row_report['message'] = "Missing exam_code."
                            details.append(row_report)
                            failed_count += 1
                            continue

                        # Resolve Student (case-insensitive search on email and user__email)
                        student = Students.objects.filter(email__iexact=student_email).first()
                        if not student:
                            student = Students.objects.filter(user__email__iexact=student_email).first()
                        if not student:
                            row_report['message'] = f"Student with email {raw_student_email} not found."
                            details.append(row_report)
                            failed_count += 1
                            continue

                        # Resolve Exam (case-insensitive code)
                        from home.models import Exams
                        exam = Exams.objects.filter(code__iexact=exam_code, deleted_at__isnull=True).first()
                        if not exam:
                            row_report['message'] = f"Exam with code {exam_code} not found."
                            details.append(row_report)
                            failed_count += 1
                            continue

                        # Check if exam is already assigned to this student
                        from home.models import StudentsExams
                        if StudentsExams.objects.filter(student=student, exam=exam, deleted_at__isnull=True).exists():
                            row_report['message'] = "Exam is already assigned to this student."
                            details.append(row_report)
                            failed_count += 1
                            continue

                        # Create the assignment
                        try:
                            # Parse dates/duration if provided
                            start_time_str = row.get('start_time', '').strip()
                            end_time_str = row.get('end_time', '').strip()
                            duration_str = row.get('exam_duration', '').strip()
                            
                            duration = 180
                            if duration_str:
                                try:
                                    duration = int(duration_str)
                                except ValueError:
                                    pass

                            start_time_obj = None
                            if start_time_str:
                                for fmt in ('%Y-%m-%d %H:%M:%S', '%Y-%m-%d %H:%M', '%Y-%m-%d', '%d/%m/%Y %H:%M:%S', '%d/%m/%Y %H:%M', '%d/%m/%Y'):
                                    try:
                                        from datetime import datetime
                                        start_time_obj = timezone.make_aware(datetime.strptime(start_time_str, fmt))
                                        break
                                    except ValueError:
                                        continue
                            if not start_time_obj:
                                start_time_obj = timezone.now()

                            end_time_obj = None
                            if end_time_str:
                                for fmt in ('%Y-%m-%d %H:%M:%S', '%Y-%m-%d %H:%M', '%Y-%m-%d', '%d/%m/%Y %H:%M:%S', '%d/%m/%Y %H:%M', '%d/%m/%Y'):
                                    try:
                                        from datetime import datetime
                                        end_time_obj = timezone.make_aware(datetime.strptime(end_time_str, fmt))
                                        break
                                    except ValueError:
                                        continue
                            if not end_time_obj:
                                from datetime import timedelta
                                end_time_obj = start_time_obj + timedelta(minutes=duration)

                            with transaction.atomic():
                                StudentsExams.objects.create(
                                    student=student,
                                    course=student.course_applied,
                                    subject=exam.subject,
                                    exam=exam,
                                    start_time=start_time_obj,
                                    end_time=end_time_obj,
                                    timezone=default_timezone,
                                    exam_duration=duration,
                                    show_on_score=0,
                                    is_approved=True,
                                    created_by=request.user,
                                    updated_by=request.user
                                )
                            row_report['status'] = 'success'
                            row_report['message'] = f"Successfully assigned exam '{exam.exam_name}' to student."
                            success_count += 1
                        except Exception as inner_ex:
                            row_report['message'] = f"Database error during assign: {str(inner_ex)}"
                            failed_count += 1
                        
                        details.append(row_report)

                    elif upload_type == 'upload_marks':
                        raw_student_email = row.get('student_email', '')
                        student_email = raw_student_email.strip().lower()
                        exam_code = row.get('exam_code', '').strip()
                        marks_str = row.get('marks_obtained', '').strip()
                        
                        row_report = {
                            'row_number': row_idx,
                            'email': raw_student_email or 'N/A',
                            'name': f"Exam Code: {exam_code or 'N/A'}, Marks: {marks_str or 'N/A'}",
                            'type_info': 'Upload Marks',
                            'status': 'failed',
                            'message': ''
                        }

                        if not student_email:
                            row_report['message'] = "Missing student_email."
                            details.append(row_report)
                            failed_count += 1
                            continue
                        if not exam_code:
                            row_report['message'] = "Missing exam_code."
                            details.append(row_report)
                            failed_count += 1
                            continue
                        if not marks_str:
                            row_report['message'] = "Missing marks_obtained."
                            details.append(row_report)
                            failed_count += 1
                            continue

                        # Parse marks
                        try:
                            marks = int(float(marks_str))
                        except ValueError:
                            row_report['message'] = f"Invalid marks format: '{marks_str}'. Must be a number."
                            details.append(row_report)
                            failed_count += 1
                            continue

                        # Resolve Student (case-insensitive search on email and user__email)
                        student = Students.objects.filter(email__iexact=student_email).first()
                        if not student:
                            student = Students.objects.filter(user__email__iexact=student_email).first()
                        if not student:
                            row_report['message'] = f"Student with email {raw_student_email} not found."
                            details.append(row_report)
                            failed_count += 1
                            continue

                        # Resolve Exam (case-insensitive code)
                        from home.models import Exams
                        exam = Exams.objects.filter(code__iexact=exam_code, deleted_at__isnull=True).first()
                        if not exam:
                            row_report['message'] = f"Exam with code '{exam_code}' not found."
                            details.append(row_report)
                            failed_count += 1
                            continue

                        # Check if exam is already assigned to this student
                        from home.models import StudentsExams
                        student_exam = StudentsExams.objects.filter(student=student, exam=exam, deleted_at__isnull=True).first()

                        try:
                            # Parse dates/duration if provided
                            start_time_str = row.get('start_time', '').strip()
                            end_time_str = row.get('end_time', '').strip()
                            duration_str = row.get('exam_duration', '').strip()
                            
                            duration = 180
                            if duration_str:
                                try:
                                    duration = int(duration_str)
                                except ValueError:
                                    pass

                            start_time_obj = None
                            if start_time_str:
                                for fmt in ('%Y-%m-%d %H:%M:%S', '%Y-%m-%d %H:%M', '%Y-%m-%d', '%d/%m/%Y %H:%M:%S', '%d/%m/%Y %H:%M', '%d/%m/%Y'):
                                    try:
                                        from datetime import datetime
                                        start_time_obj = timezone.make_aware(datetime.strptime(start_time_str, fmt))
                                        break
                                    except ValueError:
                                        continue
                            if not start_time_obj:
                                start_time_obj = timezone.now()

                            end_time_obj = None
                            if end_time_str:
                                for fmt in ('%Y-%m-%d %H:%M:%S', '%Y-%m-%d %H:%M', '%Y-%m-%d', '%d/%m/%Y %H:%M:%S', '%d/%m/%Y %H:%M', '%d/%m/%Y'):
                                    try:
                                        from datetime import datetime
                                        end_time_obj = timezone.make_aware(datetime.strptime(end_time_str, fmt))
                                        break
                                    except ValueError:
                                        continue
                            if not end_time_obj:
                                from datetime import timedelta
                                end_time_obj = start_time_obj + timedelta(minutes=duration)

                            with transaction.atomic():
                                if not student_exam:
                                    student_exam = StudentsExams.objects.create(
                                        student=student,
                                        course=student.course_applied,
                                        subject=exam.subject,
                                        exam=exam,
                                        start_time=start_time_obj,
                                        end_time=end_time_obj,
                                        timezone=default_timezone,
                                        exam_duration=duration,
                                        show_on_score=marks,
                                        is_approved=True,
                                        is_exam_started=True,
                                        is_exam_ended=True,
                                        created_by=request.user,
                                        updated_by=request.user
                                    )
                                    row_report['message'] = f"Assigned exam '{exam.exam_name}' and uploaded score of {marks} marks."
                                else:
                                    # Update marks on existing assignment
                                    student_exam.is_exam_started = True
                                    student_exam.is_exam_ended = True
                                    student_exam.show_on_score = marks
                                    student_exam.is_approved = True
                                    if start_time_str:
                                        student_exam.start_time = start_time_obj
                                    if end_time_str:
                                        student_exam.end_time = end_time_obj
                                    if duration_str:
                                        student_exam.exam_duration = duration
                                    student_exam.updated_by = request.user
                                    student_exam.save()
                                    row_report['message'] = f"Updated exam '{exam.exam_name}' and registered score of {marks} marks."
                                
                            row_report['status'] = 'success'
                            success_count += 1
                        except Exception as inner_ex:
                            row_report['message'] = f"Database error during update: {str(inner_ex)}"
                            failed_count += 1

                        details.append(row_report)

                    elif upload_type == 'upload_exams':
                        subject_code = row.get('subject_code', '').strip()
                        exam_code = row.get('exam_code', '').strip()
                        exam_name = row.get('exam_name', '').strip()
                        exam_type = row.get('exam_type', '').strip().lower()
                        
                        row_report = {
                            'row_number': row_idx,
                            'email': 'N/A',
                            'name': f"Subject: {subject_code or 'N/A'}, Exam: {exam_code or 'N/A'}",
                            'type_info': 'Upload Exam',
                            'status': 'failed',
                            'message': ''
                        }

                        if not subject_code:
                            row_report['message'] = "Missing subject_code."
                            details.append(row_report)
                            failed_count += 1
                            continue
                        if not exam_code:
                            row_report['message'] = "Missing exam_code."
                            details.append(row_report)
                            failed_count += 1
                            continue
                        if not exam_type or exam_type not in ('objective', 'descriptive'):
                            row_report['message'] = f"Invalid or missing exam_type: '{exam_type}'. Must be 'objective' or 'descriptive'."
                            details.append(row_report)
                            failed_count += 1
                            continue

                        # Resolve Subject (case-insensitive subject_code)
                        subject = Subjects.objects.filter(subject_code__iexact=subject_code, deleted_at__isnull=True).first()
                        if not subject:
                            row_report['message'] = f"Subject with code '{subject_code}' not found."
                            details.append(row_report)
                            failed_count += 1
                            continue

                        # Check if exam with exam_code already exists (case-insensitive exam_code)
                        from home.models import Exams
                        exam = Exams.objects.filter(code__iexact=exam_code, deleted_at__isnull=True).first()
                        
                        try:
                            with transaction.atomic():
                                if exam:
                                    # Update existing exam
                                    exam.subject = subject
                                    if exam_name:
                                        exam.exam_name = exam_name
                                    exam.exam_type = exam_type
                                    exam.updated_by = request.user
                                    exam.save()
                                    row_report['message'] = f"Updated existing Exam '{exam.exam_name}' under subject '{subject.subject_name}'."
                                else:
                                    # Create new exam
                                    exam = Exams.objects.create(
                                        code=exam_code,
                                        subject=subject,
                                        exam_name=exam_name or f"Exam {exam_code}",
                                        exam_type=exam_type,
                                        status=True,
                                        created_by=request.user,
                                        updated_by=request.user
                                    )
                                    row_report['message'] = f"Created Exam '{exam.exam_name}' under subject '{subject.subject_name}'."

                            row_report['status'] = 'success'
                            success_count += 1
                        except Exception as inner_ex:
                            row_report['message'] = f"Database error during exam creation: {str(inner_ex)}"
                            failed_count += 1

                        details.append(row_report)

                    elif upload_type == 'upload_questions':
                        exam_code = row.get('exam_code', '').strip()
                        question_text = row.get('question_text', '').strip()
                        marks_str = row.get('marks', '').strip()
                        
                        row_report = {
                            'row_number': row_idx,
                            'email': 'N/A',
                            'name': f"Exam Code: {exam_code or 'N/A'}, Question: {question_text[:30] if question_text else 'N/A'}",
                            'type_info': 'Upload Question',
                            'status': 'failed',
                            'message': ''
                        }

                        if not exam_code:
                            row_report['message'] = "Missing exam_code."
                            details.append(row_report)
                            failed_count += 1
                            continue
                        if not question_text:
                            row_report['message'] = "Missing question_text."
                            details.append(row_report)
                            failed_count += 1
                            continue

                        # Resolve Exam (case-insensitive)
                        from home.models import Exams
                        exam = Exams.objects.filter(code__iexact=exam_code, deleted_at__isnull=True).first()
                        if not exam:
                            row_report['message'] = f"Exam with code '{exam_code}' not found. Please upload the Exam definition first."
                            details.append(row_report)
                            failed_count += 1
                            continue

                        try:
                            with transaction.atomic():
                                if exam.exam_type == 'descriptive':
                                    from home.models import DescriptiveQuestions
                                    # Default marks to 5 if not provided or invalid
                                    try:
                                        marks = int(float(marks_str)) if marks_str else 5
                                    except ValueError:
                                        marks = 5
                                    
                                    DescriptiveQuestions.objects.create(
                                        exam=exam,
                                        question=question_text,
                                        mark=marks,
                                        created_by=request.user,
                                        updated_by=request.user
                                    )
                                    row_report['message'] = f"Added descriptive question to Exam '{exam.exam_name}' (Marks: {marks})."
                                
                                elif exam.exam_type == 'objective':
                                    from home.models import ObjectiveQuestions
                                    option1 = row.get('option1', '').strip()
                                    option2 = row.get('option2', '').strip()
                                    option3 = row.get('option3', '').strip() or None
                                    option4 = row.get('option4', '').strip() or None
                                    answer_option = row.get('answer_option', '').strip()
                                    
                                    if not option1 or not option2:
                                        row_report['message'] = "Objective questions require option1 and option2."
                                        raise ValueError("Missing options")
                                    if not answer_option or answer_option not in ('1', '2', '3', '4'):
                                        row_report['message'] = "Objective questions require answer_option (1, 2, 3, or 4)."
                                        raise ValueError("Missing/invalid answer option")

                                    # Set answer text
                                    answer = None
                                    if answer_option == '1':
                                        answer = option1
                                    elif answer_option == '2':
                                        answer = option2
                                    elif answer_option == '3':
                                        answer = option3
                                    elif answer_option == '4':
                                        answer = option4

                                    # Default marks to 1 if not provided or invalid
                                    from decimal import Decimal
                                    try:
                                        marks = Decimal(marks_str) if marks_str else Decimal('1.00')
                                    except Exception:
                                        marks = Decimal('1.00')

                                    ObjectiveQuestions.objects.create(
                                        exam=exam,
                                        question=question_text,
                                        option1=option1,
                                        option2=option2,
                                        option3=option3,
                                        option4=option4,
                                        answer_option=answer_option,
                                        answer=answer,
                                        marks=marks,
                                        created_by=request.user,
                                        updated_by=request.user
                                    )
                                    row_report['message'] = f"Added objective question to Exam '{exam.exam_name}' (Marks: {marks})."

                            row_report['status'] = 'success'
                            success_count += 1
                        except Exception as inner_ex:
                            if not row_report['message']:
                                row_report['message'] = f"Database error during question creation: {str(inner_ex)}"
                            failed_count += 1

                        details.append(row_report)

                report = {
                    'total': total_rows,
                    'success': success_count,
                    'failed': failed_count,
                    'details': details
                }
                
                failed_rows = []
                for item in details:
                    if item.get('status') == 'failed':
                        row_idx = item.get('row_number')
                        if 1 <= row_idx <= len(rows_dict):
                            orig_row = rows_dict[row_idx - 1]
                            failed_row_copy = dict(orig_row)
                            failed_row_copy['failure_reason'] = item.get('message', '')
                            failed_rows.append(failed_row_copy)
                            
                if failed_count > 0:
                    request.session['bulk_upload_failed_rows'] = failed_rows
                    request.session['bulk_upload_failed_type'] = upload_type
                else:
                    request.session.pop('bulk_upload_failed_rows', None)
                    request.session.pop('bulk_upload_failed_type', None)
                messages.success(request, f"Bulk upload completed: {success_count} accounts created, {failed_count} failed.")
            except Exception as e:
                messages.error(request, f"Error processing CSV file: {str(e)}")

    context = {
        'packages': packages,
        'generated_password': generated_password,
        'report': report,
        'selected_upload_type': selected_upload_type,
        'page_title': 'Bulk Upload Profiles'
    }
    return render(request, 'admin/bulk_upload.html', context)


@login_required
def download_bulk_template(request, type_name):
    """
    Generate and download sample Excel file for bulk upload templates.
    """
    if not _can_bulk_upload(request.user):
        return HttpResponse("Unauthorized", status=403)

    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Template"

    if type_name == 'church_admin':
        headers = ['first_name', 'last_name', 'email', 'name_of_church', 'name_of_paster', 'church_address', 'church_code_id', 'code']
        sample_row = ['John', 'Doe', 'john.doe@example.com', 'Grace Cathedral', 'Pastor John Smith', '123 Faith Road, City', '1', 'GRACE01']
        filename = "church_admin_template.xlsx"
    elif type_name == 'church_user':
        headers = ['first_name', 'last_name', 'email', 'church_code']
        sample_row = ['Jane', 'Smith', 'jane.smith@example.com', 'GRACE01']
        filename = "church_user_template.xlsx"
    elif type_name == 'assign_exams':
        headers = ['student_email', 'exam_code', 'start_time', 'end_time', 'exam_duration']
        sample_row = ['jane.smith@example.com', 'EXAM01', '2026-07-16 09:00:00', '2026-07-16 12:00:00', '180']
        filename = "assign_exams_template.xlsx"
    elif type_name == 'upload_marks':
        headers = ['student_email', 'exam_code', 'marks_obtained', 'start_time', 'end_time', 'exam_duration']
        sample_row = ['jane.smith@example.com', 'EXAM01', '85', '2026-07-16 09:00:00', '2026-07-16 12:00:00', '180']
        filename = "upload_marks_template.xlsx"
    elif type_name == 'upload_exams':
        headers = ['subject_code', 'exam_code', 'exam_name', 'exam_type']
        sample_row = ['SUB01', 'EXAM01', 'New Testament Theology', 'objective']
        filename = "upload_exams_template.xlsx"
    elif type_name == 'upload_questions':
        headers = ['exam_code', 'question_text', 'marks', 'option1', 'option2', 'option3', 'option4', 'answer_option']
        sample_row = ['EXAM01', 'Who was the first king of Israel?', '1', 'Saul', 'David', 'Solomon', 'Samuel', '1']
        filename = "upload_questions_template.xlsx"
    else:
        from django.http import HttpResponse
        return HttpResponse("Invalid template type", status=400)

    ws.append(headers)
    ws.append(sample_row)

    from django.http import HttpResponse
    response = HttpResponse(content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    response['Content-Disposition'] = f'attachment; filename={filename}'
    wb.save(response)
    return response


@login_required
def download_failed_rows(request):
    """
    Download Excel spreadsheet containing only the failed rows from the last bulk upload execution.
    """
    if not _can_bulk_upload(request.user):
        return HttpResponse("Unauthorized", status=403)

    failed_rows = request.session.get('bulk_upload_failed_rows')
    failed_type = request.session.get('bulk_upload_failed_type')

    if not failed_rows or not failed_type:
        messages.error(request, "No failed rows found to download.")
        return redirect('bulk_upload_church_users')

    headers_map = {
        'church_admin': ['first_name', 'last_name', 'email', 'name_of_church', 'name_of_paster', 'church_address', 'church_code_id', 'code'],
        'church_user': ['first_name', 'last_name', 'email', 'church_code'],
        'assign_exams': ['student_email', 'exam_code', 'start_time', 'end_time', 'exam_duration'],
        'upload_marks': ['student_email', 'exam_code', 'marks_obtained', 'start_time', 'end_time', 'exam_duration'],
        'upload_exams': ['subject_code', 'exam_code', 'exam_name', 'exam_type'],
        'upload_questions': ['exam_code', 'question_text', 'marks', 'option1', 'option2', 'option3', 'option4', 'answer_option']
    }

    headers = headers_map.get(failed_type, [])
    if not headers:
        messages.error(request, "Invalid uploader type.")
        return redirect('bulk_upload_church_users')

    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Failed Rows"

    # Add error_message column
    file_headers = headers + ['error_message']
    ws.append(file_headers)

    for row in failed_rows:
        row_values = []
        for h in headers:
            row_values.append(row.get(h, ''))
        row_values.append(row.get('failure_reason', ''))
        ws.append(row_values)

    from django.http import HttpResponse
    response = HttpResponse(content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    response['Content-Disposition'] = f'attachment; filename=failed_rows_{failed_type}.xlsx'
    wb.save(response)
    return response


@login_required
def church_students_list(request):
    """
    List all students associated with a church (church admins and users under them).
    """
    from home.models import Students
    qs = Students.objects.filter(user__church_admin__isnull=False).select_related('user', 'user__church_admin').order_by("-id")
    
    # get page size from query param (with sensible defaults)
    try:
        per_page = int(request.GET.get("per_page", 25))
    except ValueError:
        per_page = 25
    if per_page <= 0:
        per_page = 25

    paginator = Paginator(qs, per_page)

    page = request.GET.get("page", 1)
    try:
        page_obj = paginator.page(page)
    except PageNotAnInteger:
        page_obj = paginator.page(1)
    except EmptyPage:
        page_obj = paginator.page(paginator.num_pages)

    # optional: preserve GET params for pagination links
    get_params = request.GET.copy()
    if "page" in get_params:
        del get_params["page"]
    querystring = get_params.urlencode()

    context = {
        "page_obj": page_obj,
        "paginator": paginator,
        "is_paginated": page_obj.has_other_pages(),
        "per_page": per_page,
        "querystring": querystring,
        "page_title": "Church Users",
    }
    return render(request, "admin/users/church_students_list.html", context)

@login_required
@require_POST
def pages_bulk_delete(request):
    ids = request.POST.getlist('ids')
    if not ids:
        import json
        try:
            ids = json.loads(request.body).get('ids', [])
        except:
            pass
    if ids:
        Pages.objects.filter(id__in=ids).update(deleted_at=timezone.now())
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': True, 'message': f'Successfully deleted {len(ids)} items'})
        messages.success(request, f'Successfully deleted {len(ids)} items!')
    else:
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': False, 'message': 'No items selected'}, status=400)
        messages.warning(request, 'No items selected for deletion.')
    return redirect('pages_list')

@login_required
@require_POST
def course_bulk_delete(request):
    ids = request.POST.getlist('ids')
    if not ids:
        import json
        try:
            ids = json.loads(request.body).get('ids', [])
        except:
            pass
    if ids:
        Courses.objects.filter(id__in=ids).delete()
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': True, 'message': f'Successfully deleted {len(ids)} items'})
        messages.success(request, f'Successfully deleted {len(ids)} items!')
    else:
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': False, 'message': 'No items selected'}, status=400)
        messages.warning(request, 'No items selected for deletion.')
    return redirect('course_list')

@login_required
@require_POST
def student_books_bulk_delete(request):
    ids = request.POST.getlist('ids')
    if not ids:
        import json
        try:
            ids = json.loads(request.body).get('ids', [])
        except:
            pass
    if ids:
        StudentBooks.objects.filter(id__in=ids).update(deleted_at=timezone.now())
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': True, 'message': f'Successfully deleted {len(ids)} items'})
        messages.success(request, f'Successfully deleted {len(ids)} items!')
    else:
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': False, 'message': 'No items selected'}, status=400)
        messages.warning(request, 'No items selected for deletion.')
    return redirect('student_books_list')

@login_required
@require_POST
def student_subjects_bulk_delete(request):
    ids = request.POST.getlist('ids')
    if not ids:
        import json
        try:
            ids = json.loads(request.body).get('ids', [])
        except:
            pass
    if ids:
        StudentSubjects.objects.filter(id__in=ids).update(deleted_at=timezone.now())
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': True, 'message': f'Successfully deleted {len(ids)} items'})
        messages.success(request, f'Successfully deleted {len(ids)} items!')
    else:
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': False, 'message': 'No items selected'}, status=400)
        messages.warning(request, 'No items selected for deletion.')
    return redirect('student_subjects_list')

@login_required
@require_POST
def student_instructors_bulk_delete(request):
    ids = request.POST.getlist('ids')
    if not ids:
        import json
        try:
            ids = json.loads(request.body).get('ids', [])
        except:
            pass
    if ids:
        StudentInstructors.objects.filter(id__in=ids).update(deleted_at=timezone.now())
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': True, 'message': f'Successfully deleted {len(ids)} items'})
        messages.success(request, f'Successfully deleted {len(ids)} items!')
    else:
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': False, 'message': 'No items selected'}, status=400)
        messages.warning(request, 'No items selected for deletion.')
    return redirect('student_instructors_list')

@login_required
@require_POST
def student_uploads_bulk_delete(request):
    ids = request.POST.getlist('ids')
    if not ids:
        import json
        try:
            ids = json.loads(request.body).get('ids', [])
        except:
            pass
    if ids:
        StudentUploads.objects.filter(id__in=ids).update(deleted_at=timezone.now())
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': True, 'message': f'Successfully deleted {len(ids)} items'})
        messages.success(request, f'Successfully deleted {len(ids)} items!')
    else:
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': False, 'message': 'No items selected'}, status=400)
        messages.warning(request, 'No items selected for deletion.')
    return redirect('student_uploads_list')

@login_required
@require_POST
def student_submitted_exams_bulk_delete(request):
    ids = request.POST.getlist('ids')
    if not ids:
        import json
        try:
            ids = json.loads(request.body).get('ids', [])
        except:
            pass
    if ids:
        StudentsExams.objects.filter(id__in=ids).update(deleted_at=timezone.now())
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': True, 'message': f'Successfully deleted {len(ids)} items'})
        messages.success(request, f'Successfully deleted {len(ids)} items!')
    else:
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': False, 'message': 'No items selected'}, status=400)
        messages.warning(request, 'No items selected for deletion.')
    return redirect('student_submitted_exams_list')

@login_required
@require_POST
def student_submitted_assignment_bulk_delete(request):
    ids = request.POST.getlist('ids')
    if not ids:
        import json
        try:
            ids = json.loads(request.body).get('ids', [])
        except:
            pass
    if ids:
        StudentsAssignment.objects.filter(id__in=ids).update(deleted_at=timezone.now())
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': True, 'message': f'Successfully deleted {len(ids)} items'})
        messages.success(request, f'Successfully deleted {len(ids)} items!')
    else:
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': False, 'message': 'No items selected'}, status=400)
        messages.warning(request, 'No items selected for deletion.')
    return redirect('student_submitted_assignment_list')

@login_required
@require_POST
def student_exams_bulk_delete(request):
    ids = request.POST.getlist('ids')
    if not ids:
        import json
        try:
            ids = json.loads(request.body).get('ids', [])
        except:
            pass
    if ids:
        StudentExams.objects.filter(id__in=ids).update(deleted_at=timezone.now())
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': True, 'message': f'Successfully deleted {len(ids)} items'})
        messages.success(request, f'Successfully deleted {len(ids)} items!')
    else:
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': False, 'message': 'No items selected'}, status=400)
        messages.warning(request, 'No items selected for deletion.')
    return redirect('student_exams_list')

@login_required
@require_POST
def student_assignment_bulk_delete(request):
    ids = request.POST.getlist('ids')
    if not ids:
        import json
        try:
            ids = json.loads(request.body).get('ids', [])
        except:
            pass
    if ids:
        StudentAssignment.objects.filter(id__in=ids).update(deleted_at=timezone.now())
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': True, 'message': f'Successfully deleted {len(ids)} items'})
        messages.success(request, f'Successfully deleted {len(ids)} items!')
    else:
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': False, 'message': 'No items selected'}, status=400)
        messages.warning(request, 'No items selected for deletion.')
    return redirect('student_assignment_list')

@login_required
@require_POST
def student_bulk_delete(request):
    ids = request.POST.getlist('ids')
    if not ids:
        import json
        try:
            ids = json.loads(request.body).get('ids', [])
        except:
            pass
    if ids:
        Students.objects.filter(id__in=ids).update(deleted_at=timezone.now())
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': True, 'message': f'Successfully deleted {len(ids)} items'})
        messages.success(request, f'Successfully deleted {len(ids)} items!')
    else:
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': False, 'message': 'No items selected'}, status=400)
        messages.warning(request, 'No items selected for deletion.')
    return redirect('student_list')

@login_required
@require_POST
def application_bulk_delete(request):
    ids = request.POST.getlist('ids')
    if not ids:
        import json
        try:
            ids = json.loads(request.body).get('ids', [])
        except:
            pass
    if ids:
        Applications.objects.filter(id__in=ids).update(deleted_at=timezone.now())
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': True, 'message': f'Successfully deleted {len(ids)} items'})
        messages.success(request, f'Successfully deleted {len(ids)} items!')
    else:
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': False, 'message': 'No items selected'}, status=400)
        messages.warning(request, 'No items selected for deletion.')
    return redirect('application_list')

@login_required
@require_POST
def staff_bulk_delete(request):
    ids = request.POST.getlist('ids')
    if not ids:
        import json
        try:
            ids = json.loads(request.body).get('ids', [])
        except:
            pass
    if ids:
        Staffs.objects.filter(id__in=ids).update(deleted_at=timezone.now())
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': True, 'message': f'Successfully deleted {len(ids)} items'})
        messages.success(request, f'Successfully deleted {len(ids)} items!')
    else:
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': False, 'message': 'No items selected'}, status=400)
        messages.warning(request, 'No items selected for deletion.')
    return redirect('staff_list')

@login_required
@require_POST
def assignment_bulk_delete(request):
    ids = request.POST.getlist('ids')
    if not ids:
        import json
        try:
            ids = json.loads(request.body).get('ids', [])
        except:
            pass
    if ids:
        Assignments.objects.filter(id__in=ids).update(deleted_at=timezone.now())
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': True, 'message': f'Successfully deleted {len(ids)} items'})
        messages.success(request, f'Successfully deleted {len(ids)} items!')
    else:
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': False, 'message': 'No items selected'}, status=400)
        messages.warning(request, 'No items selected for deletion.')
    return redirect('assignment_list')

@login_required
@require_POST
def reference_bulk_delete(request):
    ids = request.POST.getlist('ids')
    if not ids:
        import json
        try:
            ids = json.loads(request.body).get('ids', [])
        except:
            pass
    if ids:
        References.objects.filter(id__in=ids).update(deleted_at=timezone.now())
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': True, 'message': f'Successfully deleted {len(ids)} items'})
        messages.success(request, f'Successfully deleted {len(ids)} items!')
    else:
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': False, 'message': 'No items selected'}, status=400)
        messages.warning(request, 'No items selected for deletion.')
    return redirect('reference_list')

@login_required
@require_POST
def support_bulk_delete(request):
    ids = request.POST.getlist('ids')
    if not ids:
        import json
        try:
            ids = json.loads(request.body).get('ids', [])
        except:
            pass
    if ids:
        Support.objects.filter(id__in=ids).update(deleted_at=timezone.now())
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': True, 'message': f'Successfully deleted {len(ids)} items'})
        messages.success(request, f'Successfully deleted {len(ids)} items!')
    else:
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': False, 'message': 'No items selected'}, status=400)
        messages.warning(request, 'No items selected for deletion.')
    return redirect('support_list')

@login_required
@require_POST
def uploads_bulk_delete(request):
    ids = request.POST.getlist('ids')
    if not ids:
        import json
        try:
            ids = json.loads(request.body).get('ids', [])
        except:
            pass
    if ids:
        Uploads.objects.filter(id__in=ids).delete()
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': True, 'message': f'Successfully deleted {len(ids)} items'})
        messages.success(request, f'Successfully deleted {len(ids)} items!')
    else:
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': False, 'message': 'No items selected'}, status=400)
        messages.warning(request, 'No items selected for deletion.')
    return redirect('uploads_list')

@login_required
@require_POST
def payments_bulk_delete(request):
    ids = request.POST.getlist('ids')
    if not ids:
        import json
        try:
            ids = json.loads(request.body).get('ids', [])
        except:
            pass
    if ids:
        Payments.objects.filter(id__in=ids).update(deleted_at=timezone.now())
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': True, 'message': f'Successfully deleted {len(ids)} items'})
        messages.success(request, f'Successfully deleted {len(ids)} items!')
    else:
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': False, 'message': 'No items selected'}, status=400)
        messages.warning(request, 'No items selected for deletion.')
    return redirect('payments_list')

@login_required
@require_POST
def church_codes_usage_bulk_delete(request):
    ids = request.POST.getlist('ids')
    if not ids:
        import json
        try:
            ids = json.loads(request.body).get('ids', [])
        except:
            pass
    if ids:
        ChurchCodesUsage.objects.filter(id__in=ids).update(deleted_at=timezone.now())
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': True, 'message': f'Successfully deleted {len(ids)} items'})
        messages.success(request, f'Successfully deleted {len(ids)} items!')
    else:
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': False, 'message': 'No items selected'}, status=400)
        messages.warning(request, 'No items selected for deletion.')
    return redirect('church_codes_usage_list')

@login_required
@require_POST
def users_bulk_delete(request):
    ids = request.POST.getlist('ids')
    if not ids:
        import json
        try:
            ids = json.loads(request.body).get('ids', [])
        except:
            pass
    if ids:
        Users.objects.filter(id__in=ids).update(deleted_at=timezone.now())
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': True, 'message': f'Successfully deleted {len(ids)} items'})
        messages.success(request, f'Successfully deleted {len(ids)} items!')
    else:
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': False, 'message': 'No items selected'}, status=400)
        messages.warning(request, 'No items selected for deletion.')
    return redirect('users_list')

@login_required
@require_POST
def church_code_bulk_delete(request):
    ids = request.POST.getlist('ids')
    if not ids:
        import json
        try:
            ids = json.loads(request.body).get('ids', [])
        except:
            pass
    if ids:
        ChurchCodes.objects.filter(id__in=ids).update(deleted_at=timezone.now())
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': True, 'message': f'Successfully deleted {len(ids)} items'})
        messages.success(request, f'Successfully deleted {len(ids)} items!')
    else:
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': False, 'message': 'No items selected'}, status=400)
        messages.warning(request, 'No items selected for deletion.')
    return redirect('church_code_list')

@login_required
@require_POST
def church_admin_applications_bulk_delete(request):
    ids = request.POST.getlist('ids')
    if not ids:
        import json
        try:
            ids = json.loads(request.body).get('ids', [])
        except:
            pass
    if ids:
        ChurchAdminApplications.objects.filter(id__in=ids).update(deleted_at=timezone.now())
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': True, 'message': f'Successfully deleted {len(ids)} items'})
        messages.success(request, f'Successfully deleted {len(ids)} items!')
    else:
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': False, 'message': 'No items selected'}, status=400)
        messages.warning(request, 'No items selected for deletion.')
    return redirect('church_admin_applications_list')


@login_required
@require_POST
def course_bulk_delete(request):
    import json
    ids = request.POST.getlist('ids')
    if not ids:
        try:
            ids = json.loads(request.body).get('ids', [])
        except:
            pass
    if ids:
        Courses.objects.filter(id__in=ids).delete()
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': True, 'message': f'Successfully deleted {len(ids)} items'})
        messages.success(request, f'Successfully deleted {len(ids)} items!')
    else:
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': False, 'message': 'No items selected'}, status=400)
        messages.warning(request, 'No items selected for deletion.')
    
    # We must redirect to the correct list view, but if it's AJAX, we already returned JsonResponse.
    # We'll just redirect to HTTP_REFERER if available, else a safe default.
    return redirect(request.META.get('HTTP_REFERER', '/menu/admin/'))

@login_required
@require_POST
def student_books_bulk_delete(request):
    import json
    ids = request.POST.getlist('ids')
    if not ids:
        try:
            ids = json.loads(request.body).get('ids', [])
        except:
            pass
    if ids:
        StudentsBooks.objects.filter(id__in=ids).update(deleted_at=timezone.now())
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': True, 'message': f'Successfully deleted {len(ids)} items'})
        messages.success(request, f'Successfully deleted {len(ids)} items!')
    else:
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': False, 'message': 'No items selected'}, status=400)
        messages.warning(request, 'No items selected for deletion.')
    
    # We must redirect to the correct list view, but if it's AJAX, we already returned JsonResponse.
    # We'll just redirect to HTTP_REFERER if available, else a safe default.
    return redirect(request.META.get('HTTP_REFERER', '/menu/admin/'))

@login_required
@require_POST
def student_subjects_bulk_delete(request):
    import json
    ids = request.POST.getlist('ids')
    if not ids:
        try:
            ids = json.loads(request.body).get('ids', [])
        except:
            pass
    if ids:
        StudentsSubjects.objects.filter(id__in=ids).update(deleted_at=timezone.now())
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': True, 'message': f'Successfully deleted {len(ids)} items'})
        messages.success(request, f'Successfully deleted {len(ids)} items!')
    else:
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': False, 'message': 'No items selected'}, status=400)
        messages.warning(request, 'No items selected for deletion.')
    
    # We must redirect to the correct list view, but if it's AJAX, we already returned JsonResponse.
    # We'll just redirect to HTTP_REFERER if available, else a safe default.
    return redirect(request.META.get('HTTP_REFERER', '/menu/admin/'))

@login_required
@require_POST
def student_instructors_bulk_delete(request):
    import json
    ids = request.POST.getlist('ids')
    if not ids:
        try:
            ids = json.loads(request.body).get('ids', [])
        except:
            pass
    if ids:
        StudentsInstructor.objects.filter(id__in=ids).update(deleted_at=timezone.now())
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': True, 'message': f'Successfully deleted {len(ids)} items'})
        messages.success(request, f'Successfully deleted {len(ids)} items!')
    else:
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': False, 'message': 'No items selected'}, status=400)
        messages.warning(request, 'No items selected for deletion.')
    
    # We must redirect to the correct list view, but if it's AJAX, we already returned JsonResponse.
    # We'll just redirect to HTTP_REFERER if available, else a safe default.
    return redirect(request.META.get('HTTP_REFERER', '/menu/admin/'))

@login_required
@require_POST
def student_uploads_bulk_delete(request):
    import json
    ids = request.POST.getlist('ids')
    if not ids:
        try:
            ids = json.loads(request.body).get('ids', [])
        except:
            pass
    if ids:
        StudentsUploads.objects.filter(id__in=ids).update(deleted_at=timezone.now())
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': True, 'message': f'Successfully deleted {len(ids)} items'})
        messages.success(request, f'Successfully deleted {len(ids)} items!')
    else:
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': False, 'message': 'No items selected'}, status=400)
        messages.warning(request, 'No items selected for deletion.')
    
    # We must redirect to the correct list view, but if it's AJAX, we already returned JsonResponse.
    # We'll just redirect to HTTP_REFERER if available, else a safe default.
    return redirect(request.META.get('HTTP_REFERER', '/menu/admin/'))

@login_required
@require_POST
def student_exams_bulk_delete(request):
    import json
    ids = request.POST.getlist('ids')
    if not ids:
        try:
            ids = json.loads(request.body).get('ids', [])
        except:
            pass
    if ids:
        StudentsExams.objects.filter(id__in=ids).update(deleted_at=timezone.now())
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': True, 'message': f'Successfully deleted {len(ids)} items'})
        messages.success(request, f'Successfully deleted {len(ids)} items!')
    else:
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': False, 'message': 'No items selected'}, status=400)
        messages.warning(request, 'No items selected for deletion.')
    
    # We must redirect to the correct list view, but if it's AJAX, we already returned JsonResponse.
    # We'll just redirect to HTTP_REFERER if available, else a safe default.
    return redirect(request.META.get('HTTP_REFERER', '/menu/admin/'))

@login_required
@require_POST
def student_assignment_bulk_delete(request):
    import json
    ids = request.POST.getlist('ids')
    if not ids:
        try:
            ids = json.loads(request.body).get('ids', [])
        except:
            pass
    if ids:
        StudentsAssignment.objects.filter(id__in=ids).update(deleted_at=timezone.now())
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': True, 'message': f'Successfully deleted {len(ids)} items'})
        messages.success(request, f'Successfully deleted {len(ids)} items!')
    else:
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': False, 'message': 'No items selected'}, status=400)
        messages.warning(request, 'No items selected for deletion.')
    
    # We must redirect to the correct list view, but if it's AJAX, we already returned JsonResponse.
    # We'll just redirect to HTTP_REFERER if available, else a safe default.
    return redirect(request.META.get('HTTP_REFERER', '/menu/admin/'))

@login_required
@require_POST
def student_bulk_delete(request):
    import json
    ids = request.POST.getlist('ids')
    if not ids:
        try:
            ids = json.loads(request.body).get('ids', [])
        except:
            pass
    if ids:
        Students.objects.filter(id__in=ids).delete()
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': True, 'message': f'Successfully deleted {len(ids)} items'})
        messages.success(request, f'Successfully deleted {len(ids)} items!')
    else:
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': False, 'message': 'No items selected'}, status=400)
        messages.warning(request, 'No items selected for deletion.')
    
    # We must redirect to the correct list view, but if it's AJAX, we already returned JsonResponse.
    # We'll just redirect to HTTP_REFERER if available, else a safe default.
    return redirect(request.META.get('HTTP_REFERER', '/menu/admin/'))

@login_required
@require_POST
def staff_bulk_delete(request):
    import json
    ids = request.POST.getlist('ids')
    if not ids:
        try:
            ids = json.loads(request.body).get('ids', [])
        except:
            pass
    if ids:
        Staffs.objects.filter(id__in=ids).update(deleted_at=timezone.now())
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': True, 'message': f'Successfully deleted {len(ids)} items'})
        messages.success(request, f'Successfully deleted {len(ids)} items!')
    else:
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': False, 'message': 'No items selected'}, status=400)
        messages.warning(request, 'No items selected for deletion.')
    
    # We must redirect to the correct list view, but if it's AJAX, we already returned JsonResponse.
    # We'll just redirect to HTTP_REFERER if available, else a safe default.
    return redirect(request.META.get('HTTP_REFERER', '/menu/admin/'))

@login_required
@require_POST
def assignment_bulk_delete(request):
    import json
    ids = request.POST.getlist('ids')
    if not ids:
        try:
            ids = json.loads(request.body).get('ids', [])
        except:
            pass
    if ids:
        Assignments.objects.filter(id__in=ids).update(deleted_at=timezone.now())
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': True, 'message': f'Successfully deleted {len(ids)} items'})
        messages.success(request, f'Successfully deleted {len(ids)} items!')
    else:
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': False, 'message': 'No items selected'}, status=400)
        messages.warning(request, 'No items selected for deletion.')
    
    # We must redirect to the correct list view, but if it's AJAX, we already returned JsonResponse.
    # We'll just redirect to HTTP_REFERER if available, else a safe default.
    return redirect(request.META.get('HTTP_REFERER', '/menu/admin/'))

@login_required
@require_POST
def reference_bulk_delete(request):
    import json
    ids = request.POST.getlist('ids')
    if not ids:
        try:
            ids = json.loads(request.body).get('ids', [])
        except:
            pass
    if ids:
        BookReferences.objects.filter(id__in=ids).update(deleted_at=timezone.now())
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': True, 'message': f'Successfully deleted {len(ids)} items'})
        messages.success(request, f'Successfully deleted {len(ids)} items!')
    else:
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': False, 'message': 'No items selected'}, status=400)
        messages.warning(request, 'No items selected for deletion.')
    
    # We must redirect to the correct list view, but if it's AJAX, we already returned JsonResponse.
    # We'll just redirect to HTTP_REFERER if available, else a safe default.
    return redirect(request.META.get('HTTP_REFERER', '/menu/admin/'))

@login_required
@require_POST
def payments_bulk_delete(request):
    import json
    ids = request.POST.getlist('ids')
    if not ids:
        try:
            ids = json.loads(request.body).get('ids', [])
        except:
            pass
    if ids:
        Payments.objects.filter(id__in=ids).update(deleted_at=timezone.now())
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': True, 'message': f'Successfully deleted {len(ids)} items'})
        messages.success(request, f'Successfully deleted {len(ids)} items!')
    else:
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': False, 'message': 'No items selected'}, status=400)
        messages.warning(request, 'No items selected for deletion.')
    
    # We must redirect to the correct list view, but if it's AJAX, we already returned JsonResponse.
    # We'll just redirect to HTTP_REFERER if available, else a safe default.
    return redirect(request.META.get('HTTP_REFERER', '/menu/admin/'))

@login_required
@require_POST
def church_codes_usage_bulk_delete(request):
    import json
    ids = request.POST.getlist('ids')
    if not ids:
        try:
            ids = json.loads(request.body).get('ids', [])
        except:
            pass
    if ids:
        ChurchAdmins.objects.filter(id__in=ids).update(deleted_at=timezone.now())
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': True, 'message': f'Successfully deleted {len(ids)} items'})
        messages.success(request, f'Successfully deleted {len(ids)} items!')
    else:
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': False, 'message': 'No items selected'}, status=400)
        messages.warning(request, 'No items selected for deletion.')
    
    # We must redirect to the correct list view, but if it's AJAX, we already returned JsonResponse.
    # We'll just redirect to HTTP_REFERER if available, else a safe default.
    return redirect(request.META.get('HTTP_REFERER', '/menu/admin/'))

@login_required
@require_POST
def users_bulk_delete(request):
    import json
    ids = request.POST.getlist('ids')
    if not ids:
        try:
            ids = json.loads(request.body).get('ids', [])
        except:
            pass
    if ids:
        Users.objects.filter(id__in=ids).update(deleted_at=timezone.now(), is_active=False)
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': True, 'message': f'Successfully deleted {len(ids)} items'})
        messages.success(request, f'Successfully deleted {len(ids)} items!')
    else:
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': False, 'message': 'No items selected'}, status=400)
        messages.warning(request, 'No items selected for deletion.')
    
    # We must redirect to the correct list view, but if it's AJAX, we already returned JsonResponse.
    # We'll just redirect to HTTP_REFERER if available, else a safe default.
    return redirect(request.META.get('HTTP_REFERER', '/menu/admin/'))

@login_required
@require_POST
def church_code_bulk_delete(request):
    import json
    ids = request.POST.getlist('ids')
    if not ids:
        try:
            ids = json.loads(request.body).get('ids', [])
        except:
            pass
    if ids:
        ChurchLoginCodeSettings.objects.filter(id__in=ids).update(deleted_at=timezone.now())
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': True, 'message': f'Successfully deleted {len(ids)} items'})
        messages.success(request, f'Successfully deleted {len(ids)} items!')
    else:
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': False, 'message': 'No items selected'}, status=400)
        messages.warning(request, 'No items selected for deletion.')
    
    # We must redirect to the correct list view, but if it's AJAX, we already returned JsonResponse.
    # We'll just redirect to HTTP_REFERER if available, else a safe default.
    return redirect(request.META.get('HTTP_REFERER', '/menu/admin/'))


@login_required
@require_POST
def support_bulk_delete(request):
    import json
    ids = request.POST.getlist('ids')
    if not ids:
        try:
            ids = json.loads(request.body).get('ids', [])
        except:
            pass
    if ids:
        Support.objects.filter(id__in=ids).update(deleted_at=timezone.now())
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': True, 'message': f'Successfully deleted {len(ids)} items'})
        messages.success(request, f'Successfully deleted {len(ids)} items!')
    else:
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': False, 'message': 'No items selected'}, status=400)
        messages.warning(request, 'No items selected for deletion.')
    
    return redirect('support_list')

@login_required
@require_POST
def uploads_bulk_delete(request):
    import json
    ids = request.POST.getlist('ids')
    if not ids:
        try:
            ids = json.loads(request.body).get('ids', [])
        except:
            pass
    if ids:
        Uploads.objects.filter(id__in=ids).delete()
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': True, 'message': f'Successfully deleted {len(ids)} items'})
        messages.success(request, f'Successfully deleted {len(ids)} items!')
    else:
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': False, 'message': 'No items selected'}, status=400)
        messages.warning(request, 'No items selected for deletion.')
    
    return redirect('uploads_list')

@login_required
def admin_add_student_fee(request, student_id):
    from decimal import Decimal, InvalidOperation
    import re
    from home.models import Students, Payments, Notifications
    from django.core.mail import send_mail
    from django.conf import settings
    import logging
    logger = logging.getLogger(__name__)

    if request.method == 'POST':
        student = get_object_or_404(Students, id=student_id)
        amount_raw = (request.POST.get('amount') or '').strip()
        reason = (request.POST.get('reason') or '').strip()
        add_mode = (request.POST.get('add_mode') or 'new').strip()
        target_payment_key = (request.POST.get('target_payment_id') or '').strip()

        if not amount_raw or not reason:
            messages.error(request, "Amount and reason are required.")
            return redirect('student_ledger', student_id=student_id)

        try:
            added_amount = Decimal(amount_raw).quantize(Decimal('0.01'))
            if added_amount <= 0:
                messages.error(request, "Amount must be greater than zero.")
                return redirect('student_ledger', student_id=student_id)
        except (InvalidOperation, ValueError):
            messages.error(request, "Please enter a valid numeric amount.")
            return redirect('student_ledger', student_id=student_id)

        if add_mode == 'existing':
            payment = _resolve_or_create_outstanding_payment(student, target_payment_key)
            if not payment:
                messages.error(request, "Please select a valid unpaid payment to add this amount to.")
                return redirect('student_ledger', student_id=student_id)

            current_amount = Decimal(str(round(float(payment.amount or 0), 2)))
            payment.amount = current_amount + added_amount

            msg = (payment.message or '').strip()
            if "Discount applied:" in msg and "Original:" in msg:
                orig_match = re.search(r'Original:\s*\$?([0-9]+(?:\.[0-9]+)?)', msg)
                if orig_match:
                    new_orig = Decimal(orig_match.group(1)) + added_amount
                    msg = re.sub(
                        r'Original:\s*\$?[0-9]+(?:\.[0-9]+)?',
                        f'Original: ${new_orig:.2f}',
                        msg,
                        count=1,
                    )
            payment.message = f"{msg} | Added ${added_amount:.2f}: {reason}".strip(' | ')
            payment.save()
            from home.logging_utils import log_payment_event
            log_payment_event(
                "ADMIN_FEE_ADDED_EXISTING",
                admin_user=getattr(request.user, "email", request.user.id),
                student_id=student.id,
                payment_id=payment.id,
                added_amount=f"{added_amount:.2f}",
                new_amount=f"{payment.amount:.2f}",
                reason=reason,
            )

            email_body = (
                f"Dear {student.first_name},\n\n"
                f"An additional amount of ${added_amount:.2f} has been added to your existing payable item "
                f"({payment.code or f'Payment #{payment.id}'}) for the following reason:\n{reason}\n\n"
                f"Updated payable amount for this item: ${payment.amount:.2f}\n\n"
                f"Please log in to your account to view and pay this amount.\n\nThank you."
            )
            notif_msg = f"An amount of ${added_amount:.2f} was added to your existing payment for: {reason}"
            success_msg = f"Successfully added ${added_amount:.2f} to existing payment (#{payment.id}) for {student.first_name}."
        else:
            new_fee = Payments.objects.create(
                student=student,
                code="ADMIN_FEE",
                name=f"{student.first_name} {student.last_name or ''}".strip(),
                email=student.email or '',
                phone=student.phone_number or '',
                person_group="student",
                amount=added_amount,
                message=reason,
                is_paid=False,
            )
            from home.logging_utils import log_payment_event
            log_payment_event(
                "ADMIN_FEE_ADDED_NEW",
                admin_user=getattr(request.user, "email", request.user.id),
                student_id=student.id,
                payment_id=new_fee.id,
                amount=f"{added_amount:.2f}",
                reason=reason,
            )
            email_body = (
                f"Dear {student.first_name},\n\n"
                f"An amount of ${added_amount:.2f} has been added to your payable balance for the following reason:\n{reason}\n\n"
                f"Please log in to your account to pay this amount.\n\nThank you."
            )
            notif_msg = f"An amount of ${added_amount:.2f} has been added for: {reason}"
            success_msg = f"Successfully added new payable fee of ${added_amount:.2f} to {student.first_name}'s account and notified them."

        # Send Email
        subject = "New Fee Added to Your Account"
        try:
            if student.email:
                send_mail(subject, email_body, settings.DEFAULT_FROM_EMAIL, [student.email], fail_silently=True)
        except Exception as e:
            logger.error(f"Failed to send fee addition email: {e}")

        # Send notification
        try:
            Notifications.objects.create(
                student=student,
                notification_type="Fee Addition",
                message=notif_msg,
            )
        except Exception as e:
            logger.error(f"Failed to create notification: {e}")

        messages.success(request, success_msg)

    return redirect('student_ledger', student_id=student_id)
