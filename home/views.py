# -------------------------------
# Python Standard Library Imports
# -------------------------------
import os
import uuid
from datetime import datetime, timedelta
import logging
import requests
import random
import string

# -------------------------------
# Django Core Imports
# -------------------------------
from django.shortcuts import render, redirect, get_object_or_404
from django.contrib import messages
from django.contrib.auth import login, logout, authenticate
from django.contrib.auth.decorators import login_required
from django.utils.crypto import get_random_string
from django.db.models import Q, Count
from django.core.files.storage import default_storage
from django.utils import timezone
from django.db import transaction
from django.conf import settings
from django.db import IntegrityError
from django.core.exceptions import ValidationError
from django.views.decorators.http import require_POST
from django.core.paginator import Paginator

from django.core.mail import send_mail
from django.contrib.auth.hashers import make_password
from django.utils.crypto import get_random_string
from django.core.mail import send_mail

from home.emails import (
    build_site_url,
    notify_admin_chat_or_support,
    notify_admin_payment,
    notify_admin_request,
    notify_admin_student_registration,
    send_student_registration_email,
    send_payment_receipt_email,
    send_church_user_welcome_email,
    send_church_admin_welcome_email,
    send_church_admin_approval_request_email,
    send_guest_welcome_email,
)

# -------------------------------
# Local App Imports
# -------------------------------
from .models import (
    Students,
    Courses,
    Countries,
    StudentsExams,
    ReferenceForm,
    StudentsSubjects,
    ChurchAdmins,
    StudentsAssignment,
    Pages,
    Languages,
    Users,
    AdminPages,
    Support,Notifications,
    Subjects,StudentsInstructor,
    Exams,
    Payments,
    Contacts,
    Sliders,
    SliderPhotos,
    Branches,
    ChurchLoginCodeSettings
)

# Set up logger
logger = logging.getLogger(__name__)
from django.db import DatabaseError







from django.http import JsonResponse
import json



# @login_required(login_url='signin')


# @login_required(login_url='signin')



# @login_required(login_url='signin')
# def index(request): 
#     pages = Pages.objects.all()
#     # student=Students.objects.get(id=10600)
#     student=Students.objects.get(user=request.user)
#     context = {"pages":pages,"student":student}
#     return render(request,"site_pages/index.html",context)

##################only test###################
from django.shortcuts import render
from django.http import JsonResponse
from .context_processors import menu_context


def test_menu_debug(request):
    """
    Debug view to see the processed menu structure
    Access this at /test-menu-debug/
    """
    context_data = menu_context(request)
    
    # Pretty print the menu structure
    import json
    
    result = {
        'header_menu_items': context_data['header_menu_items'],
        'footer_menu_items': context_data['footer_menu_items'],
    }
    
    return JsonResponse(result, safe=False, json_dumps_params={'indent': 2})

############################only test#######################################
def index(request):
    """
    Home page view - menu context is automatically available
    via context processor
    """
    codes_needed = ["about-us","Admission-Process"]
    pages_data = Pages.objects.filter(
        code__in=codes_needed,
        status=True,
        deleted_at__isnull=True
    ).exclude(
        Q(code__isnull=True) |
        Q(code__exact="") |
        Q(code__regex=r'^\s*$')
    )  
    logger.info(f"Page data count: {pages_data.count()}")

    founder_page = Pages.objects.filter(
        code='message-from-the-founder',
        status=True,
        deleted_at__isnull=True
    ).select_related('media').first()

    slider_photos = []
    try:
        # Fetch the slider with code 'home' or 'home-slider'
        slider = Sliders.objects.filter(code='home').first()
        if not slider:
            slider = Sliders.objects.filter(code='home-slider').first()
            
        if slider:
            slider_photos = slider.photos.all().select_related('media').order_by('id') # Or order by another field if available
    except Exception as e:
        logger.error(f"Error fetching slider: {e}")

    context = {
        "pages_data": pages_data,
        "slider_photos": slider_photos,
        "founder_page": founder_page,
    }
    return render(request, "site_pages/index.html", context)


def page_detail(request, slug):
    """
    Dynamic page view for handling page URLs
    """
    page = get_object_or_404(Pages, code=slug, deleted_at__isnull=True, status=True)
    context = {
        "page": page
    }
    return render(request, "site_pages/page_detail.html", context)

def course_detail(request, slug):
    """
    Display individual course details
    slug parameter uses course_code field
    """
    # Get course by course_code (used as slug)
    course = get_object_or_404(
        Courses,
        course_code=slug,
        status=1  # Only show active courses
    )
    
    # You can add related courses or other data here
    related_courses = Courses.objects.filter(
        highest_qualification=course.highest_qualification,
        status=1
    ).exclude(id=course.id)[:3]
    
    context = {
        'course': course,
        'related_courses': related_courses,
    }
    
    return render(request, 'site_pages/course_detail.html', context)





def reference_form(request):
    # -------------------------------
    # Reference Details of the student
    # -------------------------------
    try: 
        countries = Countries.objects.all()       
        logger.info("Countries fetched successfully for dropdown")
    except Exception as e:
        logger.error(f"Error fetching countries: {e}", exc_info=True)
        messages.error(request, "Could not load country list. Please try again later.")
        countries = []

    # -------------------------------
    # Handle POST request
    # -------------------------------
    if request.method == "POST":
        try:
            # -------------------------------
            # Get form data
            # -------------------------------
            first_name = request.POST.get("first_name")
            middle_name = request.POST.get("middle_name")
            last_name = request.POST.get("last_name")
            email = request.POST.get("email")
            contact = request.POST.get("contact")
            nationality = request.POST.get("nationality")

            applicant_name = request.POST.get("applicant_name")
            relationship = request.POST.get("relationship")
            known_since = request.POST.get("known_since")

            spiritual_commitment = request.POST.get("spiritual_commitment")
            learning_capacity = request.POST.get("learning_capacity")
            dedication = request.POST.get("dedication")
            leadership = request.POST.get("leadership")
            church_involvement = request.POST.get("church_involvement")
            biblical_knowledge = request.POST.get("biblical_knowledge")
            moral_standard = request.POST.get("moral_standard")
            recommendation = request.POST.get("recommendation")
            financial_condition = request.POST.get("financial_condition")

            comments = request.POST.get("comments")
            # Get reCAPTCHA response           
            recaptcha_response = request.POST.get('g-recaptcha-response')

            try:
                data = {
                    'secret': settings.RECAPTCHA_SECRET_KEY,
                    'response': recaptcha_response
                }

                r = requests.post('https://www.google.com/recaptcha/api/siteverify', data=data, timeout=5)
                result = r.json()
                
                print("--- reCAPTCHA reference_form DEBUG ---")
                print("Secret Key:", settings.RECAPTCHA_SECRET_KEY)
                print("Response token in POST:", recaptcha_response)
                print("Google API verification result:", result)
                print("---------------------------------------")

                # If Google says "failed"
                if not result.get('success'):
                    error_msgs = result.get('error-codes', [])
                    err_str = f" ({', '.join(error_msgs)})" if error_msgs else ""
                    messages.error(request, f"Invalid reCAPTCHA{err_str}. Please try again.")
                    return render(request, 'site_pages/reference_form.html')
            except requests.exceptions.RequestException as e:
                print("--- reCAPTCHA reference_form EXCEPTION ---")
                print("Request exception:", e)
                print("-------------------------------------------")
                messages.error(request, f"reCAPTCHA verification failed due to a network issue: {str(e)}. Please try again.")
                return render(request, 'site_pages/reference_form.html')

            except ValueError as e:
                print("--- reCAPTCHA reference_form EXCEPTION ---")
                print("Value/JSON exception:", e)
                print("-------------------------------------------")
                messages.error(request, "Unexpected reCAPTCHA response. Please try again.")
                return render(request, 'site_pages/reference_form.html')

            logger.info(f"Received Reference Form submission from {first_name} {last_name}")

            # -------------------------------
            # Save to database
            # -------------------------------
            try:
                ref_obj = ReferenceForm.objects.create(
                    first_name=first_name,
                    middle_name=middle_name,
                    last_name=last_name,
                    email=email,
                    contact_number=contact,
                    nationality=nationality,

                    applicant_name=applicant_name,
                    relation_with_applicant=relationship,
                    since_know_applicant=known_since,

                    spiritual_commitment=spiritual_commitment,
                    learning_capacity=learning_capacity,
                    dedication_for_loard=dedication,
                    leadership_skills=leadership,
                    church_involvement=church_involvement,
                    biblical_knowledge=biblical_knowledge,
                    moral_standard=moral_standard,
                    how_do_you_recommend=recommendation,
                    financial_condition=financial_condition,

                    personal_comment=comments
                )
                logger.info(f"Reference Form saved successfully for {first_name} {last_name}")
                notify_admin_request(
                    "Reference Form Submission",
                    details=[
                        ("Applicant Name", applicant_name),
                        ("Referee Name", f"{first_name or ''} {middle_name or ''} {last_name or ''}".replace("  ", " ").strip()),
                        ("Referee Email", email),
                        ("Contact Number", contact),
                        ("Relationship", relationship),
                        ("Recommendation", recommendation),
                        ("Comments", comments),
                    ],
                    action_path="/menu/admin/dashboard",
                )
                messages.success(request, "Reference Form submitted successfully!")
                return redirect("reference_form")
            except Exception as e:
                logger.error(f"Error saving Reference Form: {e}", exc_info=True)
                messages.error(request, f"Could not save form: {e}")
        
        except Exception as e:
            logger.error(f"Error processing Reference Form submission: {e}", exc_info=True)
            messages.error(request, f"Error processing form: {e}")

    # -------------------------------
    # Default GET request
    # -------------------------------
    try:
       
        context = {               
            'countries': countries,           
            "RECAPTCHA_SITE_KEY": settings.RECAPTCHA_SITE_KEY
        }   

        return render(request, "site_pages/reference_form.html", context)
    except Exception as e:
        logger.error(f"Error rendering reference form page: {e}", exc_info=True)
        messages.error(request, "Could not load the reference form page.")
        return render(request, "site_pages/reference_form.html")

