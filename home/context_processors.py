
from django.conf import settings

def settings_context(request):
    """
    Context processor to make Django settings available in templates
    """
    return {
        'settings': settings
    }

from .models import Students

def student_processor(request):
    # if not request.user.is_authenticated:
    #     return {}

    try:
        # student = Students.objects.get(user_id=request.user.id)
        student = Students.objects.filter(user_id=request.user.id).first()

        # student = Students.objects.get(id=166)
    except Students.DoesNotExist:
        student = None

    marquee_exam = None
    if request.user.is_authenticated and student:
        from datetime import timedelta
        from django.utils import timezone
        import pytz
        from .models import StudentsExams

        now = timezone.now()
        student_exams = StudentsExams.objects.filter(
            student=student,
            is_exam_ended=False,
            is_exam_started=False,
            deleted_at__isnull=True
        ).select_related('exam')
        
        for se in student_exams:
            if se.start_time:
                duration = se.exam_duration or 120
                start_window = se.start_time - timedelta(minutes=30)
                end_window = se.start_time + timedelta(minutes=duration)
                
                if start_window <= now <= end_window:
                    is_ongoing = now >= se.start_time
                    
                    local_time_str = ""
                    try:
                        tz_str = se.timezone or 'UTC'
                        if tz_str.startswith("UTC"):
                            offset_str = tz_str[3:]
                            if offset_str:
                                sign = 1 if offset_str[0] == '+' else -1
                                parts = offset_str[1:].split(':')
                                hours = int(parts[0])
                                minutes = int(parts[1]) if len(parts) > 1 else 0
                                td = timedelta(hours=hours, minutes=minutes)
                                tz = pytz.FixedOffset(sign * int(td.total_seconds() / 60))
                            else:
                                tz = pytz.UTC
                        else:
                            tz = pytz.timezone(tz_str)
                        local_dt = se.start_time.astimezone(tz)
                        local_time_str = local_dt.strftime("%I:%M %p") + " (" + tz_str + ")"
                    except Exception:
                        local_time_str = se.start_time.strftime("%I:%M %p") + " (UTC)"

                    marquee_exam = {
                        "id": se.id,
                        "exam_name": se.exam.exam_name if se.exam else "Exam",
                        "start_time_str": local_time_str,
                        "is_ongoing": is_ongoing,
                        "is_approved": se.is_approved
                    }
                    break

    return {
        "student": student,
        "marquee_exam": marquee_exam
    }


def role_context(request):
    role = ""
    if request.user.is_authenticated:
        user_role = request.user.user_roles.first()
        if user_role and user_role.role and user_role.role.name:
            role = user_role.role.name.lower().replace(" ", "_")  

    return {
        "role": role   
    }



# context_processors.py
from django.urls import reverse
from .models import Menus, MenuItems, Pages  

def get_menu_item_url(menu_item):
    """
    Get the URL for a menu item with proper priority logic
    Priority: pages (if exists) > url > #
    """
    # First check if pages foreign key exists
    if menu_item.pages:
        try:
            # Use page id for the URL (or use code if that's your URL pattern)
            return reverse('page_detail', kwargs={'slug': menu_item.pages.code})
            # If your URL pattern uses 'code' instead, use:
            # return reverse('page_detail', kwargs={'code': menu_item.pages.code})
        except Exception as e:
            print(f"Error generating page URL: {e}")
    
    # Second, check if url field has a value
    elif menu_item.url:
        url_str = str(menu_item.url).strip()
        if url_str.startswith(('http://', 'https://', '#', 'tel:', 'mailto:')):
            return url_str
        if not url_str.startswith('/'):
            return f"/{url_str}"
        return url_str
    
    # Third, check if url field has a '' it will redirect to Home
    elif menu_item.url == '':
        return reverse('index')
    
    # Last resort - return placeholder
    return '#'

def process_menu_items(items):
    """
    Process menu items recursively and add computed URL to each item
    """
    processed_items = []
    
    for item in items:
        # Create a dictionary with item data
        item_data = {
            'id': item.id,
            'title': item.title,
            'computed_url': get_menu_item_url(item),  # Computed in backend
            'target_blank': item.target_blank,
            'menu_order': item.menu_order,
            'has_children': False,
            'children': []
        }
        
        # Get children if they exist
        children = item.sub_menu.filter(deleted_at__isnull=True).order_by('menu_order')
        
        if children.exists():
            item_data['has_children'] = True
            item_data['children'] = process_menu_items(children)  # Recursive call
        
        processed_items.append(item_data)
    
    return processed_items

def menu_context(request):
    """
    Context processor to make header and footer menus available in all templates
    """
    try:
        # Get header menu with all related items
        header_menu = Menus.objects.prefetch_related('items').filter(
            menu_position='header',
            status=True,
            deleted_at__isnull=True
        ).first()
        
        # Get footer menu with all related items
        footer_menu = Menus.objects.prefetch_related('items').filter(
            menu_position='footer',
            status=True,
            deleted_at__isnull=True
        ).first()
        
        # Get header menu items (only parent items, ordered)
        header_items = []
        if header_menu:
            parent_items = MenuItems.objects.filter(
                menus=header_menu,
                parent_id__isnull=True,
                deleted_at__isnull=True
            ).select_related('pages').prefetch_related('sub_menu').order_by('menu_order')
            
            # Process items and compute URLs in backend
            header_items = process_menu_items(parent_items)
        
        # Get footer menu items
        footer_items = []
        if footer_menu:
            parent_items = MenuItems.objects.filter(
                menus=footer_menu,
                parent_id__isnull=True,
                deleted_at__isnull=True
            ).select_related('pages').prefetch_related('sub_menu').order_by('menu_order')
            
            footer_items = process_menu_items(parent_items)
        # Add pages_data for footer
        pages_data = Pages.objects.filter(
            status=1,  # Assuming 1 means active
            deleted_at__isnull=True
        ).order_by('id')
        
        return {
            'header_menu': header_menu,
            'header_menu_items': header_items,
            'footer_menu': footer_menu,
            'footer_menu_items': footer_items,
            'pages_data': pages_data,
        }
    except Exception as e:
        print(f"Error loading menus: {e}")
        import traceback
        traceback.print_exc()
        return {
            'header_menu': None,
            'header_menu_items': [],
            'footer_menu': None,
            'footer_menu_items': [],
            'pages_data': [],
        }