def payment_options(request):
    from decimal import Decimal, InvalidOperation
    from home.logging_utils import log_payment_event

    try:
        countries = Countries.objects.all()
        logger.info("Countries fetched successfully for dropdown")
    except Exception as e:
        logger.error(f"Error fetching countries: {e}", exc_info=True)
        messages.error(request, "Could not load country list. Please try again later.")
        countries = []

    def render_payment_form():
        return render(
            request,
            "site_pages/payment_options.html",
            {
                "countries": countries,
                "RECAPTCHA_SITE_KEY": settings.RECAPTCHA_SITE_KEY,
            },
        )

    if request.method == "POST":
        try:
            name = (request.POST.get("full_name") or "").strip()
            email = (request.POST.get("email") or "").strip()
            phone_code = (request.POST.get("phone_code") or "").strip()
            phone_number = (request.POST.get("phone_number") or request.POST.get("phone") or "").strip()
            person_group = (request.POST.get("person_group") or "guest").strip() or "guest"
            amount_raw = (request.POST.get("amount") or "").strip()
            message_text = (request.POST.get("message") or "").strip()

            if not name or not email or not amount_raw:
                messages.error(request, "Please provide your full name, email address, and payment amount.")
                return render_payment_form()

            try:
                amount_decimal = Decimal(amount_raw).quantize(Decimal("0.01"))
                if amount_decimal < Decimal("1.00"):
                    messages.error(request, "Payment amount must be at least $1.00 USD.")
                    return render_payment_form()
            except (InvalidOperation, ValueError):
                messages.error(request, "Please enter a valid numeric payment amount.")
                return render_payment_form()

            phone = f"{phone_code}{phone_number}" if phone_code and phone_number else (phone_number or None)

            recaptcha_response = request.POST.get("g-recaptcha-response")
            try:
                r = requests.post(
                    "https://www.google.com/recaptcha/api/siteverify",
                    data={
                        "secret": settings.RECAPTCHA_SECRET_KEY,
                        "response": recaptcha_response,
                    },
                    timeout=5,
                )
                result = r.json()
                if not result.get("success"):
                    error_msgs = result.get("error-codes", [])
                    err_str = f" ({', '.join(error_msgs)})" if error_msgs else ""
                    messages.error(request, f"Invalid reCAPTCHA{err_str}. Please try again.")
                    return render_payment_form()
            except requests.exceptions.RequestException as e:
                messages.error(request, f"reCAPTCHA verification failed due to a network issue: {str(e)}. Please try again.")
                return render_payment_form()
            except ValueError:
                messages.error(request, "Unexpected reCAPTCHA response. Please try again.")
                return render_payment_form()

            logger.info(f"Received payment Form submission from {name} ({person_group})")

            student = Students.objects.select_related("course_applied").filter(email=email).first()
            church_admin = None
            if student:
                try:
                    church_admin = student.church_admins.first()
                except Exception:
                    church_admin = None

            subject_obj = None
            if student:
                ss_record = StudentsSubjects.objects.select_related("subject").filter(
                    student=student,
                    is_approved=True,
                    deleted_at__isnull=True,
                ).first()
                if ss_record and ss_record.subject:
                    subject_obj = ss_record.subject

            payment_code = "STUDENT_PAY" if student else "GUEST_PAY"
            payment_obj = Payments.objects.create(
                code=payment_code,
                name=name,
                email=email,
                phone=phone[:15] if phone else None,
                person_group=person_group[:20],
                amount=amount_decimal,
                message=message_text,
                is_paid=False,
                student=student,
                church_admin=church_admin,
                subjects_id=subject_obj,
            )
            log_payment_event(
                "MAKE_PAYMENT_INITIATED",
                payment_id=payment_obj.id,
                student_id=student.id if student else None,
                person_group=person_group,
                amount=f"{amount_decimal:.2f}",
            )

            request.session["payment_temp"] = {
                "id": payment_obj.id,
                "name": name,
                "email": email,
                "phone": phone,
                "group": person_group,
                "student_name": student.get_full_name() if student else name,
                "amount": f"{amount_decimal:.2f}",
                "message": message_text,
            }
            request.session.modified = True
            return redirect("student_confirm_payment")

        except Exception as e:
            logger.error(f"Error processing payment Form submission: {e}", exc_info=True)
            messages.error(request, f"Error processing form: {e}")

    return render_payment_form()
    

def signin(request):
    users =  Users.objects.all()
    if request.method == "POST":
        username = request.POST['email']
        password = request.POST['password']
        login_role = request.POST.get('login_role', 'student')

        user = authenticate(request, email = username, password = password)
        if user is not None:
            # Check role-specific access before logging them in entirely (or log them in and redirect fallback)
            
            if login_role == 'church_admin':
                # Determine if user is actually a ChurchAdmin (meaning they own it)
                church_admin_obj = ChurchAdmins.objects.filter(student__user=user, deleted_at__isnull=True).first()
                if not church_admin_obj:
                    messages.error(request, "You do not have a Church Admin account.")
                    return redirect("signin")
                
                if not church_admin_obj.is_paid and church_admin_obj.student and not church_admin_obj.student.status and not church_admin_obj.student.active:
                    payment = Payments.objects.filter(church_admin=church_admin_obj, is_paid=False).first()
                    if not payment:
                        payment = Payments.objects.create(
                            name=f"{user.first_name} {user.last_name or ''}".strip(),
                            email=user.email,
                            person_group="church_admin",
                            amount=church_admin_obj.amount,
                            is_paid=False,
                            church_admin=church_admin_obj
                        )
                    login(request, user)
                    request.session['registration_payment_id'] = payment.id
                    messages.warning(request, "Please complete your registration payment to activate your Church Admin account.")
                    return redirect('registration_payment')
                
                login(request, user)
                return redirect('church_admin_dashboard')
                
            elif login_role == 'church_user':
                # They must have a linked church admin, but they must NOT be the admin itself for strict separation.
                # If you allow admins to log in as users, just checking user.church_admin is enough.
                if not user.church_admin:
                    messages.error(request, "You are not affiliated with any Church User account.")
                    return redirect("signin")
                
                login(request, user)
                return redirect('church_user_home')
                
            # 'student' generic fallback role
            role = user.user_roles.first().role.name if user.user_roles.exists() else "No Role"
            
            if role == "Student":
                student = Students.objects.filter(user=user).first()
                if student:
                    # Registration fee on an installment plan: the plan decides, not the full-fee screen
                    from home.installments import registration_plan_status
                    plan_status = None if student.is_paid else registration_plan_status(student)
                    if plan_status == "finalized":
                        login(request, user)
                        return redirect('student_inactive')

                    if not student.is_paid and not plan_status:
                        # Look for existing unpaid registration payment
                        payment = (
                            Payments.objects.filter(student=student, is_paid=False, subjects_id__isnull=True, deleted_at__isnull=True)
                            .exclude(code__in=['ADMIN_FEE', 'STUDENT_PAY', 'FEE_PLAN'])
                            .exclude(code__startswith='RETEST-')
                            .exclude(fee_account__status__in=['finalized', 'active'])
                            .first()
                        )
                        
                        if payment:
                            balance_due = float(payment.amount or 0)
                            balance_due = student.get_balance_due()
                            
                            if balance_due > 0:
                                payment = Payments.objects.create(
                                    name=f"{student.first_name} {student.last_name or ''}".strip(),
                                    email=student.email,
                                    phone=student.phone_number,
                                    person_group="student",
                                    amount=balance_due,
                                    is_paid=False,
                                    student=student
                                )
                        
                        if payment and balance_due > 0:
                            login(request, user)
                            request.session['registration_payment_id'] = payment.id
                            messages.warning(request, f"Please complete your registration payment of ${balance_due:.2f} to proceed.")
                            return redirect('registration_payment')
                        else:
                            student.is_paid = True
                            student.save()
                    
                    if not student.active:
                        login(request, user)
                        return redirect('student_inactive')
            
            login(request, user)
            return redirect('admin_index')
        else:
            messages.info(request,"User name or password incorrect")
            return redirect("signin")
    return render(request,"site_pages/login.html")

def signout(request):
    logout(request)
    return redirect("index")

def signup_student(request):
    """Delegate student registration to student app handler with full error handling and email notifications."""
    from student.views import signup_student as student_app_signup
    return student_app_signup(request)


def student_application_success(request,  student_id):
    """Success page after application submission"""
    student = Students.objects.get(student_id=student_id)
    return render(request, "site_pages/application_success.html", {"student": student.student_id})

# Optional: Email notification functions
def send_application_confirmation_email(student):
    """
    Send beautiful confirmation email to student after application submission
    """
    return send_student_registration_email(
        student=student,
        course=getattr(student, "course_applied", None),
        course_fee=0.0,
    )


def send_admin_notification_email(student):
    """
    Send notification email to admin when new application is submitted
    """
    return notify_admin_student_registration(
        student=student,
        registration_type="Student Application",
        action_path=f"/menu/students/view/{student.id}/" if getattr(student, "id", None) else "/menu/admin/applications/",
    )

def contact(request):
    if request.method == 'POST':
        # reCAPTCHA validation
        recaptcha_response = request.POST.get('g-recaptcha-response')

        data = {
            'secret': settings.RECAPTCHA_SECRET_KEY,
            'response': recaptcha_response
        }

        r = requests.post('https://www.google.com/recaptcha/api/siteverify', data=data)
        result = r.json()
        
        print("--- reCAPTCHA contact DEBUG ---")
        print("Secret Key:", settings.RECAPTCHA_SECRET_KEY)
        print("Response token in POST:", recaptcha_response)
        print("Google API verification result:", result)
        print("---------------------------------")

        if result.get('success'):
            # Save contact form
            contact_obj = Contacts.objects.create(
                name=request.POST.get('name'),
                email=request.POST.get('email'),
                subject=request.POST.get('subject'),
                message=request.POST.get('message'),
                created_at=datetime.now()
            )
            notify_admin_chat_or_support(
                action_type="Contact Us Inquiry",
                sender_name=contact_obj.name,
                sender_email=contact_obj.email,
                subject_text=contact_obj.subject,
                message_text=contact_obj.message,
                action_path=f"/menu/admin/contact/{contact_obj.id}/view/",
            )

            messages.success(request, "Your message has been sent successfully!")
            return redirect('contact-us')  # reload same page to show success message
        else:
            error_msgs = result.get('error-codes', [])
            err_str = f" ({', '.join(error_msgs)})" if error_msgs else ""
            messages.error(request, f"reCAPTCHA verification failed{err_str}. Please try again.")
            return redirect('contact-us')

    return render(request, "site_pages/contact.html", {
        "RECAPTCHA_SITE_KEY": settings.RECAPTCHA_SITE_KEY
    })


    
def admin_functions():
    print(AdminPages.objects.all())

@login_required
def student_index(request):
    try:
        # student  = request.user.student
        student= Students.objects.get(user=request.user)
    except:
        student = None
    print("--------------",student)
    print("LOGGED USER =", request.user.id)
    print("USER EMAIL =", request.user.email)
    print("USER NAME =", request.user.username)

    context = {
        'student': student,
    }
    return render(request, 'student/index.html')

def courses(request):
    courses = Courses.objects.filter(status=1).order_by('id')
    return render(request, 'site_pages/course_list.html', {'courses': courses})

def register(request):
    return render(request, 'site_pages/register.html')

def generate_password(length=10):
    characters = string.ascii_letters + string.digits
    return ''.join(random.choice(characters) for _ in range(length))

def forgot_password(request):
    if request.method == "POST":
        email = request.POST.get("email")

        try:
            # Find the student
            student = Users.objects.get(email=email)
        except Users.DoesNotExist:
            messages.error(request, "No account found with this email.")
            return redirect("forgot_password")

        # Generate new password
        new_password = get_random_string(length=10)
        try:
            # Save new password
            student.set_password(new_password)
            student.save()
        except Exception as e:
            print("Password update error:", e)

        student_data = Students.objects.filter(email=email).first()
        recipient_first_name = student_data.first_name if student_data else (student.name or "User")
        # Email content (same format as your register email)
        subject = "Your Password Reset Request"
        message = f"""
        Hello {recipient_first_name},
               
        We received a request to reset your password.

        Your new temporary login details are:

        Email: {student.email}
        Temporary Password: {new_password}

        Please log in and change your password immediately for security purposes.

        Login here: {build_site_url('/signin/')}

        Best regards,
        Trinity Theological Seminary
        """

        # Send email
        email_sent = send_mail(
            subject=subject,
            message=message,
            from_email=settings.DEFAULT_FROM_EMAIL,
            recipient_list=[student.email],
            fail_silently=False,
        )

        notify_admin_request(
            "Password Reset Request",
            student=student_data,
            details=[
                ("Account Email", student.email),
                ("Reset Email Sent", "Yes" if email_sent else "No"),
            ],
            action_path=f"/menu/students/view/{student_data.id}/" if student_data else "/menu/admin/users/",
        )

        if email_sent:
            messages.success(request, f"New password has been sent to {student.email}")
        else:
            messages.error(request, "Password reset failed. Unable to send email.")

        return redirect("forgot_password")

    return render(request, "site_pages/forgot_password.html")