from datetime import timedelta
from django.utils import timezone
from .models import Students, StudentsSubjects, StudentsBooks, StudentsExams, Payments

def notifications_context(request):
    """
    Context processor to make notification data available in all templates
    """
    if not request.user.is_authenticated:
         return {}

    user = request.user
    role = None
    role_name = None
    try:
        role_user = user.user_roles.first()
        if role_user:
            role = role_user.role
            role_name = role.name if role else None
    except Exception:
        pass

    def check_permission(perm_name):
        if role_name == "Admin":
            return True
        if role:
            from home.models import RoleHasPermissions
            return RoleHasPermissions.objects.filter(role=role, permission__name=perm_name).exists()
        return False

    has_students = check_permission('list-students')
    has_subjects = check_permission('manage-subject-assignments')
    has_books = check_permission('manage-book-assignments')
    has_exams = check_permission('manage-exam-assignment')
    has_payments = check_permission('manage-payments')

    # notifications_context logic
    new_students_count = Students.objects.filter(status=False).count() if has_students else 0
    pending_subjects_count = StudentsSubjects.objects.filter(is_approved=False).count() if has_subjects else 0
    pending_books_count = StudentsBooks.objects.filter(is_approved=False).count() if has_books else 0
    pending_exams_count = StudentsExams.objects.filter(is_approved=False).count() if has_exams else 0

    if has_payments:
        pending_zelle_qs = (
            Payments.objects.filter(
                deleted_at__isnull=True,
                is_paid=False,
                payment_method__in=[k for k, _ in Payments.MANUAL_PROOF_METHOD_CHOICES],
            )
            .exclude(zelle_screenshot='')
            .exclude(zelle_screenshot__isnull=True)
        )
        pending_zelle_count = pending_zelle_qs.count()
        pending_zelle_payments_notif = list(
            pending_zelle_qs.select_related('student').order_by('-zelle_submitted_at', '-id')[:5]
        )

        recent_paid_qs = Payments.objects.filter(
            deleted_at__isnull=True,
            is_paid=True,
            updated_at__gte=timezone.now() - timedelta(days=7),
        )
        recent_paid_payments_count = recent_paid_qs.count()
        recent_paid_payments_notif = list(
            recent_paid_qs.select_related('student').order_by('-updated_at', '-id')[:5]
        )
    else:
        pending_zelle_count = 0
        pending_zelle_payments_notif = []
        recent_paid_payments_count = 0
        recent_paid_payments_notif = []

    from home.installments import with_registration_paid
    new_students_list = with_registration_paid(Students.objects.filter(status=False)).order_by('-created_at')[:5] if has_students else []
    pending_subjects = StudentsSubjects.objects.filter(is_approved=False).select_related('student', 'subject').order_by('-created_at')[:5] if has_subjects else []
    pending_books = StudentsBooks.objects.filter(is_approved=False).select_related('student', 'book').order_by('-created_at')[:5] if has_books else []
    pending_exams = StudentsExams.objects.filter(is_approved=False).select_related('student', 'exam').order_by('-created_at')[:5] if has_exams else []

    context = {
        'new_students_count': new_students_count,
        'pending_subjects_count': pending_subjects_count,
        'pending_books_count': pending_books_count,
        'pending_exams_count': pending_exams_count,
        'pending_zelle_count': pending_zelle_count,
        'recent_paid_payments_count': recent_paid_payments_count,
        # Notifications Data lists
        'new_students_list': new_students_list,
        'pending_subjects': pending_subjects,
        'pending_books': pending_books,
        'pending_exams': pending_exams,
        'pending_zelle_payments_notif': pending_zelle_payments_notif,
        'recent_paid_payments_notif': recent_paid_payments_notif,
    }

    # Bell in the admin top bar: unread count + newest few (read state per admin)
    if (getattr(request, "path", "") or "").startswith("/menu/"):
        try:
            from home.admin_notifications import bell_context
            context.update(bell_context(user))
        except Exception:
            import logging
            logging.getLogger(__name__).exception("Admin notifications failed")

    return context



def installment_context(request):
    """'Payment Pending' banner data for student portal pages."""
    path = getattr(request, "path", "") or ""
    if not path.startswith(("/student/", "/church/user-dashboard/")):
        return {}
    user = getattr(request, "user", None)
    if not user or not user.is_authenticated:
        return {}
    try:
        from home.installments import billable_account, student_billing_status
        student = Students.objects.filter(user=user).first()
        if not student:
            return {}
        return {
            "installment_status": student_billing_status(student),
            "fee_plan_account": billable_account(student),
        }
    except Exception:
        return {}