def signup_guest(request):
    """
    Handle guest registration form submission
    GET: Display the registration form
    POST: Process and save the registration
    """
    
    if request.method == 'POST':
        try:
            with transaction.atomic():
                # Generate unique guest ID
                guest_id = f"GST{uuid.uuid4().hex[:8].upper()}"
                print("guest_id:", guest_id)
                
                # Validate required fields
                required_fields = ['first_name', 'last_name', 'email', 'phone_number', 
                                 'date_of_birth', 'gender', 'mailing_address', 'city', 
                                 'state', 'country', 'zipcode', 'timezone', 'language', 
                                 'church_affiliation', 'associate_degree', 'phone_code']
                missing_fields = []
                
                for field in required_fields:
                    if not request.POST.get(field):
                        missing_fields.append(field.replace('_', ' ').title())
                
                if missing_fields:
                    messages.error(request, f"Missing required fields: {', '.join(missing_fields)}")
                    context = get_guest_context()
                    return render(request, 'site_pages/guest_register.html', context)
                
                # Get language instance
                language_id = request.POST.get('language')
                try:
                    language = Languages.objects.get(id=language_id)
                except Languages.DoesNotExist:
                    messages.error(request, 'Invalid language selection.')
                    context = get_guest_context()
                    return render(request, 'site_pages/guest_register.html', context)
                
                # Check if email already exists
                if Users.objects.filter(email=request.POST.get('email')).exists():
                    messages.error(request, 'A guest account with this email already exists.')
                    context = get_guest_context()
                    return render(request, 'site_pages/guest_register.html', context)
                
                # Check if email already exists in Users table
                if Users.objects.filter(email=request.POST.get('email')).exists():
                    messages.error(request, 'An account with this email already exists.')
                    context = get_guest_context()
                    return render(request, 'site_pages/guest_register.html', context)
                
                # Get reCAPTCHA response
                recaptcha_response = request.POST.get('g-recaptcha-response')
                
                try:
                    data = {
                        'secret': settings.RECAPTCHA_SECRET_KEY,
                        'response': recaptcha_response
                    }
                    
                    r = requests.post('https://www.google.com/recaptcha/api/siteverify', 
                                    data=data, timeout=5)
                    result = r.json()
                    
                    print("--- reCAPTCHA signup_guest DEBUG ---")
                    print("Secret Key:", settings.RECAPTCHA_SECRET_KEY)
                    print("Response token in POST:", recaptcha_response)
                    print("Google API verification result:", result)
                    print("------------------------------------")
                    
                    if not result.get('success'):
                        error_msgs = result.get('error-codes', [])
                        err_str = f" ({', '.join(error_msgs)})" if error_msgs else ""
                        messages.error(request, f"Invalid reCAPTCHA{err_str}. Please try again.")
                        context = get_guest_context()
                        return render(request, 'site_pages/guest_register.html', context)
                        
                except requests.exceptions.RequestException as e:
                    print("--- reCAPTCHA signup_guest EXCEPTION ---")
                    print("Request exception:", e)
                    print("----------------------------------------")
                    messages.error(request, f"reCAPTCHA verification failed due to a network issue: {str(e)}. Please try again.")
                    context = get_guest_context()
                    return render(request, 'site_pages/guest_register.html', context)
                    
                except ValueError as e:
                    print("--- reCAPTCHA signup_guest EXCEPTION ---")
                    print("Value/JSON exception:", e)
                    print("----------------------------------------")
                    messages.error(request, "Unexpected reCAPTCHA response. Please try again.")
                    context = get_guest_context()
                    return render(request, 'site_pages/guest_register.html', context)
                
                # # Create guest record
                # guest = Users.objects.create(
                #     guest_id=guest_id,
                #     associate_degree_id=request.POST.get('associate_degree') or None,
                #     first_name=request.POST.get('first_name'),
                #     middle_name=request.POST.get('middle_name') or None,
                #     last_name=request.POST.get('last_name'),
                #     email=request.POST.get('email'),
                #     phone_code=int(request.POST.get('phone_code')) if request.POST.get('phone_code') else None,
                #     phone_number=request.POST.get('phone_number'),
                #     date_of_birth=request.POST.get('date_of_birth'),
                #     gender=request.POST.get('gender'),
                #     mailing_address=request.POST.get('mailing_address'),
                #     city=request.POST.get('city'),
                #     state=request.POST.get('state'),
                #     country_id=request.POST.get('country'),
                #     zipcode=request.POST.get('zipcode'),
                #     timezone=request.POST.get('timezone'),
                #     language_id=language.id,
                #     church_affiliation=request.POST.get('church_affiliation'),
                #     created_at=timezone.now(),
                #     updated_at=timezone.now(),
                #     status=False,
                #     active=False
                # )
                
                # Generate random password
                password = get_random_string(10)               
                
                first_name = request.POST.get('first_name')
                middle_name = request.POST.get('middle_name') or None
                last_name = request.POST.get('last_name')
                email = request.POST.get('email')
                user = Users.objects.create(
                    name=f"{first_name} {last_name or ''}".strip(),
                    email=email,
                    username=guest_id,   # Student ID becomes username
                    created_at=timezone.now(),
                    updated_at=timezone.now(),
                    is_active=False,                   
                )      
                
                # Set hashed password
                user.set_password(password)
                user.save()
                
                # Send beautiful themed welcome email to guest
                email_sent = send_guest_welcome_email(user, guest_id, password)
                if email_sent:
                    messages.success(request, f'Guest account created successfully! Login details sent to {email}')
                    logger.info(f'Email sent successfully to {email}')
                else:
                    messages.warning(request, 'Guest account created but email could not be sent.')
                    logger.warning(f'Email failed to send to {email}')

                notify_admin_student_registration(
                    registration_type="Guest Registration",
                    details=[
                        ("Guest ID", guest_id),
                        ("Name", f"{first_name or ''} {middle_name or ''} {last_name or ''}".replace("  ", " ").strip()),
                        ("Email", email),
                        ("Phone", f"{request.POST.get('phone_code') or ''} {request.POST.get('phone_number') or ''}".strip()),
                        ("Language", language.language_name),
                        ("Church Affiliation", request.POST.get('church_affiliation')),
                    ],
                    action_path="/menu/admin/users/",
                )
                
                return redirect('guest_registration_success', guest_id=guest_id)
                
        except Languages.DoesNotExist:
            messages.error(request, 'Invalid language selection.')
            context = get_guest_context()
            return render(request, 'site_pages/guest_register.html', context)
            
        except ValueError as e:
            messages.error(request, f'Invalid data format: {str(e)}')
            context = get_guest_context()
            return render(request, 'site_pages/guest_register.html', context)
            
        except Exception as e:
            messages.error(request, f'An error occurred while submitting your registration. Please try again.')
            print(f"Error in guest registration: {str(e)}")
            logger.error(f"Guest registration error: {str(e)}")
            context = get_guest_context()
            return render(request, 'site_pages/guest_register.html', context)
    
    # GET request - display the form
    else:
        context = get_guest_context()
        return render(request, 'site_pages/guest_register.html', context)

def get_guest_context():
    """Helper function to get context for guest registration form"""
    return {
        'languages': Languages.objects.filter(status=True) if hasattr(Languages, 'status') else Languages.objects.all(),
        'countries': Countries.objects.all(),        
        'courses': Courses.objects.all(), 
        'RECAPTCHA_SITE_KEY': settings.RECAPTCHA_SITE_KEY
    }

def signup_church_admin(request):
    """
    Handle church admin registration form submission
    GET: Display the registration form
    POST: Process and save the registration
    """
    
    if request.method == 'POST':
        try:
            with transaction.atomic():
                # Generate unique ID based on role
                register_as = request.POST.get('register_as')
                is_user = (register_as == 'user')
                
                required_fields = ['register_as', 'first_name', 
                                 'last_name', 'email', 'phone_code', 'phone_number', 'date_of_birth', 
                                 'gender', 'mailing_address', 'city', 'state', 'country', 'zipcode', 
                                 'timezone', 'language']
                
                if is_user:
                    required_fields.extend(['church_code', 'church_affiliation'])
                else:
                    required_fields.extend(['associate_degree', 'package', 'name_of_church'])
                
                missing_fields = []
                for field in required_fields:
                    if not request.POST.get(field):
                        missing_fields.append(field.replace('_', ' ').title())
                
                if missing_fields:
                    messages.error(request, f"Missing required fields: {', '.join(missing_fields)}")
                    context = get_church_admin_context()
                    return render(request, 'site_pages/church_admin_register.html', context)
                
                email = request.POST.get('email')
                
                # For Users, verify church code exists
                church_admin_obj = None
                church_code_obj = None
                church_code = request.POST.get('church_code')
                if is_user:
                    # User needs to join an existing church
                    church_admin_obj = ChurchAdmins.objects.filter(code=church_code).first()
                    if not church_admin_obj:
                        messages.error(request, 'Invalid church code. Please ask your Church Admin for a valid code.')
                        context = get_church_admin_context()
                        return render(request, 'site_pages/church_admin_register.html', context)
                    
                    if not church_admin_obj.is_paid:
                        messages.error(request, 'Church registration fee has not been paid. Please contact your Church Admin.')
                        context = get_church_admin_context()
                        return render(request, 'site_pages/church_admin_register.html', context)
                else:
                    # Admin/Pastor/Elder is creating a new church code
                    church_code = get_random_string(6).upper()
                    package_id = request.POST.get('package')
                    # Find the package (ChurchLoginCodeSettings) for this selection
                    church_code_obj = ChurchLoginCodeSettings.objects.filter(id=package_id).first()
                    if not church_code_obj:
                        messages.error(request, 'Could not find a valid package. Please select a valid package.')
                        context = get_church_admin_context()
                        return render(request, 'site_pages/church_admin_register.html', context)
                
                # Get language instance
                language_id = request.POST.get('language')
                try:
                    language = Languages.objects.get(id=language_id)
                except Languages.DoesNotExist:
                    messages.error(request, 'Invalid language selection.')
                    context = get_church_admin_context()
                    return render(request, 'site_pages/church_admin_register.html', context)
                
                # Check if email already exists in Users table
                if Users.objects.filter(email=email).exists():
                    messages.error(request, 'An account with this email already exists.')
                    context = get_church_admin_context()
                    return render(request, 'site_pages/church_admin_register.html', context)
                
                # Get reCAPTCHA response
                recaptcha_response = request.POST.get('g-recaptcha-response')
                
                try:
                    data = {
                        'secret': settings.RECAPTCHA_SECRET_KEY,
                        'response': recaptcha_response
                    }
                    r = requests.post('https://www.google.com/recaptcha/api/siteverify', data=data, timeout=5)
                    result = r.json()
                    
                    print("--- reCAPTCHA signup_church_admin DEBUG ---")
                    print("Secret Key:", settings.RECAPTCHA_SECRET_KEY)
                    print("Response token in POST:", recaptcha_response)
                    print("Google API verification result:", result)
                    print("-------------------------------------------")
                    
                    if not result.get('success'):
                        error_msgs = result.get('error-codes', [])
                        err_str = f" ({', '.join(error_msgs)})" if error_msgs else ""
                        messages.error(request, f"Invalid reCAPTCHA{err_str}. Please try again.")
                        context = get_church_admin_context()
                        return render(request, 'site_pages/church_admin_register.html', context)
                except Exception as e:
                    print("--- reCAPTCHA signup_church_admin EXCEPTION ---")
                    print("Exception:", e)
                    print("-----------------------------------------------")
                    messages.error(request, f"reCAPTCHA verification failed: {str(e)}. Please try again.")
                    context = get_church_admin_context()
                    return render(request, 'site_pages/church_admin_register.html', context)
                
                # Common data
                first_name = request.POST.get('first_name')
                last_name = request.POST.get('last_name')
                unique_prefix = "CHU" if is_user else "CHA"
                new_id = f"{unique_prefix}{uuid.uuid4().hex[:8].upper()}"
                
                # 1. ALWAYS Create Students record
                student = Students.objects.create(
                    student_id=new_id,
                    first_name=first_name,
                    middle_name=request.POST.get('middle_name') or None,
                    last_name=last_name,
                    email=email,
                    gender=request.POST.get('gender'),
                    phone_code=int(request.POST.get('phone_code')) if request.POST.get('phone_code') else None,
                    phone_number=request.POST.get('phone_number'),
                    date_of_birth=request.POST.get('date_of_birth'),
                    mailing_address=request.POST.get('mailing_address'),
                    city=request.POST.get('city'),
                    state=request.POST.get('state'),
                    country_id=request.POST.get('country'),
                    zip_code=request.POST.get('zipcode'),
                    timezone=request.POST.get('timezone'),
                    language_id=language.id,
                    church_affiliation=request.POST.get('church_affiliation'),
                    created_at=timezone.now(),
                    updated_at=timezone.now(),
                    status=False,
                    active=False
                )

                if not is_user:
                    # 2. Create ChurchAdmins record if they are Admin
                    church_admin_obj = ChurchAdmins.objects.create(
                        student=student,
                        name_of_church=request.POST.get('name_of_church'),
                        name_of_paster=request.POST.get('name_of_paster') or None,
                        church_address=request.POST.get('church_address') or None,
                        church_code_id=church_code_obj.id,
                        code=church_code,
                        amount=church_code_obj.amount if church_code_obj else 0.0,
                        max_user_no=church_code_obj.max_user_no if church_code_obj else 0,
                        current_user_no=1, # Including themselves
                        is_paid=False,
                        created_at=timezone.now(),
                        updated_at=timezone.now(),
                    )
                else:
                    # For User, increment the church admin user count
                    if church_admin_obj:
                        church_admin_obj.current_user_no = (church_admin_obj.current_user_no or 0) + 1
                        church_admin_obj.save()

                # Generate random password
                password = get_random_string(10)
                
                # 3. Create User record
                user = Users.objects.create(
                    name=f"{first_name} {last_name}".strip(),
                    email=email,
                    username=new_id,
                    church_admin=church_admin_obj, # This links the user to the ChurchAdmin
                    created_at=timezone.now(),
                    updated_at=timezone.now(),
                    is_active=False,
                )
                
                # Link user back to student
                student.user = user
                student.save()

                # Set hashed password
                user.set_password(password)
                user.save()
                
                if not is_user:
                    # Redirect to payment for Church Admin
                    from home.models import Payments
                    payment = Payments.objects.create(
                        name=f"{first_name} {last_name}".strip(),
                        email=email,
                        phone=request.POST.get('phone_number'),
                        person_group="church_admin",
                        amount=church_admin_obj.amount,
                        is_paid=False,
                        student=student,
                        church_admin=church_admin_obj
                    )
                    request.session['registration_payment_id'] = payment.id

                    # 1. Send beautiful welcome & payment email to Church Admin
                    send_church_admin_welcome_email(
                        church_admin_obj=church_admin_obj,
                        student=student,
                        temp_password=password,
                        payment_link=build_site_url('/register/payment/'),
                    )

                    # 2. Send notification to Seminary Admin (admin@mytts.org)
                    notify_admin_student_registration(
                        student=student,
                        registration_type="Church Admin Registration",
                        details=[
                            ("Church Name", church_admin_obj.name_of_church if church_admin_obj else "N/A"),
                            ("Church Code", church_admin_obj.code if church_admin_obj else "N/A"),
                            ("Registration Fee", f"${float(church_admin_obj.amount or 0):.2f}"),
                            ("Payment Status", "Pending Payment"),
                        ],
                        action_path="/menu/admin/church-codes",
                    )
                    return redirect('registration_payment')
                else:
                    # Send beautiful email and redirect to success for Church User
                    role_display = "Church User"
                    try:
                        # 1. Send beautiful welcome email to Church User
                        send_church_user_welcome_email(
                            student=student,
                            church_admin_obj=church_admin_obj,
                            temp_password=password,
                        )
                        messages.success(request, f'{role_display} account created successfully! Details sent to {email}')
                        logger.info(f'Church user registration email sent to {email}')

                        # 2. Send approval request email to Super Admin (admin@mytts.org)
                        notify_admin_student_registration(
                            student=student,
                            registration_type="Church User Registration (Approval Required)",
                            details=[
                                ("Church", church_admin_obj.name_of_church if church_admin_obj else "N/A"),
                                ("Church Code", church_admin_obj.code if church_admin_obj else "N/A"),
                                ("Church Admin", church_admin_obj.student.first_name if (church_admin_obj and church_admin_obj.student) else "N/A"),
                            ],
                            action_path=f"/menu/students/view/{student.id}/",
                        )

                        # 3. Send approval request email to corresponding Church Admin / Pastor
                        send_church_admin_approval_request_email(church_admin_obj, student)
                            
                    except Exception as e:
                        messages.warning(request, f'{role_display} account created but error sending email: {str(e)}')
                        logger.error(f'Email error: {str(e)}')
                    
                    return redirect('church_admin_registration_success', admin_id=new_id)             
        
        except Languages.DoesNotExist:
            logger.error("Languages.DoesNotExist during registrations")
            messages.error(request, 'Invalid language selection.')
            context = get_church_admin_context()
            return render(request, 'site_pages/church_admin_register.html', context)
        
        except IntegrityError as e:
            logger.error(f"IntegrityError in registration: {str(e)}")
            error_msg = str(e)
            if 'unique' in error_msg.lower() and 'email' in error_msg.lower():
                messages.error(request, 'This email is already registered. Please use a different email or log in.')
            else:
                messages.error(request, 'A database error occurred. Please ensure all details are correct.')
            context = get_church_admin_context()
            return render(request, 'site_pages/church_admin_register.html', context)
            
        except ValueError as e:
            logger.error(f"ValueError in registration: {str(e)}")
            messages.error(request, f'Invalid data format: {str(e)}')
            context = get_church_admin_context()
            return render(request, 'site_pages/church_admin_register.html', context)
            
        except Exception as e:
            logger.exception("Unexpected error in church admin registration")
            messages.error(request, f'An error occurred while submitting your registration. Please try again later.')
            context = get_church_admin_context()
            return render(request, 'site_pages/church_admin_register.html', context)
    
    # GET request - display the form
    else:
        context = get_church_admin_context()
        return render(request, 'site_pages/church_admin_register.html', context)


def get_church_admin_context():
    """Helper function to get context for church admin registration form"""
    import json
    packages_query = ChurchLoginCodeSettings.objects.filter(status=1)
    packages_by_branch = {}
    for pkg in packages_query:
        if pkg.branches_id not in packages_by_branch:
            packages_by_branch[pkg.branches_id] = []
        packages_by_branch[pkg.branches_id].append({
            'id': pkg.id,
            'name': pkg.name,
            'amount': pkg.amount,
            'max_user': pkg.max_user_no
        })
        
    return {
        'languages': Languages.objects.filter(status=True) if hasattr(Languages, 'status') else Languages.objects.all(),
        'countries': Countries.objects.all(),
        'branches': Branches.objects.filter(is_associate_degree=True, status=True),
        'packages_json': json.dumps(packages_by_branch),
        'RECAPTCHA_SITE_KEY': settings.RECAPTCHA_SITE_KEY,
        'selected_branch': None, # Default if needed
    }

def check_email_exists(request):
    """AJAX view to check if an email already exists in Users"""
    email = request.GET.get('email', '').strip()
    if not email:
        return JsonResponse({'exists': False, 'message': 'Email is required'}, status=400)
    
    exists = Users.objects.filter(email=email).exists()
    return JsonResponse({
        'exists': exists,
        'message': 'This email is already registered.' if exists else 'Email is available.'
    })

def check_church_code(request):
    """AJAX view to check if a church code exists in ChurchAdmins"""
    code = request.GET.get('code', '').strip()
    if not code:
        return JsonResponse({'exists': False, 'message': 'Code is required'}, status=400)
    
    exists = ChurchAdmins.objects.filter(code=code).exists()
    return JsonResponse({
        'exists': exists,
        'message': 'Valid church code found.' if exists else 'Invalid church code. Please check with your Church Admin.'
    })

# Success page views
def guest_registration_success(request, guest_id):
    """Display success page after guest registration"""
    try:
        guest = Users.objects.get(username=guest_id)
        context = {
            'guest': guest,
            'title': 'Registration Successful'
        }
        return render(request, 'site_pages/guest_success.html', context)
    except Users.DoesNotExist:
        messages.error(request, 'Guest account not found.')
        return redirect('guest_register')


def church_admin_registration_success(request, admin_id):
    """Display success page after church admin registration"""
    try:
        admin = Users.objects.get(username=admin_id)
        context = {
            'admin': admin,
            'title': 'Registration Successful'
        }
        return render(request, 'site_pages/church_admin_success.html', context)
    except ChurchAdmins.DoesNotExist:
        messages.error(request, 'Church admin account not found.')
        return redirect('church_admin_register')


from django.views.decorators.csrf import csrf_exempt
from home.models import Payments

def registration_payment(request):
    payment_id = request.session.get("registration_payment_id")
    
    if not payment_id and request.user.is_authenticated:
        # Self-healing check for logged-in student who direct-navigates
        student = Students.objects.filter(user=request.user).first()
        if student and not student.is_paid:
            from home.installments import registration_plan_status
            if registration_plan_status(student):
                return redirect("student_inactive")
            payment = (
                Payments.objects.filter(student=student, is_paid=False, subjects_id__isnull=True, deleted_at__isnull=True)
                .exclude(code__in=['ADMIN_FEE', 'STUDENT_PAY', 'FEE_PLAN'])
                .exclude(code__startswith='RETEST-')
                .exclude(fee_account__status__in=['finalized', 'active'])
                .first()
            )
            if payment:
                balance_due = float(payment.amount or 0)
            else:
                balance_due = student.get_balance_due()
                
                if balance_due > 0:
                    payment = Payments.objects.create(
                        name=f"{student.first_name} {student.last_name or ''}".strip(),
                        email=student.email,
                        phone=student.phone_number,
                        person_group="student",
                        amount=balance_due,
                        is_paid=False,
                        student=student
                    )
            
            if payment and balance_due > 0:
                payment_id = payment.id
                request.session["registration_payment_id"] = payment.id
            else:
                student.is_paid = True
                student.save()
                messages.success(request, "Your registration fee has already been paid.")
                return redirect("student_home")

    if not payment_id:
        messages.error(request, "No pending registration payment found.")
        return redirect("register")
    
    payment = get_object_or_404(Payments, id=payment_id)
    from home import installments as inst
    if payment.is_paid:
        messages.success(request, "This registration fee has already been paid.")
        if request.user.is_authenticated:
            return redirect("student_home")
        return redirect("index")

    iplan = None
    if inst.is_covered_invoice(payment) or payment.code == inst.PLAN_PAYMENT_CODE:
        # Registration fee moved into an installment plan: this page takes the plan's first payment.
        first = _registration_plan_first_payment(payment)
        if first is None:
            request.session.pop("registration_payment_id", None)
            if request.user.is_authenticated:
                return redirect("student_inactive")
            messages.info(request, "Your registration fee is on an installment plan. Sign in to see your plan and make payments.")
            return redirect("signin")
        if first.id != payment.id:
            request.session["registration_payment_id"] = first.id
        payment = first
        account = payment.fee_account
        plan = inst.get_plan(account)
        schedule = inst.projected_rows(plan, account.net_amount)
        iplan = {
            "state": "chosen",
            "account": account,
            "plan": plan,
            "net": account.net_amount,
            "schedule": schedule,
            "installments": [r for r in schedule if r["sequence"]],
            "can_undo": inst.is_student_created(account),
        }
    else:
        key = _registration_plan_key(payment)
        if key:
            iplan = {"state": "offer", "keys": [key], "key": key}

    context = {
        "payment": payment,
        "iplan": iplan,
        "PAYPAL_CLIENT_ID": settings.PAYPAL_CLIENT_ID,
        **Payments.manual_payment_context(),
    }
    return render(request, "site_pages/registration_payment.html", context)


def _registration_plan_key(payment):
    """Item key of a student registration invoice that may be paid in installments, or None."""
    from home import installments as inst
    student = payment.student
    if payment.person_group != "student" or payment.church_admin_id or not student or not student.user_id:
        return None
    if inst.student_open_account(student):
        return None
    try:
        allowed = {i["key"] for i in inst.student_convertible_items(student)}
    except Exception:
        logger.exception("Could not list plan items for registration payment %s", payment.id)
        return None
    key = f"payment:{payment.id}"
    return key if key in allowed else None


def _registration_plan_first_payment(payment):
    """The unpaid first payment of the plan that carries this registration fee, while it can still be paid here."""
    from home import installments as inst
    from home.models import InstallmentPlan, StudentFeeAccount
    account = payment.fee_account
    if not account or account.status != StudentFeeAccount.STATUS_FINALIZED:
        return None
    plan = inst.get_plan(account)
    first = plan.first_payment if plan and plan.status == InstallmentPlan.STATUS_PENDING else None
    if not first or first.is_paid or first.deleted_at or first.zelle_screenshot:
        return None
    return first


def _registration_session_student(request):
    """(payment, student) for the registration checkout in this session, if it belongs to a student."""
    payment_id = request.session.get("registration_payment_id")
    payment = Payments.objects.select_related("student", "fee_account").filter(id=payment_id).first() if payment_id else None
    student = payment.student if payment else None
    if not student or not student.user_id or payment.church_admin_id:
        return None, None
    if request.user.is_authenticated and request.user.id != student.user_id:
        return None, None
    return payment, student


@require_POST
def registration_plan_start(request):
    """Pay the registration fee in installments: save the plan, then take its first payment on the checkout page."""
    from home import installments as inst
    from home.models import StudentFeeAccount
    payment, student = _registration_session_student(request)
    if not student or payment.is_paid:
        messages.error(request, "No pending registration payment found.")
        return redirect("registration_payment")
    try:
        with transaction.atomic():
            Students.objects.select_for_update().get(id=student.id)  # a double click must not open two plans
            account = inst.student_open_account(student)
            if account is None:
                key = _registration_plan_key(payment)
                if not key:
                    raise inst.PlanError("This registration fee can't be paid in installments. Please pay it in full.")
                account = inst.student_create_account(student, [key], actor=student.user, source="the registration checkout")
            elif account.id != payment.fee_account_id or account.status != StudentFeeAccount.STATUS_FINALIZED:
                raise inst.PlanError("You already have an installment plan open.")
            _, first = inst.start_plan(
                account,
                first_payment=request.POST.get("first_payment"),
                plan_months=request.POST.get("plan_months"),
                monthly_amount=request.POST.get("monthly_amount") or None,
                frequency=request.POST.get("payment_frequency"),
            )
    except inst.PlanError as exc:
        messages.error(request, str(exc))
        return redirect("registration_payment")
    except Exception:
        logger.exception("Student %s could not start an installment plan at registration", student.id)
        messages.error(request, "We couldn't set up your plan just now. Please try again or contact the office.")
        return redirect("registration_payment")
    request.session["registration_payment_id"] = first.id
    request.session.pop("paypal_expected_order", None)
    messages.success(request, f"Your plan is saved. Make your first payment of ${first.amount:,.2f} below to start it.")
    return redirect("registration_payment")


@require_POST
def registration_plan_undo(request):
    """Drop the plan chosen at registration (before its first payment) and go back to paying in full."""
    from home import installments as inst
    payment, student = _registration_session_student(request)
    account = payment.fee_account if payment else None
    if not account:
        return redirect("registration_payment")
    invoice = Payments.objects.filter(fee_account=account, is_paid=False, deleted_at__isnull=True).exclude(code=inst.PLAN_PAYMENT_CODE).first()
    try:
        inst.student_undo_account(account, actor=student.user)
    except inst.PlanError as exc:
        messages.error(request, str(exc))
        return redirect("registration_payment")
    if invoice:
        request.session["registration_payment_id"] = invoice.id
    request.session.pop("paypal_expected_order", None)
    messages.success(request, "Your plan was cancelled. You can pay in full or choose another plan.")
    return redirect("registration_payment")


@csrf_exempt
@require_POST
def capture_registration_payment(request):
    from decimal import Decimal
    from home.logging_utils import log_payment_event
    from home.paypal_utils import capture_and_verify_paypal_order, describe_capture_failure, record_paypal_reference_on_payment
    try:
        data = json.loads(request.body)
        order_id = (data.get("orderID") or "").strip()
        if not order_id:
            log_payment_event("REG_CAPTURE_MISSING_ORDER", level="ERROR")
            return JsonResponse({"status": "failed", "message": "Order ID missing"}, status=400)

        payment_id = request.session.get("registration_payment_id")
        if not payment_id:
            log_payment_event("REG_CAPTURE_NO_SESSION", level="ERROR", order_id=order_id)
            return JsonResponse({"status": "failed", "message": "No pending payment session"}, status=400)

        payment_obj = get_object_or_404(Payments, id=payment_id, deleted_at__isnull=True)
        expected_amount = Decimal(str(round(float(payment_obj.amount or 0), 2))).quantize(Decimal("0.01"))

        ok, capture_id, capture_json, err_msg = capture_and_verify_paypal_order(
            order_id=order_id,
            expected_amount_decimal=expected_amount,
            expected_currency="USD",
            idempotency_key=f"reg-{payment_obj.id}-{order_id}",
            expected_custom_id=f"payment:{payment_obj.id}",
        )
        if not ok:
            payload, http_status = describe_capture_failure(capture_json, err_msg)
            log_payment_event("REG_CAPTURE_FAILED", level="ERROR", payment_id=payment_obj.id, order_id=order_id, issue=payload["issue"], message=err_msg)
            return JsonResponse(payload, status=http_status)

        with transaction.atomic():
            locked_payment = Payments.objects.select_for_update().get(id=payment_obj.id)
            already_paid = locked_payment.is_paid
            locked_payment.is_paid = True
            record_paypal_reference_on_payment(locked_payment, order_id=order_id, capture_id=capture_id)
            locked_payment.save()

            log_payment_event(
                "REG_CAPTURE_SUCCESS",
                payment_id=locked_payment.id,
                student_id=locked_payment.student_id,
                church_admin_id=locked_payment.church_admin_id,
                order_id=order_id,
                capture_id=capture_id,
                amount=f"{expected_amount:.2f}",
                already_paid=already_paid,
            )

            redirect_url = "/"

            if locked_payment.code == "FEE_PLAN":
                # First payment of an installment plan chosen at registration: the post_save signal
                # starts the plan. The fee is not fully paid yet, so the student stays unpaid.
                student = locked_payment.student
                if not already_paid:
                    try:
                        send_payment_receipt_email(locked_payment, student=student)
                    except Exception as e:
                        logger.error(f"Failed to send plan first-payment receipt: {e}")
                    notify_admin_payment(
                        locked_payment,
                        payment_status="Paid (Registration Installment Plan, first payment)",
                        extra_details=[
                            ("Course", student.course_applied.course_name if student and student.course_applied else "N/A"),
                        ],
                    )
                if request.user.is_authenticated:
                    redirect_url = "/student/inactive/"
                elif student:
                    redirect_url = f"/student/application/success/{student.student_id}/"

            elif locked_payment.student:
                student = locked_payment.student
                student.is_paid = True
                student.save()

                if not already_paid:
                    try:
                        send_payment_receipt_email(locked_payment, student=student, is_registration=True)
                    except Exception as e:
                        logger.error(f"Failed to send student confirmation email: {e}")

                    notify_admin_payment(
                        locked_payment,
                        payment_status="Paid (Student Registration)",
                        extra_details=[
                            ("Course", student.course_applied.course_name if student.course_applied else "N/A"),
                        ],
                    )

                if request.user.is_authenticated:
                    redirect_url = "/student/"
                else:
                    redirect_url = f"/student/application/success/{student.student_id}/"

            elif locked_payment.church_admin:
                church_admin = locked_payment.church_admin
                church_admin.is_paid = True
                church_admin.save()

                if not already_paid:
                    try:
                        send_payment_receipt_email(locked_payment, church_admin=church_admin, is_registration=True)
                    except Exception as e:
                        logger.error(f"Failed to send church admin confirmation email: {e}")

                    notify_admin_payment(
                        locked_payment,
                        payment_status="Paid (Church Admin Registration)",
                        extra_details=[
                            ("Church Name", church_admin.name_of_church or "N/A"),
                            ("Church Code", church_admin.code or "N/A"),
                        ],
                    )

                if request.user.is_authenticated:
                    redirect_url = "/church-admin/dashboard/"
                else:
                    redirect_url = f"/church-admin/success/{church_admin.student.student_id}/"

            request.session.pop("registration_payment_id", None)
            request.session.pop("paypal_expected_order", None)

            return JsonResponse({"status": "success", "redirect_url": redirect_url, "transaction_id": capture_id})

    except Exception as e:
        log_payment_event("REG_CAPTURE_EXCEPTION", level="ERROR", exc_info=True, error=str(e))
        return JsonResponse({"status": "failed", "message": "Unable to verify payment with PayPal. Please check your email for a receipt before trying again."}, status=500)


@csrf_exempt
@require_POST
def paypal_webhook(request):
    """Receive and cryptographically verify PayPal webhook notifications."""
    from decimal import Decimal, InvalidOperation
    from home.logging_utils import log_payment_event
    from home.models import StudentsExams
    from home.paypal_utils import verify_paypal_webhook_signature, record_paypal_reference_on_payment
    from home.emails import send_admin_notification

    try:
        event = json.loads(request.body.decode("utf-8") or "{}")
    except Exception:
        log_payment_event("WEBHOOK_INVALID_PAYLOAD", level="ERROR")
        return JsonResponse({"status": "invalid payload"}, status=400)

    if not verify_paypal_webhook_signature(request.headers, event):
        log_payment_event("WEBHOOK_SIGNATURE_REJECTED", level="ERROR", event_type=event.get("event_type"))
        return JsonResponse({"status": "invalid signature"}, status=400)

    event_type = event.get("event_type", "")
    resource = event.get("resource") or {}
    capture_id = resource.get("id")
    order_id = ((resource.get("supplementary_data") or {}).get("related_ids") or {}).get("order_id")
    custom_id = (resource.get("custom_id") or "").strip()
    log_payment_event("WEBHOOK_RECEIVED", event_type=event_type, capture_id=capture_id, order_id=order_id, custom_id=custom_id)

    if event_type == "PAYMENT.CAPTURE.COMPLETED":
        amount_obj = resource.get("amount") or {}
        currency = amount_obj.get("currency_code")
        try:
            captured_val = Decimal(str(amount_obj.get("value"))).quantize(Decimal("0.01"))
        except (InvalidOperation, TypeError):
            return JsonResponse({"status": "ignored", "reason": "invalid amount"}, status=200)

        if currency != "USD":
            logger.warning("PayPal webhook non-USD currency=%s for capture=%s", currency, capture_id)
            return JsonResponse({"status": "ignored", "reason": "non-USD"}, status=200)

        payment_ids = []
        retest_exam_id = None
        if custom_id.startswith("student:") and ":items:" in custom_id:
            try:
                items_part = custom_id.split(":items:", 1)[1]
                payment_ids = [int(x) for x in items_part.split(",") if x.isdigit()]
            except Exception:
                payment_ids = []
        elif custom_id.startswith("payment:"):
            pid_part = custom_id.split(":", 1)[1]
            if pid_part.isdigit():
                payment_ids = [int(pid_part)]
        elif custom_id.startswith("retest:"):
            eid_part = custom_id.split(":", 1)[1]
            if eid_part.isdigit():
                retest_exam_id = int(eid_part)

        newly_paid = []
        with transaction.atomic():
            if retest_exam_id:
                se = StudentsExams.objects.select_for_update().filter(id=retest_exam_id).first()
                if se and not se.retest_paid:
                    p = Payments.objects.select_for_update().filter(code=f"RETEST-{se.id}", deleted_at__isnull=True).first()
                    expected = Decimal(str(round(float((p.amount if p else se.retest_fee) or 0), 2))).quantize(Decimal("0.01"))
                    if expected == captured_val:
                        se.retest_paid = True
                        se.is_approved = True
                        se.retest_status = "approved"
                        se.save()
                        if not p:
                            p = Payments.objects.create(
                                code=f"RETEST-{se.id}",
                                name=se.student.get_full_name(),
                                email=se.student.email or "",
                                phone=se.student.phone_number or "",
                                person_group="student",
                                amount=expected,
                                message=f"Retest payment for exam: {se.exam.exam_name}",
                                is_paid=True,
                                student=se.student,
                            )
                        else:
                            p.is_paid = True
                        record_paypal_reference_on_payment(p, order_id=order_id, capture_id=capture_id)
                        p.save()
                        newly_paid.append(p)
            elif payment_ids:
                locked = list(
                    Payments.objects.select_for_update().filter(id__in=payment_ids, deleted_at__isnull=True)
                )
                unpaid = [p for p in locked if not p.is_paid]
                if unpaid:
                    unpaid_sum = sum(
                        Decimal(str(round(float(p.amount or 0), 2))) for p in unpaid
                    ).quantize(Decimal("0.01"))
                    if unpaid_sum == captured_val:
                        for p in unpaid:
                            p.is_paid = True
                            record_paypal_reference_on_payment(p, order_id=order_id, capture_id=capture_id)
                            p.save()
                            newly_paid.append(p)
                            if p.code and p.code.startswith("RETEST-"):
                                eid = p.code.split("-", 1)[1]
                                if eid.isdigit():
                                    StudentsExams.objects.filter(id=int(eid)).update(
                                        retest_paid=True, is_approved=True, retest_status="approved"
                                    )
                            if p.student and not p.student.is_paid and p.student.get_balance_due() <= 0:
                                p.student.is_paid = True
                                p.student.save()
                            if p.church_admin and not p.church_admin.is_paid:
                                p.church_admin.is_paid = True
                                p.church_admin.save()

        for p in newly_paid:
            log_payment_event("WEBHOOK_PAYMENT_MARKED_PAID", payment_id=p.id, student_id=p.student_id, church_admin_id=p.church_admin_id, capture_id=capture_id, order_id=order_id, amount=str(p.amount))
            try:
                send_payment_receipt_email(p, student=p.student, church_admin=p.church_admin)
                notify_admin_payment(p, payment_status="Paid via PayPal Webhook")
            except Exception as notify_err:
                log_payment_event("WEBHOOK_NOTIFY_ERROR", level="ERROR", exc_info=True, payment_id=p.id, error=str(notify_err))

    elif event_type in ("PAYMENT.CAPTURE.DENIED", "PAYMENT.CAPTURE.REFUNDED", "PAYMENT.CAPTURE.REVERSED"):
        log_payment_event("WEBHOOK_ALERT", level="ERROR", event_type=event_type, capture_id=capture_id, order_id=order_id, custom_id=custom_id)
        try:
            send_admin_notification(
                subject=f"PayPal Alert: {event_type}",
                title=f"PayPal Event: {event_type}",
                subtitle="A PayPal payment requires administrative review.",
                details=[
                    ("Event Type", event_type),
                    ("Capture ID", capture_id or "N/A"),
                    ("Order ID", order_id or "N/A"),
                    ("Custom Reference", custom_id or "N/A"),
                ],
            )
        except Exception as e:
            logger.error("Failed sending webhook alert email: %s", e)

    return JsonResponse({"status": "ok"})


from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods
from home.ai_service import generate_chat_reply, search_database_for_answer

@csrf_exempt
@require_http_methods(["POST"])
def chatbot_api_view(request):
    """
    API endpoint for Trinity Theological Seminary AI Chatbot.
    Accepts JSON body: {'message': '...', 'history': [...]}
    Returns: JSON {'status': 'success', 'reply': '...', 'model': '...', 'source': 'ai'|'database'}
    """
    user_message = ""
    history = []
    try:
        if request.content_type and "application/json" in request.content_type:
            data = json.loads(request.body.decode('utf-8'))
        else:
            data = request.POST

        user_message = (data.get("message") or "").strip()
        raw_history = data.get("history", [])
        history = raw_history if isinstance(raw_history, list) else []

        if not user_message:
            return JsonResponse({
                "status": "error",
                "message": "Message is required."
            }, status=400)

        # Generate response using Gemini AI service (with automatic live DB search fallback)
        result = generate_chat_reply(user_message, history=history)

        try:
            chat_student = (
                Students.objects.filter(user=request.user).first()
                if request.user.is_authenticated
                else None
            )
            sender_name = (
                (request.user.name or request.user.email or request.user.username)
                if request.user.is_authenticated
                else "Website Visitor"
            )
            sender_email = request.user.email if request.user.is_authenticated else None
            notify_admin_chat_or_support(
                action_type="AI Chatbot Message",
                sender_name=sender_name,
                sender_email=sender_email,
                student=chat_student,
                message_text=user_message,
                extra_details=[
                    ("Reply Source", result.get("source", "ai")),
                    ("Model", result.get("model", "gemini")),
                    ("AI Reply", result.get("reply") or ""),
                    ("History Turns", len(history)),
                ],
                action_path=f"/menu/students/view/{chat_student.id}/" if chat_student else "/menu/admin/dashboard",
            )
        except Exception as mail_err:
            logger.warning(f"Failed sending chatbot admin notification: {mail_err}")

        return JsonResponse({
            "status": "success" if result.get("success") else "partial",
            "reply": result.get("reply"),
            "model": result.get("model", "gemini"),
            "source": result.get("source", "ai"),
        })

    except Exception as e:
        logger.error(f"Error in chatbot_api_view: {e}", exc_info=True)
        fallback_reply = None
        if user_message:
            try:
                fallback_reply = search_database_for_answer(user_message, history=history)
            except Exception as db_err:
                logger.error(f"Database fallback failed in chatbot_api_view: {db_err}")
        if fallback_reply:
            return JsonResponse({
                "status": "success",
                "reply": fallback_reply,
                "model": "database-search",
                "source": "database",
            })
        return JsonResponse({
            "status": "error",
            "reply": "Please explore our [Course Catalog](/course-list/), [Admission Process](/page/Admission-Process/), or reach out via [Contact Us](/contact-us/).",
            "message": str(e)
        }, status=500)


def media_fallback_view(request, media_path):
    """
    Catch-all view for legacy /media/<media_path> requests.
    Resolves numeric IDs (e.g. 3783) and relative file paths directly to S3 URLs.
    """
    from django.conf import settings
    from django.http import Http404
    clean_path = str(media_path).strip('/')
    if 'homesreekanthkylmpublic' in clean_path or 'cwamp64wwwtrinity' in clean_path:
        raise Http404("Invalid legacy file reference")
    if clean_path.isdigit():
        from home.models import MediaLibrary
        ml = MediaLibrary.objects.filter(id=int(clean_path)).first()
        if ml and ml.file_path:
            clean_path = str(ml.file_path).lstrip('/')

    if clean_path.startswith('media/'):
        clean_path = clean_path[6:]

    prefixes = [
        '',
        'uploads/students/',
        'uploads/certificates/1/',
        'uploads/certificates/2/',
        'uploads/certificates/3/',
        'uploads/certificates/4/',
        'uploads/certificates/5/',
        'uploads/',
        'student_photos/',
        'student_certificates/'
    ]
    
    media_root = getattr(settings, 'MEDIA_ROOT', os.path.join(settings.BASE_DIR, 'media'))
    matched_path = clean_path
    for p in prefixes:
        candidate = p + clean_path
        if os.path.exists(os.path.join(media_root, candidate)):
            matched_path = candidate
            break

    s3_domain = getattr(settings, 'AWS_S3_CUSTOM_DOMAIN', None)
    if s3_domain:
        return redirect(f"https://{s3_domain}/{matched_path}")

    return redirect(f"{settings.MEDIA_URL}{matched_path}")

# -------------------------------
#  ACADEMIC CATALOGUE (PUBLIC, VIEW-ONLY)
# -------------------------------
from django.http import FileResponse, Http404, HttpResponseForbidden

ACADEMIC_CATALOGUE_PATH = os.path.join(
    settings.BASE_DIR, "static", "catelogs", "TTS Academic Catalogue.pdf"
)


def academic_catalogue_pdf(request):
    """
    Public endpoint that streams the Academic Catalogue to the landing page's
    in-page PDF.js viewer only. Direct navigation is refused and the response
    is served inline and uncached. ?download=1 downloads the PDF.
    """
    # ?download=1 -> download the PDF (allowed for this document only)
    if request.GET.get("download") == "1":
        if not os.path.exists(ACADEMIC_CATALOGUE_PATH):
            raise Http404("File not found")
        return FileResponse(
            open(ACADEMIC_CATALOGUE_PATH, "rb"),
            as_attachment=True,
            filename="TTS Academic Catalogue.pdf",
            content_type="application/pdf",
        )

    if request.headers.get("X-Requested-With") != "XMLHttpRequest":
        return HttpResponseForbidden("The catalogue can only be viewed on the website.")

    if not os.path.exists(ACADEMIC_CATALOGUE_PATH):
        raise Http404("Catalogue not found")

    response = FileResponse(open(ACADEMIC_CATALOGUE_PATH, "rb"), content_type="application/pdf")
    response["Content-Disposition"] = 'inline; filename="catalogue"'
    response["Cache-Control"] = "no-store, no-cache, must-revalidate, private"
    response["Pragma"] = "no-cache"
    response["X-Content-Type-Options"] = "nosniff"
    return response
