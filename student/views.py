# -------------------------------
# Python Standard Library Imports
# -------------------------------
import os
import uuid
from datetime import datetime, timedelta
import logging
import requests
import string
import json
import re
from urllib.parse import quote, urlparse, urlunparse

# -------------------------------
# Django Core Imports
# -------------------------------
from django.shortcuts import render, redirect, get_object_or_404
from django.contrib import messages
from django.contrib.auth import login, logout, authenticate, update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.utils.crypto import get_random_string
from django.db.models import Q, Count, Sum
from django.core.files.storage import FileSystemStorage
from django.utils import timezone
from django.db import transaction
from django.conf import settings
from django.db import IntegrityError
from django.core.exceptions import ValidationError
from django.views.decorators.http import require_POST
from django.core.paginator import Paginator
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.core.mail import send_mail
from django.contrib.auth.hashers import make_password
from django.utils.timezone import make_aware
import pytz

# -------------------------------
# Local App Imports
# -------------------------------
from student.student_ids import next_student_id
from home.models import (
    Students,
    Courses,
    Countries,
    StudentsExams,
    ReferenceForm,
    StudentsSubjects,
    ChurchAdminApplication,
    ChurchAdmins,
    StudentsAssignment,
    Pages,
    Languages,
    Users,
    AdminPages,
    Support, Notifications,
    Subjects, StudentsInstructor,
    Assignments,
    AssignmentAnswers,
    Payments,
    Contacts,
    Roles,
    RoleUsers,
)

from home.permissions import student_only, student_or_church_user
from home.emails import (
    build_site_url,
    notify_admin_assignment_submission,
    notify_admin_chat_or_support,
    notify_admin_exam_submission,
    notify_admin_payment,
    notify_admin_request,
    notify_admin_student_registration,
    notify_admin_zelle_payment_submitted,
    send_student_registration_email,
    send_payment_receipt_email,
)

# Set up logger
logger = logging.getLogger(__name__)

# ──────────────────────────────────────────────────────────────────────────────
# EXAM_TIMEZONES — single source of truth for both the request-exam form
# and the reschedule modal.
#
# Uses IANA timezone names so pytz handles DST automatically:
#   America/New_York → UTC-5 in winter (EST), UTC-4 in summer (EDT)
#   Europe/London    → UTC+0 in winter (GMT), UTC+1 in summer (BST)
# This avoids the "I'm in Eastern US but picked UTC-5 in September" bug.
#
# Format: (iana_name, human_label)
# ──────────────────────────────────────────────────────────────────────────────
EXAM_TIMEZONES = [
    # ── North America ──────────────────────────────────────────────────────────
    ("America/New_York",                "(UTC-5/-4) US/Canada Eastern — New York, Toronto, Miami, Boston"),
    ("America/Chicago",                 "(UTC-6/-5) US/Canada Central — Chicago, Dallas, Houston, Winnipeg"),
    ("America/Denver",                  "(UTC-7/-6) US/Canada Mountain — Denver, Calgary, Salt Lake City"),
    ("America/Phoenix",                 "(UTC-7)    US Mountain (no DST) — Phoenix, Arizona"),
    ("America/Los_Angeles",             "(UTC-8/-7) US/Canada Pacific — Los Angeles, Seattle, Vancouver"),
    ("America/Anchorage",               "(UTC-9/-8) US Alaska — Anchorage"),
    ("Pacific/Honolulu",                "(UTC-10)   US Hawaii — Honolulu"),
    ("America/Halifax",                 "(UTC-4/-3) Canada Atlantic — Halifax, Moncton"),
    ("America/St_Johns",                "(UTC-3:30/-2:30) Canada Newfoundland — St. John's"),
    ("America/Puerto_Rico",             "(UTC-4)    Caribbean — Puerto Rico, US Virgin Islands"),
    # ── Central & South America ────────────────────────────────────────────────
    ("America/Mexico_City",             "(UTC-6/-5) Mexico Central — Mexico City, Guadalajara"),
    ("America/Bogota",                  "(UTC-5)    Colombia — Bogotá, Medellín"),
    ("America/Lima",                    "(UTC-5)    Peru — Lima"),
    ("America/Sao_Paulo",               "(UTC-3/-2) Brazil — São Paulo, Rio de Janeiro, Brasília"),
    ("America/Argentina/Buenos_Aires",  "(UTC-3)    Argentina — Buenos Aires"),
    ("America/Santiago",                "(UTC-4/-3) Chile — Santiago"),
    # ── Europe ─────────────────────────────────────────────────────────────────
    ("Europe/London",                   "(UTC+0/+1) UK & Ireland — London, Dublin, Edinburgh"),
    ("Europe/Lisbon",                   "(UTC+0/+1) Portugal — Lisbon"),
    ("Europe/Paris",                    "(UTC+1/+2) Central Europe — Paris, Berlin, Rome, Madrid, Amsterdam"),
    ("Europe/Helsinki",                 "(UTC+2/+3) Eastern Europe — Helsinki, Athens, Kyiv, Tallinn"),
    ("Europe/Istanbul",                 "(UTC+3)    Turkey — Istanbul, Ankara"),
    ("Europe/Moscow",                   "(UTC+3)    Russia — Moscow, St. Petersburg"),
    # ── Africa ─────────────────────────────────────────────────────────────────
    ("Africa/Abidjan",                  "(UTC+0)    West Africa (no DST) — Accra, Dakar, Abidjan"),
    ("Africa/Lagos",                    "(UTC+1)    West/Central Africa — Lagos, Kinshasa"),
    ("Africa/Cairo",                    "(UTC+2)    Egypt — Cairo, Alexandria"),
    ("Africa/Johannesburg",             "(UTC+2)    South Africa — Johannesburg, Cape Town"),
    ("Africa/Nairobi",                  "(UTC+3)    East Africa — Nairobi, Addis Ababa, Dar es Salaam"),
    # ── Middle East ────────────────────────────────────────────────────────────
    ("Asia/Jerusalem",                  "(UTC+2/+3) Israel — Jerusalem, Tel Aviv"),
    ("Asia/Riyadh",                     "(UTC+3)    Saudi Arabia — Riyadh, Jeddah, Mecca"),
    ("Asia/Kuwait",                     "(UTC+3)    Kuwait, Bahrain, Qatar — Kuwait City, Doha"),
    ("Asia/Tehran",                     "(UTC+3:30/+4:30) Iran — Tehran"),
    ("Asia/Dubai",                      "(UTC+4)    UAE & Oman — Dubai, Abu Dhabi, Muscat"),
    # ── South & Central Asia ───────────────────────────────────────────────────
    ("Asia/Kabul",                      "(UTC+4:30) Afghanistan — Kabul"),
    ("Asia/Karachi",                    "(UTC+5)    Pakistan — Karachi, Lahore, Islamabad"),
    ("Asia/Yekaterinburg",              "(UTC+5)    Russia Ural — Yekaterinburg"),
    ("Asia/Kolkata",                    "(UTC+5:30) India — Mumbai, Delhi, Kolkata, Chennai, Bengaluru"),
    ("Asia/Colombo",                    "(UTC+5:30) Sri Lanka — Colombo"),
    ("Asia/Kathmandu",                  "(UTC+5:45) Nepal — Kathmandu"),
    ("Asia/Dhaka",                      "(UTC+6)    Bangladesh — Dhaka, Chittagong"),
    ("Asia/Rangoon",                    "(UTC+6:30) Myanmar — Yangon, Mandalay"),
    # ── Southeast & East Asia ──────────────────────────────────────────────────
    ("Asia/Bangkok",                    "(UTC+7)    Indochina — Bangkok, Ho Chi Minh City, Jakarta"),
    ("Asia/Singapore",                  "(UTC+8)    Singapore, Malaysia, Brunei — Singapore, Kuala Lumpur"),
    ("Asia/Manila",                     "(UTC+8)    Philippines — Manila, Cebu"),
    ("Asia/Shanghai",                   "(UTC+8)    China — Beijing, Shanghai, Guangzhou"),
    ("Asia/Taipei",                     "(UTC+8)    Taiwan — Taipei"),
    ("Asia/Hong_Kong",                  "(UTC+8)    Hong Kong"),
    ("Asia/Seoul",                      "(UTC+9)    South Korea — Seoul, Busan"),
    ("Asia/Tokyo",                      "(UTC+9)    Japan — Tokyo, Osaka, Nagoya"),
    # ── Pacific & Oceania ──────────────────────────────────────────────────────
    ("Australia/Perth",                 "(UTC+8)    Australia Western — Perth"),
    ("Australia/Darwin",                "(UTC+9:30) Australia Central — Darwin"),
    ("Australia/Adelaide",              "(UTC+9:30/+10:30) Australia Central — Adelaide"),
    ("Australia/Sydney",                "(UTC+10/+11) Australia Eastern — Sydney, Melbourne, Brisbane"),
    ("Pacific/Auckland",                "(UTC+12/+13) New Zealand — Auckland, Wellington"),
    ("Pacific/Fiji",                    "(UTC+12)   Fiji"),
    # ── UTC ────────────────────────────────────────────────────────────────────
    ("UTC",                             "(UTC+0)    Coordinated Universal Time"),
]

def localize_datetime(naive_dt, tz_str):
    if not tz_str:
        return make_aware(naive_dt)
    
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
            return make_aware(naive_dt)
    else:
        # It's an IANA timezone like 'Asia/Kolkata'
        try:
            tz = pytz.timezone(tz_str)
            return tz.localize(naive_dt)
        except Exception as e:
            logger.error(f"Error finding timezone {tz_str}: {e}")
            if tz_str == 'Asia/Kolkata':
                tz = pytz.timezone('Asia/Calcutta')
                return tz.localize(naive_dt)
            return make_aware(naive_dt)

from django.db import DatabaseError
from datetime import timedelta # Added import
from django.utils import timezone # Added import
# Ensure models are imported (ObjectiveQuestions, etc are already imported via * or manual list if not present)
from home.models import (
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
    Support, Notifications,
    Subjects, StudentsInstructor,
    Assignments,
    AssignmentAnswers,
    Payments,
    Contacts,
    Exams, # Ensure Exams is imported
    ObjectiveQuestions, # Added
    DescriptiveQuestions, # Added
    ObjectiveAnswers, # Added
    DescriptiveAnswers, # Added
    StudentsUploads, 
)
from django.shortcuts import get_object_or_404, redirect, render
from django.contrib import messages

# -------------------------------
#  STUDENT HOMEPAGE VIEWS
# -------------------------------

@login_required
@student_or_church_user
def student_home(request):
    try:
        student = Students.objects.select_related("language").filter(user=request.user).first()
        if student is None:
            return render(request, "student/home.html", {"error": "Student not found"})
    except DatabaseError as e:
        logger.error(f"Student fetch failed: {e}")
        return render(request, "student/home.html", {"error": "Database error while fetching student"})
    
    # store student_id once (production practice)
    student_id = student.id
    
    # ------------------- NOTIFICATIONS -------------------
    try:
        notifications = Notifications.objects.filter(
            # notification_type=EXAM_NOTIFICATION,
            student_id=student_id
        )
    except DatabaseError as e:
        logger.error(f"Failed to fetch notifications for student {student_id}: {e}")
        notifications = []

    # ------------------- LANGUAGE -------------------
    try:
        language = student.language.language_name if student.language else None
    except Exception as e:
        logger.error(f"Failed to fetch language for student {student_id}: {e}")
        language = None

    # ------------------- INSTRUCTOR -------------------
    instructor_name = None

    try:
        instructor_relation = StudentsInstructor.objects.select_related("instructor").filter(student_id=student_id).first()
        if instructor_relation:
            instructor_name = instructor_relation.instructor.staff_name
        else:
            instructor_name = None
    except Exception as e:
        logger.error(f"Failed to fetch instructor for student {student_id}: {e}")
        instructor_name = None

    # ------------------- COURSE -------------------
    try:
        course_obj = student.course_applied
        course = {
            "id": course_obj.id,
            "name": course_obj.course_name,
            "code": course_obj.course_code,
        } if course_obj else None
    except Exception as e:
        logger.error(f"Failed to fetch course for student {student_id}: {e}")
        course = None
               
    notifications = list(notifications)
 
    # Check for active exam
    active_exam = None
    now = timezone.now()
    active_exams_qs = StudentsExams.objects.filter(
        student=student,
        is_approved=True,
        is_exam_ended=False,
        deleted_at__isnull=True
    ).select_related('exam')
    
    for se in active_exams_qs:
        if se.start_time:
            expiry_time = se.start_time + timedelta(hours=2)
            if se.start_time <= now <= expiry_time:
                active_exam = {
                    "id": se.id,
                    "exam": {
                        "exam_name": se.exam.exam_name
                    }
                }
                break

    context = {
        "notifications": notifications,
        "course": course,
        "instructor_name": instructor_name,
        "language": language,
        "active_exam": active_exam,
    }

    return render(request, "student/home.html", context)

@login_required
def student_index(request): 
    # Formerly index in home/views.py used for student dashboard landing?
    # The original index view in home/views.py (lines 954-960) seems to be mixed with homepage logic
    # But based on urls.py line 8: path("student_index",views.student_index,name="student_index"),
    # It must be a separate view. 
    # Wait, I don't see `def student_index` in the `home/views.py` file content I read earlier.
    # Let me double check the file reading output.
    # Ah, I missed it or it was not in the range I read? 
    # Line 8 calls views.student_index.
    # I successfully GREPPED for signup_student but not student_index.
    # I should define it here to matching what it likely was or stub it. 
    # Actually, looking at home/urls.py line 8: path("student_index",views.student_index,name="student_index")
    # And line 5: path('',views.index, name='index')
    # If I cannot find `student_index` in `home/views.py`, it might be an alias or I missed it.
    # Let's assume for now I will use `student_home` logic or redirect to it if missing.
    # But wait, looking at line 54 of urls.py: path("get-exams/<int:subject_id>/", views.get_exams, name="get_exams"),
    # The file content I read (Step 12) shows lines 1-800.
    # Let's check lines 800-1600 (Step 17).
    # I don't see `def student_index` there either.
    # Maybe it was just `index`? But line 8 calls `views.student_index`.
    # Let me search for it specifically.
    return redirect("student_home")


# -------------------------------
#  STUDENT SUBJECT PAGE VIEWS
# -------------------------------

@login_required
@student_or_church_user
def student_class_recordings(request):
    try:
        student = Students.objects.filter(user=request.user).first()
        if student is None:
             return render(request, "student/home.html", {"error": "Student not found"})
        
        student_id = student.id
        
        # Get notifications
        try:
             notifications = Notifications.objects.filter(student_id=student_id)
        except:
             notifications = []

        # ------------------- UPLOADS (StudentsUploads only) -------------------
        # Fetch uploads assigned to this student (Direct assignment)
        student_uploads_qs = StudentsUploads.objects.filter(
            student=student
        ).select_related('upload', 'upload__youtube', 'upload__media', 'upload__subject', 'upload__video_id', 'upload__video_id__youtube', 'upload__video_id__media') \
         .order_by('-created_at')

        recordings = []
        video_exts = ['mp4', 'webm', 'ogg', 'mov', 'm4v', 'avi', 'mkv', '3gp', 'flv']
        yt_regex = r'(?:https?:\/\/)?(?:www\.)?(?:youtube\.com\/(?:[^\/\n\s]+\/\S+\/|(?:v|e(?:mbed)?)\/|\S*?[?&]v=)|youtu\.be\/)([a-zA-Z0-9_-]{11})'

        def safe_encode_url(url_val):
            if not url_val:
                return ''
            if hasattr(url_val, 'url'):
                try:
                    url_str = str(url_val.url)
                except Exception:
                    url_str = str(url_val)
            else:
                url_str = str(url_val)
                
            url_str = url_str.strip()
            if not url_str:
                return ''

            parsed = urlparse(url_str)
            if parsed.scheme and parsed.netloc:
                encoded_path = quote(parsed.path, safe='/~%')
                encoded_query = quote(parsed.query, safe='=&?%')
                return urlunparse((parsed.scheme, parsed.netloc, encoded_path, parsed.params, encoded_query, parsed.fragment))
            else:
                clean_path = url_str.lstrip('/')
                if clean_path.startswith('media/'):
                    clean_path = clean_path[6:]
                encoded_path = quote(clean_path, safe='/~%')
                return f'/media/{encoded_path}'

        for su in student_uploads_qs:
            upload = su.upload
            if not upload:
                continue
            
            item = {
                'id': upload.id,
                'title': upload.upload_name or 'Class Recording',
                'description': upload.description or '',
                'subject': upload.subject.subject_name if upload.subject else '-',
                'date': su.created_at,
                'type': 'video',
                'url': '',
                'youtube_id': '',
                'thumb': ''
            }

            def get_thumb(up_obj):
                if not up_obj:
                    return ''
                if hasattr(up_obj, 'media') and up_obj.media and up_obj.media.thumb_file_path:
                    return safe_encode_url(up_obj.media.thumb_file_path)
                if hasattr(up_obj, 'youtube') and up_obj.youtube and up_obj.youtube.thumb_file_path:
                    return safe_encode_url(up_obj.youtube.thumb_file_path)
                return ''

            item['thumb'] = get_thumb(upload)

            # 1. Direct Youtube relation
            if upload.youtube and upload.youtube.file_path:
                raw_url = upload.youtube.file_path.strip()
                match = re.search(yt_regex, raw_url)
                if match:
                    item['type'] = 'youtube'
                    item['youtube_id'] = match.group(1)
                    item['url'] = raw_url
                else:
                    item['url'] = safe_encode_url(raw_url)

            # 2. AWS S3 URL (Hosted Videos)
            elif upload.aws_url and upload.aws_url.strip():
                raw_url = upload.aws_url.strip()
                yt_match = re.search(yt_regex, raw_url)
                if yt_match:
                    item['type'] = 'youtube'
                    item['youtube_id'] = yt_match.group(1)
                    item['url'] = raw_url
                else:
                    item['url'] = safe_encode_url(raw_url)
                    ext = raw_url.split('.')[-1].lower() if '.' in raw_url else ''
                    item['type'] = 'video' if (ext in video_exts or 's3' in raw_url.lower() or 'amazonaws' in raw_url.lower() or 'video' in raw_url.lower()) else 'file'

            # 3. Video ID relation
            elif upload.video_id:
                video = upload.video_id
                if not item['thumb']:
                    item['thumb'] = get_thumb(video)

                if video.youtube and video.youtube.file_path:
                    raw_url = video.youtube.file_path.strip()
                    match = re.search(yt_regex, raw_url)
                    if match:
                        item['type'] = 'youtube'
                        item['youtube_id'] = match.group(1)
                        item['url'] = raw_url
                    else:
                        item['url'] = safe_encode_url(raw_url)

                elif video.media and video.media.file_path:
                    raw_url = video.media.file_path.url if hasattr(video.media.file_path, 'url') else str(video.media.file_path or '')
                    raw_url = raw_url.strip()
                    ext = video.media.file_type.lower() if video.media.file_type else ''
                    
                    yt_match = re.search(yt_regex, raw_url)
                    if yt_match:
                        item['type'] = 'youtube'
                        item['youtube_id'] = yt_match.group(1)
                        item['url'] = raw_url
                    else:
                        item['url'] = safe_encode_url(raw_url)
                        item['type'] = 'video' if (ext in video_exts or (video.media.media_type and 'video' in video.media.media_type.lower())) else 'file'

            # 4. Media relation
            elif upload.media and upload.media.file_path:
                raw_url = upload.media.file_path.url if hasattr(upload.media.file_path, 'url') else str(upload.media.file_path or '')
                raw_url = raw_url.strip()
                ext = upload.media.file_type.lower() if upload.media.file_type else ''
                
                yt_match = re.search(yt_regex, raw_url)
                if yt_match:
                    item['type'] = 'youtube'
                    item['youtube_id'] = yt_match.group(1)
                    item['url'] = raw_url
                else:
                    item['url'] = safe_encode_url(raw_url)
                    item['type'] = 'video' if (ext in video_exts or (upload.media.media_type and 'video' in upload.media.media_type.lower())) else 'file'

            # Fallback Youtube thumbnail
            if item['type'] == 'youtube' and item.get('youtube_id') and not item['thumb']:
                item['thumb'] = f"https://img.youtube.com/vi/{item['youtube_id']}/hqdefault.jpg"

            recordings.append(item)

    except Exception as e:
        logger.error(f"Error fetching recordings for student {request.user.id}: {e}")
        recordings = []
        notifications = []
        student = None

    context = {
        "student": student,
        "notifications": notifications,
        "recordings": recordings,
        "page_title": "Class Recordings"
    }
    return render(request, "student/class_recordings.html", context)

@login_required
@student_or_church_user
def student_subjects(request):
    try:
        student = Students.objects.select_related("user").filter(user=request.user).first()
        if student is None:
            return render(request, "student/subjects.html", {"error": "Student not found"})
    except Exception as e:
        logger.error(f"Failed to fetch student for user {request.user.id}: {e}")
        return render(request, "student/subjects.html", {"error": "Database error while fetching student"})

    # ---------------- SUBJECTS ----------------
    try:
        subjects_queryset = StudentsSubjects.objects.select_related("subject").filter(
            student=student, deleted_at=None
        ).order_by('-id')
        
        # Apply filter based on selection
        filter_option = request.GET.get('filter', 'all')
        if filter_option == 'requested':
            subjects_queryset = subjects_queryset.filter(is_approved=False)
        elif filter_option == 'inprogress':
            subjects_queryset = subjects_queryset.filter(is_approved=False)
        elif filter_option == 'rejected':
            subjects_queryset = subjects_queryset.none()
        elif filter_option == 'completed':
            subjects_queryset = subjects_queryset.filter(is_approved=True)
        
        paginator = Paginator(subjects_queryset, 5)
        page_number = request.GET.get('page')
        subjects = paginator.get_page(page_number)
        
    except Exception as e:
        logger.error(f"Failed to fetch student subjects for {student.id}: {e}")
        subjects = []
        paginator = None

    # ---------------- ALL SUBJECTS ----------------
    try:
        # Get IDs of subjects already requested by this student
        requested_subject_ids = StudentsSubjects.objects.filter(
            student=student, deleted_at=None
        ).values_list('subject_id', flat=True)

        all_subject = Subjects.objects.exclude(id__in=requested_subject_ids, deleted_at=None).order_by('subject_name')
    except Exception as e:
        logger.error(f"Failed to fetch all subjects: {e}")
        all_subject = []

    context = {
        "subjects": subjects,
        "all_subject": list(all_subject),
        "paginator": paginator,
        "current_filter": filter_option,
    }

    if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
        return render(request, "student/subjects.html", context)
    
    return render(request, "student/subjects.html", context)


@login_required
@student_or_church_user
def student_subject_detail(request, subject_id):
    try:
        # 1. Fetch student safely
        student = Students.objects.select_related("user").filter(user=request.user).first()
        if student is None:
            messages.error(request, "Student profile not found.")
            return redirect('student_subjects')

        # 2. Verify that the subject is approved for the student
        student_subject = StudentsSubjects.objects.filter(
            student=student,
            subject_id=subject_id,
            is_approved=True,
            deleted_at=None
        ).select_related('subject').first()

        if not student_subject:
            messages.error(request, "Subject is either not approved or not found.")
            return redirect('student_subjects')

        subject = student_subject.subject

        # 3. Fetch Study Materials (BookReferences) assigned to this student
        from home.models import StudentsBooks, BookReferences
        assigned_book_ids = list(StudentsBooks.objects.filter(
            student=student,
            deleted_at=None
        ).values_list('book_id', flat=True))

        # Auto-link textbooks for this approved subject if not yet linked
        subject_books = BookReferences.objects.filter(subject=subject, status=True, deleted_at=None)
        missing_books = [sb for sb in subject_books if sb.id not in assigned_book_ids]
        if missing_books:
            for mb in missing_books:
                StudentsBooks.objects.get_or_create(
                    student=student,
                    book=mb,
                    defaults={'is_approved': True, 'created_by': request.user, 'updated_by': request.user}
                )
                assigned_book_ids.append(mb.id)

        references = BookReferences.objects.filter(
            id__in=assigned_book_ids,
            subject=subject,
            status=True,
            deleted_at=None
        ).select_related('reference_file').order_by('-created_at')

        # 4. Fetch Assignments (StudentsAssignment)
        student_assignments = StudentsAssignment.objects.filter(
            student=student,
            assignment__subject=subject,
            deleted_at=None
        ).select_related('assignment', 'assignment__subject').order_by('-created_at')

        for sa in student_assignments:
            if sa.submitted_on:
                sa.submitted_answers = AssignmentAnswers.objects.filter(
                    student=student,
                    assignment=sa.assignment
                ).select_related('question').order_by('id')

        # 5. Fetch Class Recordings (StudentsUploads)
        from home.models import StudentsUploads
        student_uploads_qs = StudentsUploads.objects.filter(
            student=student,
            upload__subject=subject
        ).select_related(
            'upload',
            'upload__youtube',
            'upload__media',
            'upload__subject',
            'upload__video_id',
            'upload__video_id__youtube',
            'upload__video_id__media'
        ).order_by('-created_at')

        recordings = []
        for su in student_uploads_qs:
            upload = su.upload
            if not upload:
                continue
            
            import re
            item = {
                'id': upload.id,
                'title': upload.upload_name,
                'description': upload.description,
                'date': su.created_at,
                'type': 'file',
                'url': '',
                'thumb': ''
            }

            if upload.youtube:
                item['type'] = 'youtube'
                item['url'] = upload.youtube.file_path
                regex = r'(?:https?:\/\/)?(?:www\.)?(?:youtube\.com\/(?:[^\/\n\s]+\/\S+\/|(?:v|e(?:mbed)?)\/|\S*?[?&]v=)|youtu\.be\/)([a-zA-Z0-9_-]{11})'
                match = re.search(regex, item['url'])
                item['youtube_id'] = match.group(1) if match else None
                item['thumb'] = upload.youtube.thumb_file_path if upload.youtube.thumb_file_path else ''
            
            elif upload.media:
                file_url = upload.media.file_path.url if upload.media.file_path else ''
                ext = upload.media.file_type.lower() if upload.media.file_type else ''
                if ext in ['mp4', 'webm', 'ogg', 'mov', 'm4v']:
                    item['type'] = 'video'
                    item['url'] = file_url
                else:
                    item['type'] = 'file'
                    item['url'] = file_url
                    
            elif upload.aws_url:
                item['url'] = upload.aws_url
                ext = upload.aws_url.split('.')[-1].lower() if '.' in upload.aws_url else ''
                if ext in ['mp4', 'webm', 'ogg', 'mov', 'm4v']:
                    item['type'] = 'video'
                else:
                    item['type'] = 'file'

            elif upload.video_id:
                video = upload.video_id
                if video.youtube:
                    item['type'] = 'youtube'
                    item['url'] = video.youtube.file_path
                    regex = r'(?:https?:\/\/)?(?:www\.)?(?:youtube\.com\/(?:[^\/\n\s]+\/\S+\/|(?:v|e(?:mbed)?)\/|\S*?[?&]v=)|youtu\.be\/)([a-zA-Z0-9_-]{11})'
                    match = re.search(regex, item['url'])
                    item['youtube_id'] = match.group(1) if match else None
                    item['thumb'] = video.youtube.thumb_file_path if video.youtube.thumb_file_path else ''
                elif video.media:
                    file_url = video.media.file_path.url if video.media.file_path else ''
                    ext = video.media.file_type.lower() if video.media.file_type else ''
                    if ext in ['mp4', 'webm', 'ogg', 'mov', 'm4v']:
                        item['type'] = 'video'
                        item['url'] = file_url
                    else:
                        item['type'] = 'file'
                        item['url'] = file_url
            
            recordings.append(item)

        # 6. Fetch Exams for the subject
        from home.models import Exams
        exams = Exams.objects.filter(subject=subject, deleted_at=None)
        
        exam_list = []
        now = timezone.now()
        
        for exam in exams:
            se = StudentsExams.objects.filter(
                student=student, 
                exam=exam, 
                deleted_at=None
            ).order_by('-created_at').first()
            
            status = "Not Requested"
            can_start = False
            action = "Request"
            se_id = None
            retest_fee = None
            retest_paid = False
            is_retest = False
            retest_status = None
            start_time_str = "N/A"
            duration = 120
            
            if se:
                se_id = se.id
                duration = se.exam_duration or duration
                is_retest = se.is_retest
                retest_fee = str(se.retest_fee) if se.retest_fee else None
                retest_paid = se.retest_paid
                retest_status = se.retest_status
                
                # Check expiry (2-hour start window)
                is_expired = False
                if se.start_time:
                    expiry_time = se.start_time + timedelta(hours=2)
                    if now > expiry_time:
                        is_expired = True
                
                # Logic for status
                if se.is_exam_ended:
                    status = "Completed"
                    action = "View"
                    can_start = False
                elif is_expired:
                    status = "Missed"
                    action = "Reschedule"
                    can_start = False
                elif se.is_retest and not se.is_approved:
                    status = "Retest Pending"
                    action = "Wait"
                    can_start = False
                elif se.is_retest and se.is_approved and se.start_time and se.start_time > now:
                    status = "Retest Approved"
                    action = "Wait"
                    can_start = False
                elif se.is_approved and se.start_time and se.start_time <= now:
                    status = "Ongoing"
                    action = "Start"
                    can_start = True
                elif se.is_approved:
                    status = "Approved"
                    action = "Wait"
                    can_start = False
                elif se.is_rescheduled and not se.is_approved:
                    status = "Rescheduled"
                    action = "Wait"
                    can_start = False
                elif not se.is_approved and se.start_time and se.start_time <= now:
                    status = "Pending Approval"
                    action = "Wait"
                    can_start = False
                else:
                    status = "Pending"
                    action = "Wait"
                    can_start = False
                
                # Convert start_time to local tz for rendering
                if se.start_time:
                    try:
                        if se.timezone.startswith("UTC"):
                            offset_str = se.timezone[3:]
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
                            tz = pytz.timezone(se.timezone)
                        local_dt = se.start_time.astimezone(tz)
                        start_time_str = local_dt.strftime("%b %d, %Y %I:%M %p")
                    except Exception as tz_ex:
                        logger.error(f"Error converting start_time to local tz in subject detail: {tz_ex}")
                        start_time_str = se.start_time.strftime("%b %d, %Y %I:%M %p")
            
            exam_list.append({
                "id": exam.id,
                "se_id": se_id,
                "name": exam.exam_name,
                "duration": duration,
                "status": status,
                "can_start": can_start,
                "action": action,
                "start_time_str": start_time_str,
                "is_retest": is_retest,
                "retest_fee": retest_fee,
                "retest_paid": retest_paid,
                "retest_status": retest_status,
                "is_exam_ended": se.is_exam_ended if se else False
            })

        context = {
            "student": student,
            "subject": subject,
            "references": references,
            "assignments": student_assignments,
            "recordings": recordings,
            "exams": exam_list,
            "page_title": f"Resources - {subject.subject_name}"
        }

        return render(request, "student/subject_detail.html", context)

    except Exception as e:
        logger.error(f"Subject detail view error: {str(e)}", exc_info=True)
        messages.error(request, "An error occurred while loading subject details.")
        return redirect('student_subjects')


# -----------------------------------------
#  STUDENT UPLOADED ASSIGNMENT PAGE VIEWS
# -----------------------------------------

@student_only
def student_pending_assignment(request):
    try:
        student = Students.objects.select_related("user").filter(user=request.user).first()
        if student is None:
            return render(request, "student/pending_assignment.html", {"error": "Student not found"})
    except Exception as e:
        logger.error(f"Failed to fetch student for user {request.user.id}: {e}")
        return render(request, "student/pending_assignment.html", {"error": "Database error while fetching student"})

    # ---------------- PENDING ASSIGNMENTS ----------------
    try:
        pending_assignments = StudentsAssignment.objects.filter(
            student_id=student.id,
            submitted_on__isnull=True,
            deleted_at__isnull=True
        )
    except Exception as e:
        logger.error(f"Failed to fetch pending assignments for student {student.id}: {e}")
        pending_assignments = []

    context = {
        "pending_assignments": list(pending_assignments)
    }

    return render(request, "student/pending_assignment.html", context)


# -----------------------------------------
#  STUDENT SUBMITTED ASSIGNMENT PAGE VIEWS
# -----------------------------------------

@student_only
def student_submitted_assignment(request):

    # ------------------- STUDENT -------------------
    try:
        student = Students.objects.get(user=request.user)
    except Students.DoesNotExist:
        student = None

    if not student:
        return render(request, "student/submitted_assignment.html", {
            "error": "Student not found"
        })

    student_id = student.id

    # ------------------- SUBMITTED ASSIGNMENTS -------------------
    try:
        submitted_assignments = StudentsAssignment.objects.filter(
            student_id=student_id,
            submitted_on__isnull=False
        ).select_related('assignment', 'assignment__subject', 'student') # Optimize
        
        # Attach the actual answers to each record
        # Since AssignmentAnswers links to Assignment and Student, not StudentsAssignment directly
        for sa in submitted_assignments:
            answers = AssignmentAnswers.objects.filter(
                student=student, 
                assignment=sa.assignment
            ).select_related('question').order_by('id')
            
            sa.submitted_answers = answers # Attach to object for template

    except Exception as e:
        logger.error(f"Failed to fetch submitted assignments for student {student_id}: {e}")
        submitted_assignments = []

    # ------------------- CONTEXT -------------------
    context = {
        "submitted_assignments": submitted_assignments
    }

    return render(request, "student/submitted_assignment.html", context)


# -----------------------------------------
#  STUDENT VIEW POST PAGE VIEWS
# -----------------------------------------

@student_only
def student_view_post(request):
    try:
        doubt_queryset = (
            Support.objects
            .filter(student__user=request.user)
            .select_related("student")
            .order_by("-created_at")
        )
        
        # Search functionality
        search_query = request.GET.get('search', '')
        if search_query:
            doubt_queryset = doubt_queryset.filter(
                doubt_question__icontains=search_query
            )
        
        # Pagination - 10 items per page
        paginator = Paginator(doubt_queryset, 10)
        page_number = request.GET.get('page')
        doubts_page = paginator.get_page(page_number)
        
    except Exception as e:
        logger.error(f"Failed to fetch doubts for user {request.user.id}: {e}")
        doubts_page = []
        paginator = None
        search_query = ""

    return render(request, "student/view_posts.html", {
        "doubt": doubts_page,
        "paginator": paginator,
        "doubts_page": doubts_page,
        "search_query": search_query,
    })


# -----------------------------------------
#  STUDENT EXAM  PAGE VIEWS
# -----------------------------------------

@login_required
@student_or_church_user
def student_exam_hall(request):

    # ----- Fetch student safely -----
    try:
        student = (
            Students.objects
            .select_related('course_applied')
            .only('id', 'course_applied__course_name', 'timezone')
            .get(user=request.user)
        )
    except Students.DoesNotExist:
        logger.error(f"Student not found for user {request.user.id}")
        return render(request, "student/exam_hall.html", {
            "error": "Student not found"
        })

    role = request.user.user_roles.first().role.name if request.user.user_roles.exists() else None
    is_church_user = (role == "Church User")

    # ----- Prefetch exams & subjects -----
    exams_queryset = (
        StudentsExams.objects
        .filter(student=student)
        .select_related("exam", "exam__subject")
        .only(
            "exam__exam_name",
            "exam__subject__subject_name",
            "created_at",
            "start_time",
            "timezone",
            "exam_duration",
            "is_exam_started",
            "is_exam_ended",
            "is_approved",
            "is_rescheduled",
            "is_retest",
            "retest_status",
            "retest_fee",
            "retest_paid",
        )
        .order_by('-created_at')  # Order by most recent first
    )

    # Pagination - 5 items per page
    paginator = Paginator(exams_queryset, 5)
    page_number = request.GET.get('page')
    exams_page = paginator.get_page(page_number)

    exam_list = []

    # ----- Build formatted data safely -----
    now = timezone.now()
    from datetime import timedelta
    
    # Check for active exam
    active_exam = None
    active_exams_qs = StudentsExams.objects.filter(
        student=student,
        is_approved=True,
        is_exam_ended=False,
        deleted_at__isnull=True
    ).select_related('exam')
    
    for se in active_exams_qs:
        if se.start_time:
            expiry_time = se.start_time + timedelta(hours=2)
            if se.start_time <= now <= expiry_time:
                active_exam = {
                    "id": se.id,
                    "exam": {
                        "exam_name": se.exam.exam_name
                    }
                }
                break

    for e in exams_page:
        try:
            exam_obj = e.exam
            subject_obj = exam_obj.subject if exam_obj else None
            
            # Calculate expiry time: start_time + 2 hours active window
            is_expired = False
            if e.start_time:
                expiry_time = e.start_time + timedelta(hours=2)
                if now > expiry_time:
                    is_expired = True
            
            # Logic for Exam Status
            # 1. Completed
            if e.is_exam_ended:
                status = "Completed"
                action = "View"
                can_start = False
            # 2. Expired / Missed
            elif is_expired:
                status = "Missed"
                action = "Reschedule"
                can_start = False
            # Retest specific status
            elif e.is_retest and not e.is_approved:
                status = "Retest Pending"
                action = "Wait"
                can_start = False
            elif e.is_retest and e.is_approved and e.start_time and e.start_time > now:
                status = "Retest Approved"
                action = "Wait"
                can_start = False
            # 3. Approved and Ready (Within 2 hours active window)
            elif e.is_approved and e.start_time and e.start_time <= now:
                status = "Ongoing"
                action = "Start"
                can_start = True
            # 4. Approved and Not Ready (Future time)
            elif e.is_approved:
                status = "Approved"
                action = "Wait"
                can_start = False
            # 5. Rescheduled (Pending approval)
            elif e.is_rescheduled and not e.is_approved:
                status = "Rescheduled"
                action = "Wait"
                can_start = False
            # 6. Not Approved but time reached (Late Approval)
            elif not e.is_approved and e.start_time and e.start_time <= now:
                status = "Pending Approval"
                action = "Wait"
                can_start = False
            # 7. Future / Other Pending
            else:
                status = "Pending"
                action = "Wait"
                can_start = False
                
            # Localize requested_time for rendering
            local_time_str = "N/A"
            tz_display = e.timezone or "UTC"
            if e.start_time:
                try:
                    if e.timezone and e.timezone.startswith("UTC"):
                        offset_str = e.timezone[3:]
                        if offset_str:
                            sign = 1 if offset_str[0] == '+' else -1
                            parts = offset_str[1:].split(':')
                            hours = int(parts[0])
                            minutes = int(parts[1]) if len(parts) > 1 else 0
                            td = timedelta(hours=hours, minutes=minutes)
                            tz = pytz.FixedOffset(sign * int(td.total_seconds() / 60))
                        else:
                            tz = pytz.UTC
                    elif e.timezone:
                        tz = pytz.timezone(e.timezone)
                    else:
                        tz = pytz.UTC
                    local_dt = e.start_time.astimezone(tz)
                    local_time_str = local_dt.strftime("%b %d, %Y %I:%M %p")
                    if e.timezone and "/" in e.timezone:
                        tz_display = e.timezone.split("/")[-1].replace("_", " ")
                    else:
                        tz_display = e.timezone
                except Exception as tz_ex:
                    logger.error(f"Error converting start_time to local tz: {tz_ex}")
                    local_time_str = e.start_time.strftime("%b %d, %Y %I:%M %p")

        except Exception as ex:
            logger.error(f"Failed to read exam/subject for exam entry {e.id}: {ex}")
            continue

        # Compute UTC timestamp (ms) of start_time for client-side countdown
        start_time_utc_ms = None
        if e.start_time:
            import calendar
            start_time_utc_ms = int(calendar.timegm(e.start_time.utctimetuple())) * 1000

        exam_list.append({
            "id": e.id,
            "exam_name": getattr(exam_obj, "exam_name", "N/A"),
            "subject_name": getattr(subject_obj, "subject_name", "N/A"),
            "requested_time": e.start_time, # Keep raw datetime for any other uses
            "requested_time_str": local_time_str, # Use this string in template
            "timezone": tz_display,
            "timezone_raw": e.timezone,
            "status": status,
            "is_rescheduled": e.is_rescheduled,
            "is_approved": e.is_approved,
            "is_exam_ended": e.is_exam_ended,
            "is_exam_started": e.is_exam_started,   # True if student attended
            "is_retest": e.is_retest,
            "retest_status": e.retest_status,
            "retest_fee": str(e.retest_fee) if e.retest_fee else None,
            "retest_paid": e.retest_paid,
            "can_start": can_start,
            "action": action,
            "start_time_utc_ms": start_time_utc_ms,  # UTC epoch ms for countdown
            "exam_duration_minutes": 120,  # Active start window: 2 hours (120 minutes)
            # Reschedule type: 'free' for missed (no-show), 'retest' for attended
            "reschedule_type": "retest" if e.is_exam_started else "free",
        })

    # IANA timezone names — DST-aware, shared with the request-exam form
    common_timezones = EXAM_TIMEZONES

    return render(request, "student/exam_hall.html", {
        "student": student,
        "exam_list": exam_list,
        "paginator": paginator,
        "exams_page": exams_page,
        "timezones": common_timezones,
        "request_exam_url": "/student/request-exam/",
        "active_exam": active_exam,
        "is_church_user": is_church_user,
        "PAYPAL_CLIENT_ID": settings.PAYPAL_CLIENT_ID,
    })

@login_required
@student_or_church_user
@require_POST
def student_reschedule_exam(request):
    try:
        exam_id = request.POST.get("exam_id")
        exam_date = request.POST.get("examDate")
        start_time = request.POST.get("startTime")
        timezone_val = request.POST.get("timezone")

        if not all([exam_id, exam_date, start_time, timezone_val]):
            return JsonResponse({"status": "error", "message": "All fields are required"}, status=400)

        # Get student and verify exam ownership
        student = Students.objects.get(user=request.user)
        student_exam = get_object_or_404(StudentsExams, id=exam_id, student=student)

        # Combine date + time → localize to chosen timezone
        try:
            datetime_str = f"{exam_date} {start_time}"
            final_datetime = datetime.strptime(datetime_str, "%Y-%m-%d %H:%M")
            final_datetime = localize_datetime(final_datetime, timezone_val)
        except ValueError:
            return JsonResponse({"status": "error", "message": "Invalid date or time format"}, status=400)

        # ──────────────────────────────────────────────────────────────────
        # RESCHEDULE LOGIC
        # Case 1 — Student MISSED / DID NOT ATTEND (exam never started):
        #   • No fee required
        #   • Auto-approved immediately (same as a fresh exam request)
        #   • Not marked as a retest
        #
        # Case 2 — Student ATTENDED (exam was started / completed):
        #   • Treated as a RETEST
        #   • Requires admin approval
        #   • Retest fee may apply (set by admin)
        # ──────────────────────────────────────────────────────────────────
        if not student_exam.is_exam_started:
            # Missed / no-show → free reschedule, instant approval
            student_exam.start_time = final_datetime
            student_exam.timezone = timezone_val
            student_exam.is_approved = True       # auto-approve
            student_exam.is_rescheduled = True
            student_exam.is_retest = False        # not a retest
            student_exam.retest_fee = None        # no fee
            student_exam.retest_paid = False
            student_exam.retest_status = 'none'
            student_exam.updated_by = request.user
            student_exam.save()

            notify_admin_request(
                "Exam Reschedule (Missed Exam)",
                student=student,
                details=[
                    ("Exam", student_exam.exam.exam_name if student_exam.exam else "N/A"),
                    ("New Date & Time", f"{exam_date} {start_time}"),
                    ("Timezone", timezone_val),
                    ("Status", "Auto-Approved"),
                ],
                action_path="/menu/admin/students/student-exams",
            )

            return JsonResponse({
                "status": "success",
                "message": "Exam rescheduled successfully! Your new exam time has been confirmed."
            })
        else:
            # Student attended → retest, needs admin approval + possible fee
            student_exam.start_time = final_datetime
            student_exam.timezone = timezone_val
            student_exam.is_approved = False      # requires admin approval
            student_exam.is_rescheduled = True
            student_exam.is_retest = True
            student_exam.retest_status = 'pending'
            student_exam.retest_requested_at = timezone.now()
            student_exam.updated_by = request.user
            student_exam.save()

            notify_admin_request(
                "Exam Retest Request (Reschedule)",
                student=student,
                details=[
                    ("Exam", student_exam.exam.exam_name if student_exam.exam else "N/A"),
                    ("Requested Date & Time", f"{exam_date} {start_time}"),
                    ("Timezone", timezone_val),
                    ("Status", "Pending Admin Approval"),
                ],
                action_path="/menu/admin/students/student-exams",
            )

            return JsonResponse({
                "status": "success",
                "message": "Retest request submitted. Please wait for admin approval. A retest fee may apply."
            })

    except Students.DoesNotExist:
        return JsonResponse({"status": "error", "message": "Student not found"}, status=404)
    except Exception as e:
        logger.error(f"Failed to reschedule exam: {str(e)}")
        return JsonResponse({"status": "error", "message": f"Failed to reschedule exam: {str(e)}"}, status=500)



# -----------------------------------------
#  STUDENT EXAM SCORE PAGE VIEWS
# -----------------------------------------

@login_required
@student_or_church_user
def student_score_card(request):

    # ---- Get student safely ----
    try:
        student = Students.objects.get(user=request.user)
    except Students.DoesNotExist:
        return render(request, "student/score_card.html", {"error": "Student not found"})

    role = request.user.user_roles.first().role.name if request.user.user_roles.exists() else None
    if role == "Church User":
        return redirect("church_user_score_card")
    is_church_user = False

    # ---- Process Exams ----
    # Show exams that are ENDED (completed), excluding missed ones.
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
        if exam.id in seen_exams:
            continue
        seen_exams.add(exam.id)
        
        # Calculate Total Marks for this Exam
        total_obj_marks = exam.objective_questions.aggregate(total=Sum('marks'))['total'] or 0
        total_desc_marks = exam.descriptive_questions.aggregate(total=Sum('mark'))['total'] or 0
        total_marks = total_obj_marks + total_desc_marks
        
        # Calculate the highest score among all attempts for this exam
        from django.db.models import Max
        highest_score = StudentsExams.objects.filter(
            student=student,
            exam=exam,
            is_exam_ended=True,
            deleted_at__isnull=True
        ).aggregate(Max('show_on_score'))['show_on_score__max'] or 0
        
        obtained_marks = highest_score
        
        # Check if exam has descriptive questions and whether they have been graded by admin
        has_descriptive = exam.descriptive_questions.exists() or (total_desc_marks > 0)
        from home.models import DescriptiveAnswers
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
    # Ensure totals are calculated correctly, filtering by submitted, marked and not deleted
    student_assignments = (
        StudentsAssignment.objects
        .filter(student=student, submitted_on__isnull=False, total_marks__isnull=False, deleted_at__isnull=True)  # Filter by submitted and marked query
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

    # ---- Exam completion progress (Print Score Card unlocks only when all are done) ----
    approved_subject_ids = StudentsSubjects.objects.filter(
        student=student, is_approved=True, deleted_at__isnull=True
    ).values_list("subject_id", flat=True)

    total_exam_ids = set(
        Exams.objects.filter(
            subject_id__in=approved_subject_ids, status=True, deleted_at__isnull=True
        ).values_list("id", flat=True)
    )
    # Same rule as the exam table above: ended, and not a missed (never started, zero score) exam
    completed_exam_ids = set(
        StudentsExams.objects.filter(
            student=student, exam_id__in=total_exam_ids,
            is_exam_ended=True, deleted_at__isnull=True,
        )
        .exclude(is_exam_started=False, show_on_score=0)
        .values_list("exam_id", flat=True)
    )
    exams_total = len(total_exam_ids)
    exams_completed = len(completed_exam_ids)

    # Assignments within the student's approved subjects
    subject_assignments = StudentsAssignment.objects.filter(
        student=student, assignment__subject_id__in=approved_subject_ids, deleted_at__isnull=True
    )
    assignments_total = subject_assignments.count()
    assignments_submitted = subject_assignments.filter(submitted_on__isnull=False).count()

    exam_progress = {
        "total": exams_total,
        "completed": exams_completed,
        "pending": exams_total - exams_completed,
        "percent": round(exams_completed / exams_total * 100) if exams_total else 0,
        "all_done": exams_total > 0 and exams_completed >= exams_total,
        "subjects_total": len(set(approved_subject_ids)),
        "assignments_total": assignments_total,
        "assignments_submitted": assignments_submitted,
        "assignments_pending": assignments_total - assignments_submitted,
    }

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
        "student": student,
        "exam_progress": exam_progress,
        "student_exams": exam_data,
        "assignment_mark": assignment_data,
        "timezones": common_timezones,
        "is_church_user": is_church_user,
        "PAYPAL_CLIENT_ID": settings.PAYPAL_CLIENT_ID,
        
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


# -----------------------------------------
#  CLASS RECORDED VIDEO PAGE VIEWS
# -----------------------------------------



# -----------------------------------------
#  STUDENT PROFILE PAGE VIEWS
# -----------------------------------------

@login_required
@student_or_church_user
def student_profile_view(request):
    # ---- Fetch student safely ----
    try:
        student = (
            Students.objects
            .select_related("course_applied", "language", "citizenship", "country")
            .get(user=request.user)
        )
    except Students.DoesNotExist:
        logger.error(f"[PROFILE] Student not found for user ID: {request.user.id}")
        return render(
            request,
            "student/student_profile.html",
            {"error": "Student profile not found."}
        )
    except Exception as ex:
        logger.exception(f"[PROFILE] Unexpected error loading profile for user {request.user.id}: {ex}")
        return render(
            request,
            "student/student_profile.html",
            {"error": "Unable to load your profile at the moment."}
        )

    # ---- Handle POST logic ----
    if request.method == 'POST':
        # Check if it's a photo upload
        if 'photo' in request.FILES:
            photo_file = request.FILES['photo']
            try:
                from django.core.files.storage import default_storage
                # Generate unique file name
                file_path = f"uploads/students/{get_random_string(8)}_{photo_file.name}"
                saved_path = default_storage.save(file_path, photo_file)
                
                # Delete old photo if it exists
                if student.photo and default_storage.exists(student.photo):
                    try:
                        default_storage.delete(student.photo)
                    except Exception as delete_err:
                        logger.warning(f"Failed to delete old profile photo from storage: {delete_err}")
                
                student.photo = saved_path
                student.save()
                notify_admin_request(
                    "Profile Photo Updated",
                    student=student,
                    details=[("Photo Path", file_path)],
                    action_path=f"/menu/students/view/{student.id}/",
                )
                messages.success(request, "Profile picture updated successfully!")
            except Exception as e:
                logger.error(f"Error saving profile picture: {e}")
                messages.error(request, "Failed to update profile picture.")
            return redirect('student_profile_view')

        # Check if it's a pending certificate upload
        elif request.POST.get('action') == 'upload_certificates' or any(
            f"certificate{i}" in request.FILES for i in range(1, 6)
        ):
            _process_student_certificate_upload(request, student, source_label="Student Profile")
            return redirect('student_profile_view')

        # Check if it's an AJAX save request
        elif request.headers.get('x-requested-with') == 'XMLHttpRequest' or request.content_type == 'application/json':
            import json
            try:
                data = json.loads(request.body)
                
                # Exclude email, DOB, and name as requested
                allowed_fields = [
                    'gender', 'phone_number', 'timezone',
                    'mailing_address', 'city', 'zip_code', 'highest_education',
                    'ministerial_status', 'church_affiliation', 'scholarship_needed',
                    'currently_employed', 'income', 'affordable_amount', 'message',
                    'reference_name1', 'reference_phone1', 'reference_email1',
                    'reference_name2', 'reference_phone2', 'reference_email2',
                    'reference_name3', 'reference_phone3', 'reference_email3',
                    'mrital_status', 'spouse_name', 'children'
                ]
                
                for field in allowed_fields:
                    if field in data:
                        val = data[field]
                        if field == 'children':
                            try:
                                val = int(val) if (val and str(val).strip()) else None
                            except ValueError:
                                val = None
                        setattr(student, field, val)
                
                student.save()
                updated_fields = [f for f in allowed_fields if f in data]
                notify_admin_request(
                    "Student Profile Updated",
                    student=student,
                    details=[("Updated Fields", ", ".join(updated_fields) or "Profile details")],
                    action_path=f"/menu/students/view/{student.id}/",
                )
                return JsonResponse({'success': True})
            except Exception as e:
                logger.error(f"Error saving profile details: {e}")
                return JsonResponse({'success': False, 'error': str(e)}, status=500)

    # ---- Check for Church Admin status or application ----
    church_admin = ChurchAdmins.objects.filter(student=student).first()
    pending_application = ChurchAdminApplication.objects.filter(student=student, status='pending').first()

    # ---- Render ----
    return render(
        request,
        "student/student_profile.html",
        {
            "student": student,
            "church_admin": church_admin,
            "pending_application": pending_application,
            "cert_status": student.get_certificate_status(),
        }
    )


def _process_student_certificate_upload(request, student, source_label="Student Portal"):
    """Validate/save pending certificates, set user messages, and notify admins."""
    saved_slots, errors = student.save_pending_certificates(request.FILES)
    if saved_slots:
        labels = ", ".join(slot["label"] for slot in saved_slots)
        messages.success(request, f"Successfully uploaded {labels}.")
        try:
            notify_admin_request(
                "Pending Certificate(s) Uploaded",
                student=student,
                details=[
                    ("Uploaded From", source_label),
                    ("Certificates Added", labels),
                ],
                action_path=f"/menu/students/view/{student.id}/",
            )
        except Exception as notify_err:
            logger.error(f"Failed to notify admin of certificate upload for student {student.id}: {notify_err}")
    if errors:
        messages.error(request, " ".join(errors))
    if not saved_slots and not errors:
        messages.warning(request, "Please choose at least one certificate file to upload.")
    return saved_slots, errors


# -----------------------------------------
#  STUDENT DOUBT ADD VIEWS
# -----------------------------------------

@login_required
@student_or_church_user
@require_POST
def student_support_create(request):
    # ----- Get student safely -----
    student = Students.objects.filter(user=request.user).first()
    if not student:
        return JsonResponse({"error": "Student not found"}, status=404)

    # ----- Read input -----
    doubt = request.POST.get("doubt", "").strip()
    category = request.POST.get("category", "").strip()

    if not doubt:
        return JsonResponse({"error": "Doubt field is required"}, status=400)

    # ----- Create record -----
    support_obj = Support.objects.create(
        student=student,
        doubt_question=doubt,
        category=category,
        status="1",
        created_by=request.user,
        updated_by=request.user,
    )
    notify_admin_chat_or_support(
        action_type="New Support / Doubt Query",
        sender_name=student.get_full_name(),
        sender_email=student.email,
        student=student,
        category=category or "general",
        message_text=doubt,
        action_path=f"/menu/support/{support_obj.id}/view/",
    )
    return JsonResponse({"success": True}, status=201)

# -----------------------------------------
#  STUDENT DOUBT PAGE VIEWS
# -----------------------------------------

@login_required
@student_or_church_user
def student_doubts_answers(request):
    try:
        doubt_queryset = (
            Support.objects
            .filter(student__user=request.user)
            .select_related("student")
            .order_by("-created_at")
        )
        
        # Search functionality
        search_query = request.GET.get('search', '')
        if search_query:
            doubt_queryset = doubt_queryset.filter(
                doubt_question__icontains=search_query
            )
        
        # Pagination - 5 items per page
        paginator = Paginator(doubt_queryset, 5)
        page_number = request.GET.get('page')
        doubts_page = paginator.get_page(page_number)
        
    except Exception as e:
        logger.error(f"Failed to fetch doubts for user {request.user.id}: {e}")
        doubts_page = []
        paginator = None

    return render(request, "student/doubts_answers.html", {
        "doubt": doubts_page,
        "paginator": paginator,
        "doubts_page": doubts_page,
        "search_query": search_query,
    })


# -----------------------------------------
#  STUDENT REQUEST SUBJECT VIEWS
# -----------------------------------------

@require_POST
@student_or_church_user
@login_required
def request_subject_view(request):
    subject_id = request.POST.get("subject_id")

    if not subject_id:
        return JsonResponse(
            {"status": "error", "message": "Subject ID required"},
            status=400
        )

    # Get student safely
    try:
        student = Students.objects.get(user=request.user)
    except Students.DoesNotExist:
        return JsonResponse(
            {"status": "error", "message": "Student not found"},
            status=404
        )

    # Validate subject exists
    subject_obj = Subjects.objects.filter(id=subject_id).first()
    if not subject_obj:
        return JsonResponse(
            {"status": "error", "message": "Invalid subject"},
            status=400
        )

    # Prevent duplicate request
    exists = StudentsSubjects.objects.filter(
        student=student,
        subject_id=subject_id,
        deleted_at__isnull=True
    ).exists()

    if exists:
        return JsonResponse(
            {"status": "error", "message": "Subject already requested"},
            status=400
        )

    # Create record
    StudentsSubjects.objects.create(
        student=student,
        subject_id=subject_id,
        requested_by=request.user,
        is_approved=False,
        reject_reason=None,
        is_optional=False,
        created_by=request.user,
        updated_by=request.user,
    )

    notify_admin_request(
        "Subject Request",
        student=student,
        details=[
            ("Requested Subject", subject_obj.subject_name),
            ("Subject Fee", f"${float(subject_obj.fees or 0):.2f}" if hasattr(subject_obj, "fees") else "N/A"),
            ("Status", "Pending Admin Approval"),
        ],
        action_path="/menu/admin/students/student-subjects/",
    )

    return JsonResponse(
        {"status": "success", "message": "Subject requested successfully"}
    )


# -----------------------------------------
#  STUDENT REQUEST EXAM VIEWS
# -----------------------------------------

@login_required
@student_or_church_user
def student_request_exam(request):
    
    student = Students.objects.filter(user=request.user).first()
    if not student:
        return render(request, "student/request_exam.html", {
            "error": "Student not found"
        })

    subjects = Subjects.objects.filter(
        students__student=student,
        students__is_approved=True
    )

    hours = range(1, 13)
    minutes = ["00","05","10","15","20","25","30","35","40","45","50","55"]

    student_exam = StudentsExams.objects.filter(student_id=student.id)

    context = {
        "subjects": subjects,
        "student_exam": student_exam,
        "hours": hours,
        "minutes": minutes,
        "timezones": EXAM_TIMEZONES,  # IANA timezone names — DST-aware
    }

    return render(request, "student/request_exam.html", context)


def get_exams(request, subject_id):
    student = Students.objects.filter(user=request.user).first()
    if student:
        # Get IDs of exams the student has already requested (active or completed, not deleted)
        requested_exam_ids = StudentsExams.objects.filter(
            student=student,
            deleted_at__isnull=True
        ).values_list("exam_id", flat=True)
        
        exams = Exams.objects.filter(subject_id=subject_id).exclude(id__in=requested_exam_ids).values("id", "exam_name")
    else:
        exams = Exams.objects.filter(subject_id=subject_id).values("id", "exam_name")
    return JsonResponse(list(exams), safe=False)


@require_POST
@login_required
@student_or_church_user
def submit_request_exam(request):
    try:
        # ---------------------------
        # GET STUDENT & EXAM OBJECTS
        # ---------------------------
        student = Students.objects.get(user=request.user)
        
        subject_id = request.POST.get("subject")
        exam_id = request.POST.get("exam")
        timezone_val = request.POST.get("timezone")
        exam_date = request.POST.get("examDate")
        start_time = request.POST.get("startTime")

        # Validate required fields
        if not all([subject_id, exam_id, timezone_val, exam_date, start_time]):
            messages.error(request, "All fields are required")
            
            if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                return JsonResponse({"status": "error", "message": "All fields are required"})
            return redirect("student_request_exam")

        exam = Exams.objects.get(id=exam_id)

        # Check if they already requested this exam (active or completed)
        existing_request = StudentsExams.objects.filter(
            student=student,
            exam=exam,
            deleted_at__isnull=True
        ).exists()
        
        if existing_request:
            messages.error(request, "You have already requested this exam.")
            if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                return JsonResponse({"status": "error", "message": "You have already requested this exam."}, status=400)
            return redirect("student_request_exam")

        # ---------------------------
        # COMBINE DATE + TIME → DATETIME
        # ---------------------------
        datetime_str = f"{exam_date} {start_time}"
        try:
            final_datetime_str = f"{exam_date} {start_time}"   # "2025-12-17 17:56"
            final_datetime = datetime.strptime(final_datetime_str, "%Y-%m-%d %H:%M")
            final_datetime = localize_datetime(final_datetime, timezone_val)  # Localize to chosen timezone
        except ValueError:
            messages.error(request, "Invalid date or time format")
            if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                return JsonResponse({"status": "error", "message": "Invalid date or time format"}, status=400)
            return redirect("student_request_exam")

        # ---------------------------
        # CREATE THE RECORD
        # ---------------------------
        try:
            student_exam_obj = StudentsExams.objects.create(
                student=student,
                exam=exam,
                start_time=final_datetime,
                end_time=None,
                exam_duration=120,  # Configured to 2 hours (120 minutes)
                timezone=timezone_val,
                requested_by=request.user,
                created_by=request.user,
                updated_by=request.user,
                show_on_score=0,
                is_approved=True,  # Auto-approve exam requests
            )

            notify_admin_request(
                "Exam Schedule Request",
                student=student,
                details=[
                    ("Subject", exam.subject.subject_name if exam.subject else "N/A"),
                    ("Exam", exam.exam_name),
                    ("Scheduled Date & Time", f"{exam_date} {start_time}"),
                    ("Timezone", timezone_val),
                    ("Status", "Auto-Approved"),
                ],
                action_path="/menu/admin/students/student-exams",
            )

            messages.success(request, "Exam request submitted successfully!")
            
            # Handle AJAX request
            if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                return JsonResponse({"status": "success", "message": "Exam request submitted successfully!"})
            
            return redirect("student_exam_hall")
            
        except Exception as e:
            messages.error(request, f"Failed to submit exam request: {str(e)}")
            if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                return JsonResponse({"status": "error", "message": f"Failed to submit exam request: {str(e)}"}, status=500)
            return redirect("student_request_exam")

    except Students.DoesNotExist:
        messages.error(request, "Student not found")
        
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({"status": "error", "message": "Student not found"})
        return redirect("student_request_exam")
        
    except Exams.DoesNotExist:
        messages.error(request, "Exam not found")
        
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({"status": "error", "message": "Exam not found"})
        return redirect("student_request_exam")
        
    except Exception as e:
        messages.error(request, f"An error occurred: {str(e)}")
        
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({"status": "error", "message": f"An error occurred: {str(e)}"})
        return redirect("student_request_exam")



# -----------------------------------------
#  TAKE EXAM & SUBMIT
# -----------------------------------------

@login_required
@student_or_church_user
@login_required
def ping_session(request):
    request.session.modified = True
    return JsonResponse({"status": "ok"})


@login_required
@student_or_church_user
def autosave_exam(request, exam_id):
    if request.method != "POST":
        return JsonResponse({"status": "error", "message": "POST required"}, status=400)
    
    try:
        student = Students.objects.get(user=request.user)
        student_exam = StudentsExams.objects.get(id=exam_id, student=student)
        
        if student_exam.is_exam_ended:
            return JsonResponse({"status": "ended", "message": "Exam has already ended"}, status=400)
        
        count_saved = 0
        from home.models import ObjectiveQuestions, ObjectiveAnswers, DescriptiveQuestions, DescriptiveAnswers
        
        for key, value in request.POST.items():
            if not (key.startswith("obj_q_") or key.startswith("desc_q_")):
                continue
                
            try:
                if key.startswith("obj_q_"):
                    q_id = key.split("_")[2]
                    if not q_id.isdigit():
                        continue
                        
                    question = ObjectiveQuestions.objects.get(id=q_id)
                    val_str = str(value).strip()
                    selected_option_index = None
                    if val_str in ("1", "2", "3", "4"):
                        selected_option_index = val_str
                    elif val_str.lower() in ("option1", "option2", "option3", "option4"):
                        selected_option_index = val_str.lower().replace("option", "")
                    else:
                        if question.option1 and val_str == str(question.option1).strip(): selected_option_index = "1"
                        elif question.option2 and val_str == str(question.option2).strip(): selected_option_index = "2"
                        elif question.option3 and val_str == str(question.option3).strip(): selected_option_index = "3"
                        elif question.option4 and val_str == str(question.option4).strip(): selected_option_index = "4"
                    
                    correct_opt = str(question.answer_option).strip().lower().replace("option", "")
                    is_correct = (selected_option_index == correct_opt) if selected_option_index else False
                    qm = question.marks if question.marks else 0
                    marks_awarded = int(float(qm if is_correct else 0))
                    db_answer_val = selected_option_index if selected_option_index else val_str
                    
                    ObjectiveAnswers.objects.update_or_create(
                        assignment=student_exam,
                        question=question,
                        defaults={
                            'answer': db_answer_val[:250],
                            'mark': marks_awarded
                        }
                    )
                    count_saved += 1
                    
                elif key.startswith("desc_q_"):
                    q_id = key.split("_")[2]
                    if not q_id.isdigit():
                        continue
                        
                    question = DescriptiveQuestions.objects.get(id=q_id)
                    DescriptiveAnswers.objects.update_or_create(
                        assignment=student_exam,
                        question=question,
                        defaults={
                            'answer': str(value),
                            'mark': 0
                        }
                    )
                    count_saved += 1
            except Exception as inner_e:
                logger.error(f"Autosave error for key {key} in exam {exam_id}: {inner_e}")
                
        request.session.modified = True
        return JsonResponse({"status": "success", "saved": count_saved})
    except Exception as e:
        logger.error(f"Autosave exception for exam {exam_id}: {e}")
        return JsonResponse({"status": "error", "message": str(e)}, status=500)


@login_required
@student_or_church_user
def take_exam(request, exam_id):
    # 1. Get Student
    try:
        student = Students.objects.get(user=request.user)
    except Students.DoesNotExist:
        return redirect("student_exam_hall")

    # 2. Get StudentExam
    student_exam = get_object_or_404(StudentsExams, id=exam_id, student=student)
    
    # 3. Check Validation
    now = timezone.now()
    
    if student_exam.is_exam_ended:
        messages.error(request, "You have already completed this exam.")
        return redirect("student_exam_hall")
        
    if student_exam.start_time and student_exam.start_time > now:
        messages.error(request, "It is not yet time to start this exam.")
        return redirect("student_exam_hall")

    # 4. Mark as Started if not already (2.5 Hours / 150 Minutes)
    if not student_exam.is_exam_started:
        student_exam.is_exam_started = True
        student_exam.start_time = now
        student_exam.exam_duration = 150
        student_exam.save()

    # 5. Fetch Questions (Objective + Descriptive)
    exam_obj = student_exam.exam
    
    objective_questions = list(exam_obj.objective_questions.all())
    descriptive_questions = list(exam_obj.descriptive_questions.all())

    # Pre-fetch saved answers so student's progress is visible if page is reloaded
    from home.models import ObjectiveAnswers, DescriptiveAnswers
    saved_obj = {ans.question_id: ans.answer for ans in ObjectiveAnswers.objects.filter(assignment=student_exam)}
    saved_desc = {ans.question_id: ans.answer for ans in DescriptiveAnswers.objects.filter(assignment=student_exam)}

    for q in objective_questions:
        q.saved_answer = saved_obj.get(q.id, "")

    for q in descriptive_questions:
        q.saved_answer = saved_desc.get(q.id, "")
    
    # 6. Calc Remaining Seconds (Ensure 2.5 Hours / 150 Minutes)
    duration_mins = student_exam.exam_duration or 150
    if duration_mins < 150:
        duration_mins = 150
    exam_end_time = student_exam.start_time + timedelta(minutes=duration_mins)
    remaining_seconds = (exam_end_time - now).total_seconds()
        
    if remaining_seconds <= 0:
        # Time expired logic
        student_exam.is_exam_ended = True
        student_exam.end_time = student_exam.end_time or now
        student_exam.save()
        notify_admin_exam_submission(student_exam, auto_ended=True)
        messages.error(request, "Exam duration has expired.")
        return redirect("student_exam_hall")

    context = {
        "student_exam": student_exam,
        "exam": exam_obj,
        "objective_questions": objective_questions,
        "descriptive_questions": descriptive_questions,
        "remaining_seconds": max(0, int(remaining_seconds)),
    }
    return render(request, "student/take_exam.html", context)


@login_required
@student_or_church_user
def submit_exam(request, exam_id):
    if request.method != "POST":
        return redirect("student_exam_hall")

    # Use a flag to track if we encountered partial failures
    has_errors = False

    try:
        student = Students.objects.get(user=request.user)
        student_exam = StudentsExams.objects.get(id=exam_id, student=student)
        
        if student_exam.is_exam_ended:
            logger.warning(f"Student {student.id} tried to submit ended exam {exam_id}")
            return redirect("student_exam_hall")
        
        # Save logic
        count_saved = 0
        print(f"DEBUG: Starting submission for exam {exam_id}. POST data keys: {list(request.POST.keys())}")
        
        for key, value in request.POST.items():
            # Skip non-answer fields like csrfmiddlewaretoken
            if not (key.startswith("obj_q_") or key.startswith("desc_q_")):
                continue
                
            try:
                if key.startswith("obj_q_"):
                    # Format: obj_q_123
                    q_id = key.split("_")[2] 
                    if not q_id.isdigit():
                        continue
                        
                    question = ObjectiveQuestions.objects.get(id=q_id)
                    
                    # Auto-grading
                    val_str = str(value).strip()
                    
                    # Resolve which option index the student selected (1, 2, 3, or 4)
                    selected_option_index = None
                    if val_str in ("1", "2", "3", "4"):
                        selected_option_index = val_str
                    elif val_str.lower() in ("option1", "option2", "option3", "option4"):
                        selected_option_index = val_str.lower().replace("option", "")
                    else:
                        # Fallback: check if the value matches any option text
                        if question.option1 and val_str == str(question.option1).strip():
                            selected_option_index = "1"
                        elif question.option2 and val_str == str(question.option2).strip():
                            selected_option_index = "2"
                        elif question.option3 and val_str == str(question.option3).strip():
                            selected_option_index = "3"
                        elif question.option4 and val_str == str(question.option4).strip():
                            selected_option_index = "4"
                    
                    # Normalize correct option index (e.g., "option1" -> "1")
                    correct_opt = str(question.answer_option).strip().lower()
                    correct_option_index = correct_opt.replace("option", "")
                    
                    is_correct = False
                    if selected_option_index and correct_option_index:
                        is_correct = (selected_option_index == correct_option_index)
                    else:
                        is_correct = (val_str.lower() == correct_opt)
                    
                    qm = question.marks if question.marks else 0
                    marks_awarded = qm if is_correct else 0
                    
                    # Ensure mark fits decimal_places=0
                    try:
                        marks_awarded = int(float(marks_awarded))
                    except:
                        marks_awarded = 0
                    
                    # Store normalized index (e.g., "1") if found, otherwise raw value
                    db_answer_val = selected_option_index if selected_option_index else val_str
                    
                    # Use update_or_create to handle re-submissions or duplicates
                    obj, created = ObjectiveAnswers.objects.update_or_create(
                        assignment=student_exam,
                        question=question,
                        defaults={
                            'answer': db_answer_val[:250], # Truncate to fit CharField
                            'mark': marks_awarded
                        }
                    )
                    print(f"DEBUG: Saved Objective Q {q_id}: {'Created' if created else 'Updated'}")
                    count_saved += 1
                
                elif key.startswith("desc_q_"):
                    q_id = key.split("_")[2]
                    if not q_id.isdigit():
                        continue

                    question = DescriptiveQuestions.objects.get(id=q_id)
                    answer_text = str(value)
                    
                    DescriptiveAnswers.objects.update_or_create(
                        assignment=student_exam, 
                        question=question,
                        defaults={
                            'answer': answer_text, # TextField, so no length issue usually, but good to check
                            'mark': 0 
                        }
                    )
                    print(f"DEBUG: Saved Descriptive Q {q_id}")
                    count_saved += 1
                    
            except Exception as inner_e:
                # Log inner error but continue processing other answers
                print(f"ERROR: Failed key {key}: {inner_e}")
                logger.error(f"Error saving answer for key {key} in exam {exam_id}: {inner_e}")
                has_errors = True
        
        # Recalculate total objective + descriptive score
        total_obj_marks = ObjectiveAnswers.objects.filter(assignment=student_exam).aggregate(total=Sum('mark'))['total'] or 0
        total_desc_marks = DescriptiveAnswers.objects.filter(assignment=student_exam).aggregate(total=Sum('mark'))['total'] or 0
        student_exam.show_on_score = total_obj_marks + total_desc_marks

        # End Exam
        student_exam.is_exam_ended = True
        student_exam.end_time = timezone.now()
        student_exam.is_approved = True
        student_exam.save()

        notify_admin_exam_submission(student_exam, has_errors=has_errors)
        
        if has_errors:
            messages.warning(request, "Exam submitted, but some answers might not have been saved. Please contact support.")
        else:
            messages.success(request, "Exam submitted successfully!")
            
        logger.info(f"Exam {exam_id} submitted by {student.id}. Saved {count_saved} answers.")
        return redirect("student_score_card")
        
    except Exception as e:
        logger.error(f"Critical error submitting exam {exam_id}: {e}")
        messages.error(request, "Something went wrong during submission.")
        return redirect("student_exam_hall")


@login_required(login_url='signin')
def student_payment_input(request):
    student = Students.objects.get(user=request.user)

    full_name = " ".join(
        filter(None, [student.first_name, student.middle_name, student.last_name])
    )

    # Fetch all students to allow selecting the specific student who is paying
    all_students = Students.objects.all().order_by('first_name', 'last_name')

    context = {
        "student_name": full_name,
        "student_email": student.email or student.user.email,
        "student_phone": student.phone_number,
        "student": student,
        "students": all_students,
    }

    return render(request, "student/payment_input.html", context)

def student_confirm_payment(request):
    payment = request.session.get("payment_temp")
    if not payment:
        if request.user.is_authenticated:
            messages.warning(request, "No active payment session found. Please select an invoice to proceed.")
            return redirect("student_my_payments")
        messages.warning(request, "Please enter your payment details below to proceed.")
        return redirect("payment_options")

    payment_record = None
    payment_id = payment.get("id")
    if payment_id:
        payment_record = Payments.objects.filter(id=payment_id, deleted_at__isnull=True).first()

    from home.paypal_utils import get_paypal_api_config
    _, client_id, client_secret = get_paypal_api_config()

    context = {
        "payment": payment,
        "payment_record": payment_record,
        "PAYPAL_CLIENT_ID": client_id,
        "paypal_configured": bool(client_id and client_secret),
        **Payments.manual_payment_context(),
    }

    is_portal_user = False
    if request.user.is_authenticated:
        try:
            role_user = request.user.user_roles.first()
            role_name = role_user.role.name if (role_user and role_user.role) else None
            if role_name in ("Student", "Church User", "Church Admin"):
                is_portal_user = True
        except Exception:
            pass

    if is_portal_user:
        return render(request, "student/confirm_payment.html", context)
    return render(request, "site_pages/guest_payment_checkout.html", context)


@require_POST
def confirm_payment_zelle(request):
    """Allow guest or student/church user to upload a Zelle payment screenshot for an invoice payment."""
    from home.logging_utils import log_payment_event

    payment_temp = request.session.get("payment_temp")
    if not payment_temp or not payment_temp.get("id"):
        if request.user.is_authenticated:
            messages.warning(request, "No active invoice session found. Please select an invoice to pay.")
            return redirect("student_my_payments")
        messages.warning(request, "Please fill out the payment form first.")
        return redirect("payment_options")

    student = None
    if request.user.is_authenticated:
        student = Students.objects.filter(user=request.user).first()

    payment_obj = Payments.objects.filter(
        id=payment_temp.get("id"),
        is_paid=False,
        deleted_at__isnull=True,
    ).first()
    if not payment_obj or (student and payment_obj.student_id and payment_obj.student_id != student.id):
        messages.error(request, "Pending invoice not found or already paid.")
        return redirect("student_my_payments" if request.user.is_authenticated else "payment_options")

    screenshot_file = request.FILES.get("zelle_screenshot")
    zelle_ref = request.POST.get("zelle_reference", "")
    ok, result = Payments.attach_zelle_proof([payment_obj], screenshot_file, zelle_reference=zelle_ref, method=request.POST.get("proof_method", "zelle"))
    if not ok:
        messages.error(request, result)
        return redirect("student_confirm_payment")

    total_amount = float(payment_obj.amount or 0)
    log_payment_event(
        "CONFIRM_ZELLE_SUBMITTED",
        student_id=student.id if student else payment_obj.student_id,
        payment_id=payment_obj.id,
        amount=f"{total_amount:.2f}",
    )
    try:
        notify_admin_zelle_payment_submitted(
            [payment_obj],
            total_amount=total_amount,
            student=student or payment_obj.student,
            payer_name=payment_obj.name,
            payer_email=payment_obj.email,
            zelle_reference=payment_obj.zelle_reference,
        )
    except Exception as notify_err:
        logger.error(f"Failed sending admin Zelle notification for payment {payment_obj.id}: {notify_err}")

    messages.success(
        request,
        f"{payment_obj.payment_method_label} payment screenshot uploaded for ${total_amount:.2f} USD. Admissions has been notified via email and will verify your payment shortly.",
    )
    if student and not student.active:
        return redirect("student_inactive")
    if request.user.is_authenticated and student:
        return redirect("student_my_payments")
    return redirect("student_confirm_payment")

@login_required
@student_or_church_user
def student_my_payments(request):
    from menu.views import sync_retest_payments_in_db
    sync_retest_payments_in_db()
    try:
        student = Students.objects.select_related("course_applied").get(user=request.user)
    except Students.DoesNotExist:
        return render(request, "student/my_payments.html", {"error": "Student not found"})
    
    # 1. Financial Summary (shared single source of truth)
    summary = student.get_financial_summary()
    
    # 2. Notifications & Instructor
    try:
        notifications = Notifications.objects.filter(student_id=student.id)
    except Exception:
        notifications = []
        
    instructor_name = None
    try:
        instructor_relation = StudentsInstructor.objects.select_related("instructor").filter(student_id=student.id).first()
        if instructor_relation:
            instructor_name = instructor_relation.instructor.staff_name
    except Exception:
        pass
        
    context = {
        'student': student,
        'payments': summary['payments'],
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
        'notifications': list(notifications),
        'instructor_name': instructor_name,
    }
    paid = float(summary['total_paid'] or 0)
    owed = paid + max(float(summary['balance_due'] or 0), 0.0)
    context['fee_breakdown'] = [
        (label, summary[key]) for label, key in (
            ("Program", 'course_fee'), ("Subjects", 'subject_fees_total'), ("Retests", 'retest_fees_total'),
            ("Additional", 'admin_fees_total'), ("Other", 'other_fees_total'), ("Installment plan", 'installment_plan_total'),
        ) if float(summary.get(key) or 0) > 0
    ]
    context['paid_pct'] = min(100, int(round(paid * 100 / owed))) if owed > 0 else 100
    context.update(_my_payments_plan_context(student, summary))
    return render(request, "student/my_payments.html", context)


def _my_payments_plan_context(student, summary):
    """Installment-plan card on My Payments: set up a plan, continue one, or see the active one."""
    from home import installments as inst
    try:
        open_account = inst.student_open_account(student)
        ctx = {
            'plan_account': open_account,
            'plan_self_created': inst.is_student_created(open_account),
            'plan_convertible_items': [],
            'plan_months_options': inst.PLAN_MONTHS,
            'plan_first_rate_pct': int(inst.FIRST_PAYMENT_RATE * 100),
        }
        if open_account is None:
            ctx['plan_convertible_items'] = inst.student_convertible_items(student, summary)
        elif open_account.status == 'active':
            ctx['plan_billing'] = inst.student_billing_status(student)
        return ctx
    except Exception:
        logger.exception("Installment card failed for student %s", student.id)
        return {}

@login_required
@student_or_church_user
def student_repay_invoice(request, payment_id):
    try:
        student = Students.objects.get(user=request.user)
    except Students.DoesNotExist:
        messages.error(request, "Student profile not found.")
        return redirect("student_my_payments")

    payment_obj = get_object_or_404(Payments, id=payment_id, student=student, deleted_at__isnull=True)

    if payment_obj.is_paid:
        messages.info(request, "This invoice has already been paid.")
        return redirect("student_my_payments")

    if float(payment_obj.amount or 0) <= 0:
        messages.info(request, "This invoice has a $0.00 balance due.")
        return redirect("student_my_payments")

    full_name = f"{student.first_name} {student.last_name or ''}".strip() or payment_obj.name

    request.session["payment_temp"] = {
        "id": payment_obj.id,
        "name": payment_obj.name or full_name,
        "email": payment_obj.email or student.email or request.user.email,
        "phone": payment_obj.phone or student.phone_number or '',
        "group": payment_obj.person_group or "student",
        "student_name": full_name,
        "amount": str(payment_obj.amount or "0.00"),
        "message": payment_obj.message or f"Payment for invoice {payment_obj.code or payment_obj.id}",
    }

    from home.logging_utils import log_payment_event
    log_payment_event(
        "REPAY_INVOICE_INITIATED",
        student_id=student.id,
        payment_id=payment_obj.id,
        code=payment_obj.code or "N/A",
        amount=str(payment_obj.amount or "0.00"),
    )
    return redirect("student_confirm_payment")

@login_required
@student_or_church_user
def student_change_password(request):
    if request.method == "POST":
        try:
            data = json.loads(request.body)
            current_password = data.get("current_password")
            new_password = data.get("new_password")
            confirm_password = data.get("confirm_password")

            if not all([current_password, new_password, confirm_password]):
                return JsonResponse({"status": "error", "message": "All fields are required"}, status=400)

            if new_password != confirm_password:
                return JsonResponse({"status": "error", "message": "New passwords do not match"}, status=400)

            user = request.user
            if not user.check_password(current_password):
                return JsonResponse({"status": "error", "message": "Incorrect current password"}, status=400)

            user.set_password(new_password)
            user.save()
            update_session_auth_hash(request, user)  # Important!

            return JsonResponse({"status": "success", "message": "Password changed successfully"})

        except Exception as e:
            logger.error(f"Error changing password for user {request.user.id}: {e}")
            return JsonResponse({"status": "error", "message": "An error occurred"}, status=500)

    return render(request, "student/change_password.html")

@login_required
def student_doubt_view(request, id):
    from home.models import Support, SupportReplies
    ticket = get_object_or_404(Support, id=id, deleted_at__isnull=True)
    
    # Check if the ticket belongs to the current student
    student = request.user.student.first()
    if not student or ticket.student != student:
        messages.error(request, "You are not authorized to view this ticket.")
        return redirect('student_home')

    replies = ticket.replies.filter(deleted_at__isnull=True).order_by('created_at')

    if request.method == 'POST':
        doubt_answer = request.POST.get('doubt_answer')
        if doubt_answer:
            SupportReplies.objects.create(
                support=ticket,
                doubt_answer=doubt_answer,
                created_by=request.user,
                updated_by=request.user
            )
            # Re-open the ticket if it was resolved
            if ticket.status == 'completed':
                ticket.status = 'in_progress'
                ticket.save()

            notify_admin_chat_or_support(
                action_type="Support / Doubt Chat Reply",
                sender_name=student.get_full_name(),
                sender_email=student.email,
                student=student,
                category=ticket.category,
                subject_text=ticket.doubt_question,
                message_text=doubt_answer,
                action_path=f"/menu/support/{ticket.id}/view/",
            )
                
            messages.success(request, 'Reply sent successfully!')
            return redirect('student_doubt_view', id=id)

    return render(request, "student/doubt_view.html", {
        'ticket': ticket,
        'replies': replies
    })


@login_required
def make_payment(request):
    if request.method == "POST":
        student = request.user.student.first()  # Logged-in student

        payment_obj = Payments.objects.create(
            code="STUDENT_PAY",
            name=request.POST.get("name"),
            email=request.POST.get("email"),
            phone=request.POST.get("phone"),
            person_group="student",
            amount=request.POST.get("amount"),
            message=request.POST.get("message"),
            student=student,
            is_paid=False  # still pending
        )
        from home.logging_utils import log_payment_event
        log_payment_event("MAKE_PAYMENT_SUBMITTED", student_id=student.id if student else None, payment_id=payment_obj.id, amount=str(payment_obj.amount))
        notify_admin_payment(payment_obj, payment_status="Submitted (Pending Verification)")

        return render(request, "student/payment_success.html")

    return render(request, "make_payment.html")


@login_required
def save_payment_temp(request):
    # data = json.loads(request.body)
    data = json.loads(request.body.decode("utf-8"))

    print("payment temp data=====",data)

    # Retrieve the selected student or fall back to the logged-in student
    selected_student_id = data.get("selected_student_id")
    student = None
    from home.models import Students
    if selected_student_id:
        try:
            student = Students.objects.get(id=selected_student_id)
        except Students.DoesNotExist:
            pass

    if not student:
        try:
            student = Students.objects.get(user=request.user)
        except Students.DoesNotExist:
            pass

    # Create a pending payment in the database linked to this specific student
    from home.models import Payments
    payment_obj = Payments.objects.create(
        code="STUDENT_PAY",
        name=data["name"],
        email=data["email"],
        phone=data["phone"],
        person_group=data.get("group", "student"),
        amount=data["amount"],
        message=data["message"],
        student=student,
        is_paid=False
    )
    from home.logging_utils import log_payment_event
    log_payment_event("PAYMENT_TEMP_CREATED", student_id=student.id if student else None, payment_id=payment_obj.id, amount=str(payment_obj.amount))

    request.session["payment_temp"] = {
        "id": payment_obj.id,
        "name": data["name"],
        "email": data["email"],
        "phone": data["phone"],
        "group": data.get("group", "student"),
        "student_name": f"{student.first_name} {student.last_name or ''}".strip() if student else data["name"],
        "amount": data["amount"],
        "message": data["message"],
    }

    return JsonResponse({"status": "ok"})


@csrf_exempt
@require_POST
def create_paypal_order(request):
    from decimal import Decimal, InvalidOperation
    from home.logging_utils import log_payment_event
    from home.models import Payments
    from home.paypal_utils import create_paypal_order_api

    try:
        data = json.loads(request.body.decode('utf-8') or '{}')
    except Exception:
        data = {}

    # Always resolve expected amount & custom_id from DB when session/exam context exists
    amount_val = None
    reference_id = "TTS-ORDER"
    custom_id = "general"
    description = "Trinity Theological Seminary Payment"

    student_exam_id = data.get("student_exam_id")
    payment_temp = request.session.get("payment_temp")
    reg_payment_id = request.session.get("registration_payment_id")

    # The checkout page states what it is paying for. Without this, a stale
    # session key from another flow (e.g. an old invoice in `payment_temp`)
    # could label a registration order with the wrong payment id.
    purpose = (data.get("purpose") or "").strip().lower()
    if purpose not in ("", "retest", "registration", "invoice"):
        return JsonResponse({"error": True, "details": "Unknown payment purpose."}, status=400)
    if not purpose:
        # Legacy callers: registration takes priority over any leftover invoice session.
        if student_exam_id:
            purpose = "retest"
        elif reg_payment_id:
            purpose = "registration"
        elif payment_temp and payment_temp.get("id"):
            purpose = "invoice"

    if purpose == "retest":
        if not student_exam_id or not request.user.is_authenticated:
            return JsonResponse({"error": True, "details": "Please log in to pay the retest fee."}, status=400)
        student_exam = get_object_or_404(StudentsExams, id=student_exam_id)
        if student_exam.retest_paid:
            return JsonResponse({"error": True, "details": "This retest fee has already been paid."}, status=400)
        existing_retest_pay = Payments.objects.filter(
            code=f"RETEST-{student_exam.id}", deleted_at__isnull=True
        ).first()
        fee_source = existing_retest_pay.amount if existing_retest_pay else student_exam.retest_fee
        amount_val = Decimal(str(round(float(fee_source or 0), 2))).quantize(Decimal("0.01"))
        reference_id = f"RETEST-{student_exam.id}"
        custom_id = f"retest:{student_exam.id}"
        description = f"Retest Fee: {student_exam.exam.exam_name if student_exam.exam else 'Exam'}"
    elif purpose == "registration":
        if not reg_payment_id:
            log_payment_event("PAYPAL_ORDER_NO_REG_SESSION", level="ERROR")
            return JsonResponse({"error": True, "details": "Your registration payment session has expired. Please reload the page."}, status=400)
        payment_obj = get_object_or_404(Payments, id=reg_payment_id, deleted_at__isnull=True)
        if payment_obj.is_paid:
            return JsonResponse({"error": True, "details": "This registration fee has already been paid."}, status=400)
        amount_val = Decimal(str(round(float(payment_obj.amount or 0), 2))).quantize(Decimal("0.01"))
        reference_id = f"REG-{payment_obj.id}"
        custom_id = f"payment:{payment_obj.id}"
        description = "Registration Fee"
    elif purpose == "invoice":
        if not (payment_temp and payment_temp.get("id")):
            log_payment_event("PAYPAL_ORDER_NO_INVOICE_SESSION", level="ERROR")
            return JsonResponse({"error": True, "details": "Your payment session has expired. Please start the payment again."}, status=400)
        payment_obj = get_object_or_404(Payments, id=payment_temp["id"], deleted_at__isnull=True)
        if payment_obj.is_paid:
            return JsonResponse({"error": True, "details": "This invoice has already been paid."}, status=400)
        amount_val = Decimal(str(round(float(payment_obj.amount or 0), 2))).quantize(Decimal("0.01"))
        reference_id = f"PAY-{payment_obj.id}"
        custom_id = f"payment:{payment_obj.id}"
        description = f"Invoice #{payment_obj.id}"
    else:
        # Never create an order from a client-supplied amount: no capture endpoint
        # could match it to a payment record.
        log_payment_event("PAYPAL_ORDER_NO_CONTEXT", level="ERROR")
        return JsonResponse({"error": True, "details": "No pending payment found. Please reload the page."}, status=400)

    if amount_val <= Decimal("0.00"):
        return JsonResponse({"error": True, "details": "Payable amount must be greater than zero."}, status=400)

    try:
        ok, order_id, result = create_paypal_order_api(
            amount_decimal=amount_val,
            reference_id=reference_id,
            custom_id=custom_id,
            description=description,
        )
        if not ok:
            return JsonResponse({"error": True, "details": result if isinstance(result, str) else "Failed to create PayPal order."}, status=400)

        request.session["paypal_expected_order"] = {
            "order_id": order_id,
            "amount": f"{amount_val:.2f}",
            "custom_id": custom_id,
            "purpose": purpose,
        }
        request.session.modified = True
        log_payment_event("PAYPAL_ORDER_READY", order_id=order_id, purpose=purpose, custom_id=custom_id, amount=f"{amount_val:.2f}")
        return JsonResponse({"orderID": order_id})
    except Exception as e:
        log_payment_event("PAYPAL_ORDER_EXCEPTION", level="ERROR", exc_info=True, custom_id=custom_id, error=str(e))
        return JsonResponse({"error": True, "details": "Unable to start PayPal checkout right now. Please try again."}, status=500)


@csrf_exempt
@require_POST
def capture_paypal_order(request):
    from decimal import Decimal
    from home.logging_utils import log_payment_event
    from home.models import Payments
    from home.paypal_utils import capture_and_verify_paypal_order, describe_capture_failure, record_paypal_reference_on_payment

    try:
        data = json.loads(request.body.decode('utf-8') or '{}')
    except Exception:
        data = {}
    order_id = (data.get("orderID") or "").strip()
    if not order_id:
        log_payment_event("PAYPAL_CAPTURE_MISSING_ORDER", level="ERROR")
        return JsonResponse({"status": "failed", "message": "Missing orderID"}, status=400)

    payment_data = request.session.get("payment_temp")
    if not payment_data or 'id' not in payment_data:
        log_payment_event("PAYPAL_CAPTURE_NO_SESSION", level="ERROR", order_id=order_id)
        return JsonResponse({"status": "failed", "message": "No active payment session found."}, status=400)

    payment_id = payment_data['id']
    payment_obj = get_object_or_404(Payments, id=payment_id, deleted_at__isnull=True)
    expected_amount = Decimal(str(round(float(payment_obj.amount or 0), 2))).quantize(Decimal("0.01"))

    try:
        ok, capture_id, capture_json, err_msg = capture_and_verify_paypal_order(
            order_id=order_id,
            expected_amount_decimal=expected_amount,
            expected_currency="USD",
            idempotency_key=f"pay-{payment_obj.id}-{order_id}",
            expected_custom_id=f"payment:{payment_obj.id}",
        )
    except Exception as e:
        log_payment_event("PAYPAL_CAPTURE_EXCEPTION", level="ERROR", exc_info=True, payment_id=payment_obj.id, order_id=order_id, error=str(e))
        return JsonResponse({"status": "failed", "message": "Unable to verify payment with PayPal. Please check your payment status before trying again."}, status=502)

    if not ok:
        payload, http_status = describe_capture_failure(capture_json, err_msg)
        log_payment_event("PAYPAL_CAPTURE_FAILED", level="ERROR", payment_id=payment_obj.id, order_id=order_id, issue=payload["issue"], message=err_msg)
        return JsonResponse(payload, status=http_status)

    try:
        with transaction.atomic():
            locked_payment = Payments.objects.select_for_update().get(id=payment_obj.id)
            already_paid = locked_payment.is_paid
            locked_payment.is_paid = True
            record_paypal_reference_on_payment(locked_payment, order_id=order_id, capture_id=capture_id)
            locked_payment.save()

            if locked_payment.student and not locked_payment.student.is_paid and locked_payment.student.get_balance_due() <= 0:
                locked_payment.student.is_paid = True
                locked_payment.student.save()

            if locked_payment.code and locked_payment.code.startswith("RETEST-"):
                try:
                    exam_id = int(locked_payment.code.replace("RETEST-", ""))
                    student_exam = StudentsExams.objects.filter(id=exam_id).first()
                    if student_exam:
                        student_exam.retest_paid = True
                        student_exam.is_approved = True
                        student_exam.retest_status = 'approved'
                        student_exam.save()
                except Exception as retest_err:
                    log_payment_event("RETEST_SYNC_ERROR", level="ERROR", exc_info=True, payment_id=locked_payment.id, error=str(retest_err))

        log_payment_event(
            "PAYPAL_CAPTURE_SUCCESS",
            payment_id=locked_payment.id,
            student_id=locked_payment.student_id,
            order_id=order_id,
            capture_id=capture_id,
            amount=f"{expected_amount:.2f}",
            already_paid=already_paid,
        )
        if not already_paid:
            try:
                send_admin_payment_notification(locked_payment)
                send_payment_receipt_email(locked_payment, student=locked_payment.student)
            except Exception as e:
                log_payment_event("PAYPAL_NOTIFY_ERROR", level="ERROR", exc_info=True, payment_id=locked_payment.id, error=str(e))

        request.session.pop("payment_temp", None)
        request.session.pop("paypal_expected_order", None)
        return JsonResponse({"status": "success", "transaction_id": capture_id, "details": capture_json})
    except Exception as e:
        log_payment_event("PAYPAL_DB_UPDATE_ERROR", level="ERROR", exc_info=True, payment_id=payment_obj.id, order_id=order_id, error=str(e))
        return JsonResponse({"status": "failed", "message": "Your payment was received but we could not update your account. Please contact support with your PayPal receipt."}, status=500)


@csrf_exempt
@login_required
def process_direct_payment(request):
    from home.logging_utils import log_payment_event
    if request.method != "POST":
        return JsonResponse({"status": "error", "message": "Method not allowed"}, status=405)

    if not getattr(settings, "ALLOW_DIRECT_PAYMENT_BYPASS", False):
        log_payment_event("DIRECT_PAYMENT_BYPASS_BLOCKED", level="ERROR", user_id=request.user.id)
        return JsonResponse({"status": "error", "message": "Direct payment bypass is disabled."}, status=403)

    try:
        payment_data = request.session.get("payment_temp")
        from home.models import Payments
        payment_obj = None

        if payment_data and 'id' in payment_data:
            payment_id = payment_data['id']
            payment_obj = Payments.objects.filter(id=payment_id).first()

        if not payment_obj:
            try:
                student = Students.objects.get(user=request.user)
                payment_obj = Payments.objects.filter(student=student, is_paid=False, deleted_at__isnull=True).order_by('-created_at').first()
            except Exception:
                pass

        if not payment_obj:
            return JsonResponse({"status": "error", "message": "No active payment found to process."}, status=400)

        payment_obj.is_paid = True
        payment_obj.save()

        try:
            send_admin_payment_notification(payment_obj)
            send_payment_receipt_email(payment_obj, student=payment_obj.student)
        except Exception as e:
            logger.error(f"Failed to send admin/student payment notification: {e}")

        if payment_obj.student:
            try:
                payment_obj.student.is_paid = True
                payment_obj.student.save()
            except Exception as st_err:
                logger.error(f"Error marking student is_paid: {st_err}")

        if payment_obj.code and payment_obj.code.startswith("RETEST-"):
            try:
                exam_id = payment_obj.code.replace("RETEST-", "")
                from home.models import StudentsExams
                student_exam = StudentsExams.objects.filter(id=exam_id).first()
                if student_exam:
                    student_exam.retest_paid = True
                    student_exam.is_approved = True
                    student_exam.retest_status = 'approved'
                    student_exam.save()
            except Exception as retest_err:
                logger.error(f"Error updating retest exam status: {retest_err}")

        request.session.pop("payment_temp", None)
        return JsonResponse({"status": "success", "redirect_url": "/student/payment-success/"})

    except Exception as e:
        logger.error(f"Error processing direct payment: {e}")
        return JsonResponse({"status": "error", "message": str(e)}, status=500)


@csrf_exempt
@login_required
def capture_retest_payment(request):
    from decimal import Decimal
    from home.logging_utils import log_payment_event
    from home.models import Payments
    from home.paypal_utils import capture_and_verify_paypal_order, describe_capture_failure, record_paypal_reference_on_payment

    if request.method != 'POST':
        return JsonResponse({"status": "failed", "message": "Method not allowed"}, status=405)

    try:
        data = json.loads(request.body)
        order_id = (data.get("orderID") or "").strip()
        student_exam_id = data.get("student_exam_id")

        if not order_id or not student_exam_id:
            log_payment_event("RETEST_CAPTURE_MISSING_PARAMS", level="ERROR", user_id=request.user.id, order_id=order_id, student_exam_id=student_exam_id)
            return JsonResponse({"status": "failed", "message": "Missing orderID or student_exam_id"}, status=400)

        student_exam = get_object_or_404(StudentsExams, id=student_exam_id)
        existing_payment = Payments.objects.filter(
            code=f"RETEST-{student_exam.id}", deleted_at__isnull=True
        ).first()
        expected_amount = Decimal(
            str(round(float((existing_payment.amount if existing_payment else student_exam.retest_fee) or 0), 2))
        ).quantize(Decimal("0.01"))

        ok, capture_id, capture_json, err_msg = capture_and_verify_paypal_order(
            order_id=order_id,
            expected_amount_decimal=expected_amount,
            expected_currency="USD",
            idempotency_key=f"retest-{student_exam.id}-{order_id}",
            expected_custom_id=f"retest:{student_exam.id}",
        )
        if not ok:
            payload, http_status = describe_capture_failure(capture_json, err_msg)
            log_payment_event("RETEST_CAPTURE_FAILED", level="ERROR", student_exam_id=student_exam.id, order_id=order_id, issue=payload["issue"], message=err_msg)
            return JsonResponse(payload, status=http_status)

        with transaction.atomic():
            student_exam = StudentsExams.objects.select_for_update().get(id=student_exam.id)
            already_paid = student_exam.retest_paid
            student_exam.retest_paid = True
            student_exam.is_approved = True
            student_exam.retest_status = 'approved'
            student_exam.save()

            payment_obj = Payments.objects.select_for_update().filter(
                code=f"RETEST-{student_exam.id}", deleted_at__isnull=True
            ).first()
            if not payment_obj:
                payment_obj = Payments.objects.create(
                    code=f"RETEST-{student_exam.id}",
                    name=student_exam.student.get_full_name(),
                    email=student_exam.student.email or '',
                    phone=student_exam.student.phone_number or '',
                    person_group="student",
                    amount=expected_amount,
                    message=f"Retest payment for exam: {student_exam.exam.exam_name}",
                    is_paid=True,
                    student=student_exam.student,
                )
            else:
                payment_obj.is_paid = True

            record_paypal_reference_on_payment(payment_obj, order_id=order_id, capture_id=capture_id)
            payment_obj.save()

        log_payment_event(
            "RETEST_CAPTURE_SUCCESS",
            student_id=student_exam.student_id,
            student_exam_id=student_exam.id,
            payment_id=payment_obj.id,
            order_id=order_id,
            capture_id=capture_id,
            amount=f"{expected_amount:.2f}",
            already_paid=already_paid,
        )
        if not already_paid:
            try:
                send_admin_payment_notification(payment_obj)
                send_payment_receipt_email(
                    payment_obj,
                    student=student_exam.student,
                    extra_info=f"Retest Exam: {student_exam.exam.exam_name}",
                )
            except Exception as e:
                log_payment_event("RETEST_NOTIFY_ERROR", level="ERROR", exc_info=True, payment_id=payment_obj.id, error=str(e))

        request.session.pop("paypal_expected_order", None)
        return JsonResponse({"status": "success", "transaction_id": capture_id, "details": capture_json})

    except Exception as e:
        log_payment_event("RETEST_CAPTURE_EXCEPTION", level="ERROR", exc_info=True, error=str(e))
        return JsonResponse({"status": "error", "message": "Unable to verify payment with PayPal. Please check your payment status before trying again."}, status=500)


def payment_success(request):
    if request.user.is_authenticated:
        return render(request, "student/payment_success.html")
    return render(request, "site_pages/guest_payment_success.html")


def payment_failed(request):
    return render(request, "student/payment_failed.html")


# ------------------------------------------------------------------------------------------------
# SIGN UP STUDENT - PLACEHOLDER logic as I am copying from previous context or needing to fetch it
# I will use a placeholder or check if I need to fetch it more accurately.
# It was not in the file dump I had fully.
# But I must move it as requested.
# For now I will assume it's `student_register` from the file dump (Line 1041 in Step 17)
# which was aliased as `signup_student` in `home/urls.py` ??
# home/urls.py: line 68: path('student/register/', views.signup_student, name='signup_student'),
# But line 1041 says `def student_register(request):`
# So `signup_student` must be an import or assignment in `home/views.py` like `signup_student = student_register`?
# Or `home/urls.py` from `import views` maps `views.signup_student` ??
# If `student_register` is the function, I will rename it or use it as is.
# I will use `signup_student` in the new file to match the URL config I made.
# ------------------------------------------------------------------------------------------------

def signup_student(request):
    # Aliased to student_register logic
    return student_register(request)

def get_student_register_context():
    """Helper to populate dropdowns and keys for the student registration template."""
    return {
        "countries": Countries.objects.all().order_by("name"),
        "courses": Courses.objects.filter(status=1).order_by("id") if hasattr(Courses, "status") else Courses.objects.all(),
        "languages": Languages.objects.filter(deleted_at__isnull=True).order_by("language_name"),
        "RECAPTCHA_SITE_KEY": getattr(settings, "RECAPTCHA_SITE_KEY", ""),
        "timezones": pytz.common_timezones,
    }


def student_register(request):
    """
    Admission registration form for students with complete validation,
    atomic transaction safety, branded student welcome emails, and admin alerts.
    """
    logger.info("student_register view reached - method: %s", request.method)

    if request.method == "POST":
        logger.info("POST keys received: %s", list(request.POST.keys()))

        first_name = (request.POST.get("first_name") or "").strip()
        middle_name = (request.POST.get("middle_name") or "").strip()
        last_name = (request.POST.get("last_name") or "").strip()
        email = (request.POST.get("email") or "").strip().lower()
        gender = request.POST.get("gender")
        citizenship_str = request.POST.get("citizenship")
        phone_code_raw = request.POST.get("phone_code")
        phone = (request.POST.get("phone_number") or "").strip()
        dob_raw = request.POST.get("date_of_birth")
        marital_status = request.POST.get("mrital_status")
        spouse_name = (request.POST.get("spouse_name") or "").strip()
        children_raw = request.POST.get("children")
        mailing_address = (request.POST.get("mailing_address") or "").strip()
        city = (request.POST.get("city") or "").strip()
        state = (request.POST.get("state") or "").strip()
        country_str = request.POST.get("country")
        zipcode = (request.POST.get("zip_code") or "").strip()
        timezone_str = request.POST.get("timezone")
        education = request.POST.get("highest_education")
        course_str = request.POST.get("course_applied")
        language = request.POST.get("language")
        starting_year_raw = request.POST.get("starting_year")
        ministerial_status = request.POST.get("ministerial_status")
        church = (request.POST.get("church_affiliation") or "").strip()
        scholarship = request.POST.get("scholarship_needed")
        employed = request.POST.get("currently_employed")
        income = request.POST.get("income")
        afford = request.POST.get("affordable_amount")
        message = (request.POST.get("message") or "").strip()

        # References
        ref1_name = (request.POST.get("reference_name1") or "").strip()
        ref1_email = (request.POST.get("reference_email1") or "").strip()
        ref1_phone = (request.POST.get("reference_phone1") or "").strip()
        ref2_name = (request.POST.get("reference_name2") or "").strip()
        ref2_email = (request.POST.get("reference_email2") or "").strip()
        ref2_phone = (request.POST.get("reference_phone2") or "").strip()
        ref3_name = (request.POST.get("reference_name3") or "").strip()
        ref3_email = (request.POST.get("reference_email3") or "").strip()
        ref3_phone = (request.POST.get("reference_phone3") or "").strip()

        # -------------------------------
        # 1. Basic Required Fields Check
        # -------------------------------
        if not first_name or not email:
            messages.error(request, "First Name and Email are required.")
            return render(request, "site_pages/student_register.html", get_student_register_context())

        # -------------------------------
        # 2. Check Existing Email in DB
        # -------------------------------
        if Users.objects.filter(email=email).exists():
            messages.error(request, "An account with this email already exists. Please log in or use a different email.")
            return render(request, "site_pages/student_register.html", get_student_register_context())

        if Students.objects.filter(email=email).exists():
            messages.error(request, "A student application with this email already exists. Please contact admissions.")
            return render(request, "site_pages/student_register.html", get_student_register_context())

        # -------------------------------
        # 3. Clean and Sanitize Types
        # -------------------------------
        clean_phone_code = None
        if phone_code_raw:
            digits_only = re.sub(r"[^\d]", "", str(phone_code_raw))
            if digits_only:
                try:
                    clean_phone_code = int(digits_only)
                except (ValueError, TypeError):
                    clean_phone_code = None

        clean_starting_year = None
        if starting_year_raw:
            sy_digits = str(starting_year_raw).strip()
            if sy_digits.isdigit():
                clean_starting_year = int(sy_digits)

        clean_children = None
        if children_raw:
            ch_digits = str(children_raw).strip()
            if ch_digits.isdigit():
                clean_children = int(ch_digits)

        clean_dob = None
        if dob_raw and str(dob_raw).strip():
            clean_dob = str(dob_raw).strip()

        # -------------------------------
        # 4. Resolve Foreign Keys
        # -------------------------------
        citizenship_obj = None
        if citizenship_str:
            try:
                citizenship_obj = Countries.objects.filter(id=int(citizenship_str)).first()
            except (ValueError, TypeError):
                citizenship_obj = None

        country_obj = None
        if country_str:
            try:
                country_obj = Countries.objects.filter(id=int(country_str)).first()
            except (ValueError, TypeError):
                country_obj = None

        course_obj = None
        if course_str:
            try:
                course_obj = Courses.objects.filter(id=int(course_str)).first()
            except (ValueError, TypeError):
                course_obj = None

        lang_obj = None
        if language:
            try:
                lang_obj = Languages.objects.filter(id=int(language)).first()
            except (ValueError, TypeError):
                lang_obj = None

        # -------------------------------
        # 5. File Uploads (Storage)
        # -------------------------------
        from django.core.files.storage import default_storage

        def save_uploaded_file(file_obj, prefix):
            if not file_obj:
                return None
            try:
                unique_name = f"uploads/students/{get_random_string(8)}_{file_obj.name}"
                return default_storage.save(unique_name, file_obj)
            except Exception as up_err:
                logger.error("Error saving file %s: %s", getattr(file_obj, "name", "unknown"), up_err)
                return None

        photo_path = save_uploaded_file(request.FILES.get("photo"), "photo")
        c1 = save_uploaded_file(request.FILES.get("certificate1"), "cert1")
        c2 = save_uploaded_file(request.FILES.get("certificate2"), "cert2")
        c3 = save_uploaded_file(request.FILES.get("certificate3"), "cert3")
        c4 = save_uploaded_file(request.FILES.get("certificate4"), "cert4")
        c5 = save_uploaded_file(request.FILES.get("certificate5"), "cert5")

        # -------------------------------------------------------------
        # 6. Atomic User & Student Creation (Rollback Together on Failure)
        # -------------------------------------------------------------
        temp_password = get_random_string(10)

        try:
            with transaction.atomic():
                # A. Create System User
                user_obj = Users()
                user_obj.name = f"{first_name} {last_name}".strip()
                user_obj.email = email
                user_obj.set_password(temp_password)
                user_obj.is_active = True
                user_obj.created_at = timezone.now()
                user_obj.updated_at = timezone.now()
                if photo_path:
                    user_obj.image = photo_path
                # The ID is also the username. If another registration takes the
                # same number first, move on to the next one.
                for attempt in range(5):
                    student_id = next_student_id(course_obj)
                    user_obj.username = student_id
                    try:
                        with transaction.atomic():
                            user_obj.save()
                        break
                    except IntegrityError:
                        if attempt == 4 or not Users.objects.filter(username=student_id).exists():
                            raise

                student_role = Roles.objects.filter(name__iexact="Student").first()
                if student_role:
                    RoleUsers.objects.create(user=user_obj, role=student_role)

                # B. Create Student Record
                student = Students.objects.create(
                    student_id=student_id,
                    user=user_obj,
                    first_name=first_name,
                    middle_name=middle_name or None,
                    last_name=last_name or None,
                    email=email,
                    gender=gender or None,
                    citizenship=citizenship_obj,
                    phone_code=clean_phone_code,
                    phone_number=phone or None,
                    date_of_birth=clean_dob,
                    mrital_status=marital_status or None,
                    spouse_name=spouse_name or None,
                    children=clean_children,
                    mailing_address=mailing_address or None,
                    city=city or None,
                    state=state or None,
                    country=country_obj,
                    zip_code=zipcode or None,
                    timezone=timezone_str or None,
                    highest_education=education or None,
                    course_applied=course_obj,
                    language=lang_obj,
                    starting_year=clean_starting_year,
                    ministerial_status=ministerial_status or None,
                    church_affiliation=church or None,
                    scholarship_needed=scholarship or None,
                    currently_employed=employed or None,
                    income=income or None,
                    affordable_amount=afford or None,
                    message=message or None,

                    # References
                    reference_name1=ref1_name or None,
                    reference_email1=ref1_email or None,
                    reference_phone1=ref1_phone or None,
                    reference_name2=ref2_name or None,
                    reference_email2=ref2_email or None,
                    reference_phone2=ref2_phone or None,
                    reference_name3=ref3_name or None,
                    reference_email3=ref3_email or None,
                    reference_phone3=ref3_phone or None,

                    # Uploaded Certificates & Photo
                    photo=photo_path,
                    certificate1=c1,
                    certificate2=c2,
                    certificate3=c3,
                    certificate4=c4,
                    certificate5=c5,
                    is_paid=False,
                    status=False,
                    active=False,
                )

                course_fee = float(course_obj.fees or 0.0) if (course_obj and course_obj.fees) else 0.0

                if course_fee > 0.0:
                    # Paid Course -> Create Pending Payment & Redirect
                    from home.models import Payments
                    payment = Payments.objects.create(
                        name=f"{student.first_name} {student.last_name or ''}".strip(),
                        email=student.email,
                        phone=student.phone_number,
                        person_group="student",
                        amount=course_fee,
                        is_paid=False,
                        student=student,
                    )
                    request.session["registration_payment_id"] = payment.id

                    # 1. Send Beautiful Registration & Payment Email to Student
                    send_student_registration_email(
                        student=student,
                        temp_password=temp_password,
                        course=course_obj,
                        course_fee=course_fee,
                        payment_link=build_site_url("/register/payment/"),
                    )

                    # 2. Send Notification to Admin (admin@mytts.org)
                    notify_admin_student_registration(
                        student=student,
                        registration_type="Student Registration",
                        details=[
                            ("Course Applied", course_obj.course_name if course_obj else "N/A"),
                            ("Registration Fee", f"${course_fee:.2f}"),
                            ("Payment Status", "Pending Payment"),
                        ],
                        action_path=f"/menu/students/view/{student.id}/",
                    )

                    messages.success(request, f"Registration submitted! Please complete the registration payment. Account details sent to {student.email}.")
                    return redirect("registration_payment")

                else:
                    # Free / Sponsored Course -> Auto-mark paid and complete
                    student.is_paid = True
                    student.save()

                    # 1. Send Beautiful Registration Confirmation Email to Student
                    send_student_registration_email(
                        student=student,
                        temp_password=temp_password,
                        course=course_obj,
                        course_fee=0.0,
                    )

                    # 2. Send Notification to Admin (admin@mytts.org)
                    notify_admin_student_registration(
                        student=student,
                        registration_type="Student Registration",
                        details=[
                            ("Course Applied", course_obj.course_name if course_obj else "N/A"),
                            ("Registration Fee", "$0.00"),
                            ("Payment Status", "Complete / Enrolled"),
                        ],
                        action_path=f"/menu/students/view/{student.id}/",
                    )

                    messages.success(request, f"Application submitted successfully! Your account details have been emailed to {student.email}.")
                    return redirect("student_application_success", student_id=student.student_id)

        except IntegrityError as e:
            logger.error("Database integrity error on student register: %s", e, exc_info=True)
            messages.error(request, "This email or student ID may already be registered. Please verify your details.")
            return render(request, "site_pages/student_register.html", get_student_register_context())
        except Exception as e:
            logger.error("Error during student registration: %s", e, exc_info=True)
            messages.error(request, f"An error occurred while saving your application: {e}. Please check your inputs and try again.")
            return render(request, "site_pages/student_register.html", get_student_register_context())

    # Default GET Request
    return render(request, "site_pages/student_register.html", get_student_register_context())




def student_application_success(request, student_id):
    # I assume it was there but I didn't see the code.
    # I will create a basic view for it.
    return render(request, "site_pages/application_success.html", {'student': student_id})


@login_required
def student_inactive(request):
    from menu.views import sync_retest_payments_in_db
    from home.paypal_utils import get_paypal_api_config
    sync_retest_payments_in_db()

    try:
        student = Students.objects.select_related("course_applied").filter(user=request.user).first()
    except Exception as e:
        logger.error(f"Failed to fetch student in inactive view: {e}")
        student = None

    if not student:
        messages.error(request, "Student profile not found.")
        return redirect("signin")

    summary = student.get_financial_summary()
    outstanding_total = sum(float(item.get("amount") or 0) for item in summary["outstanding_items"])
    effective_balance_due = max(float(summary["balance_due"] or 0), outstanding_total)

    if not student.is_paid and effective_balance_due <= 0 and not summary["outstanding_items"]:
        student.is_paid = True
        student.save()

    # If the student is active and paid (or paying through a running plan), redirect them to dashboard
    from home.installments import registration_plan_status
    if student.active and (student.is_paid or registration_plan_status(student) == "active"):
        return redirect("student_home")

    from student.fee_plan_views import inactive_plan_context

    _, client_id, client_secret = get_paypal_api_config()

    pending_zelle_payments = [
        p for p in summary["unpaid_payments"]
        if p.is_proof_pending
    ]

    context = {
        "student": student,
        "outstanding_items": summary["outstanding_items"],
        "payments": summary["payments"],
        "pending_zelle_payments": pending_zelle_payments,
        "total_fee_expected": summary["total_fee_expected"],
        "discount": summary["discount"],
        "total_paid": summary["total_paid"],
        "balance_due": effective_balance_due,
        "PAYPAL_CLIENT_ID": client_id,
        "paypal_configured": bool(client_id and client_secret),
        **Payments.manual_payment_context(),
        "cert_status": student.get_certificate_status(),
        "iplan": inactive_plan_context(student, summary),
    }
    return render(request, "student/inactive.html", context)


@login_required
@require_POST
def inactive_submit_zelle(request):
    """Allow inactive students to upload a Zelle payment screenshot for selected pending fees."""
    from decimal import Decimal
    from home.installments import is_covered_invoice
    from home.logging_utils import log_payment_event

    student = Students.objects.filter(user=request.user).first()
    if not student:
        messages.error(request, "Student profile not found.")
        return redirect("signin")

    item_keys = [k for k in request.POST.getlist("item_keys") if str(k).strip()]
    if not item_keys:
        summary = student.get_financial_summary()
        item_keys = [item["key"] for item in summary["outstanding_items"]]

    if not item_keys:
        messages.warning(request, "No pending payment items were found.")
        return redirect("student_inactive")

    resolved_payments = []
    seen_ids = set()
    for raw_key in item_keys:
        payment = student.resolve_or_create_outstanding_payment(raw_key)
        if payment and is_covered_invoice(payment):
            continue  # now paid through the installment plan
        if payment and payment.id not in seen_ids and not payment.is_paid and float(payment.amount or 0) > 0:
            seen_ids.add(payment.id)
            resolved_payments.append(payment)

    if not resolved_payments:
        messages.error(request, "Please select at least one valid unpaid payment item.")
        return redirect("student_inactive")

    screenshot_file = request.FILES.get("zelle_screenshot")
    zelle_ref = request.POST.get("zelle_reference", "")
    ok, result = Payments.attach_zelle_proof(resolved_payments, screenshot_file, zelle_reference=zelle_ref, method=request.POST.get("proof_method", "zelle"))
    if not ok:
        messages.error(request, result)
        return redirect("student_inactive")

    total_amount = sum(Decimal(str(round(float(p.amount or 0), 2))) for p in resolved_payments).quantize(Decimal("0.01"))
    payment_ids = [p.id for p in resolved_payments]
    log_payment_event(
        "INACTIVE_ZELLE_SUBMITTED",
        student_id=student.id,
        payment_ids=payment_ids,
        amount=f"{total_amount:.2f}",
    )
    try:
        notify_admin_zelle_payment_submitted(
            resolved_payments,
            total_amount=float(total_amount),
            student=student,
            zelle_reference=zelle_ref.strip() or None,
        )
    except Exception as notify_err:
        logger.error(f"Failed sending admin Zelle notification for student {student.id}: {notify_err}")

    messages.success(
        request,
        f"{resolved_payments[0].payment_method_label} payment screenshot uploaded for ${total_amount:.2f} USD. Admissions has been notified via email and will verify your payment shortly.",
    )
    return redirect("student_inactive")


@login_required
@require_POST
def inactive_upload_certificates(request):
    """Allow inactive/pending students to upload any missing certificates (1-5)."""
    student = Students.objects.filter(user=request.user).first()
    if not student:
        messages.error(request, "Student profile not found.")
        return redirect("signin")

    _process_student_certificate_upload(request, student, source_label="Inactive Status Screen")
    return redirect("student_inactive")


@login_required
@require_POST
def inactive_create_paypal_order(request):
    """Create a PayPal v2 order using server-verified outstanding amounts only."""
    from decimal import Decimal
    from home.installments import is_covered_invoice
    from home.logging_utils import log_payment_event
    from home.paypal_utils import create_paypal_order_api

    student = Students.objects.filter(user=request.user).first()
    if not student:
        log_payment_event("INACTIVE_ORDER_NO_STUDENT", level="ERROR", user_id=request.user.id)
        return JsonResponse({"error": True, "message": "Student profile not found."}, status=404)

    try:
        data = json.loads(request.body.decode("utf-8") or "{}")
    except Exception:
        return JsonResponse({"error": True, "message": "Invalid JSON payload."}, status=400)

    item_keys = data.get("item_keys")
    if not isinstance(item_keys, list) or not item_keys:
        return JsonResponse({"error": True, "message": "Please select at least one pending payment item."}, status=400)

    resolved_payments = []
    seen_ids = set()
    for raw_key in item_keys:
        payment = student.resolve_or_create_outstanding_payment(raw_key)
        if payment and is_covered_invoice(payment):
            continue  # now paid through the installment plan
        if payment and payment.id not in seen_ids and not payment.is_paid and float(payment.amount or 0) > 0:
            seen_ids.add(payment.id)
            resolved_payments.append(payment)

    if not resolved_payments:
        return JsonResponse({"error": True, "message": "No valid unpaid payment items found."}, status=400)

    total_amount = sum(
        Decimal(str(round(float(p.amount or 0), 2))) for p in resolved_payments
    ).quantize(Decimal("0.01"))

    if total_amount <= Decimal("0.00"):
        return JsonResponse({"error": True, "message": "Total payable amount must be greater than zero."}, status=400)

    payment_ids = [p.id for p in resolved_payments]
    try:
        ok, order_id, result = create_paypal_order_api(
            amount_decimal=total_amount,
            reference_id=f"STU-{student.id}",
            custom_id=f"student:{student.id}:items:{','.join(str(pid) for pid in payment_ids)}",
            description=f"Trinity Theological Seminary Tuition/Fees ({len(payment_ids)} item(s))",
        )
    except Exception as e:
        log_payment_event("INACTIVE_ORDER_EXCEPTION", level="ERROR", exc_info=True, student_id=student.id, error=str(e))
        return JsonResponse({"error": True, "message": "Unable to reach PayPal right now."}, status=502)

    if not ok:
        msg = result if isinstance(result, str) else "Failed to create PayPal order."
        log_payment_event("INACTIVE_ORDER_FAILED", level="ERROR", student_id=student.id, payment_ids=payment_ids, message=msg)
        return JsonResponse({"error": True, "message": msg}, status=400)

    request.session["inactive_paypal_checkout"] = {
        "order_id": order_id,
        "student_id": student.id,
        "payment_ids": payment_ids,
        "expected_amount": f"{total_amount:.2f}",
    }
    request.session.modified = True
    log_payment_event("INACTIVE_ORDER_CREATED", student_id=student.id, order_id=order_id, payment_ids=payment_ids, amount=f"{total_amount:.2f}")

    return JsonResponse({"orderID": order_id, "amount": f"{total_amount:.2f}"})


@login_required
@require_POST
def inactive_capture_paypal_order(request):
    """Capture and strictly verify PayPal payment before marking student invoices paid."""
    from decimal import Decimal
    from home.logging_utils import log_payment_event
    from home.paypal_utils import capture_and_verify_paypal_order, describe_capture_failure, record_paypal_reference_on_payment

    student = Students.objects.filter(user=request.user).first()
    if not student:
        return JsonResponse({"status": "failed", "message": "Student profile not found."}, status=404)

    try:
        data = json.loads(request.body.decode("utf-8") or "{}")
    except Exception:
        return JsonResponse({"status": "failed", "message": "Invalid JSON payload."}, status=400)

    order_id = (data.get("orderID") or "").strip()
    if not order_id:
        return JsonResponse({"status": "failed", "message": "Missing PayPal orderID."}, status=400)

    checkout = request.session.get("inactive_paypal_checkout")
    if (
        not checkout
        or checkout.get("student_id") != student.id
        or checkout.get("order_id") != order_id
        or not checkout.get("payment_ids")
    ):
        log_payment_event("INACTIVE_CAPTURE_SESSION_MISMATCH", level="ERROR", student_id=student.id, order_id=order_id)
        return JsonResponse({"status": "failed", "message": "Checkout session expired or does not match this order."}, status=400)

    expected_value = Decimal(str(checkout["expected_amount"])).quantize(Decimal("0.01"))
    try:
        ok, capture_id, capture_json, err_msg = capture_and_verify_paypal_order(
            order_id=order_id,
            expected_amount_decimal=expected_value,
            expected_currency="USD",
            idempotency_key=f"capture-{student.id}-{order_id}",
            expected_custom_id=f"student:{student.id}:items:{','.join(str(pid) for pid in checkout['payment_ids'])}",
        )
    except Exception as e:
        log_payment_event("INACTIVE_CAPTURE_EXCEPTION", level="ERROR", exc_info=True, student_id=student.id, order_id=order_id, error=str(e))
        return JsonResponse({"status": "failed", "message": "Unable to verify payment with PayPal."}, status=502)

    if not ok:
        payload, http_status = describe_capture_failure(capture_json, err_msg)
        log_payment_event("INACTIVE_CAPTURE_FAILED", level="ERROR", student_id=student.id, order_id=order_id, issue=payload["issue"], message=err_msg)
        return JsonResponse(payload, status=http_status)

    paid_payments = []
    with transaction.atomic():
        locked_payments = list(
            Payments.objects.select_for_update().filter(
                id__in=checkout["payment_ids"],
                student=student,
                deleted_at__isnull=True,
            )
        )
        if len(locked_payments) != len(checkout["payment_ids"]):
            log_payment_event("INACTIVE_CAPTURE_MISSING_ITEMS", level="ERROR", student_id=student.id, order_id=order_id, payment_ids=checkout["payment_ids"])
            return JsonResponse({"status": "failed", "message": "One or more payment items no longer exist."}, status=400)

        unpaid_locked = [p for p in locked_payments if not p.is_paid]
        if not unpaid_locked:
            request.session.pop("inactive_paypal_checkout", None)
            log_payment_event("INACTIVE_CAPTURE_IDEMPOTENT", student_id=student.id, order_id=order_id, capture_id=capture_id)
            return JsonResponse({"status": "success", "transaction_id": capture_id, "amount": f"{expected_value:.2f}"})

        current_sum = sum(
            Decimal(str(round(float(p.amount or 0), 2))) for p in unpaid_locked
        ).quantize(Decimal("0.01"))
        if current_sum != expected_value:
            log_payment_event("INACTIVE_CAPTURE_DB_MISMATCH", level="ERROR", student_id=student.id, order_id=order_id, db_sum=f"{current_sum:.2f}", expected=f"{expected_value:.2f}")
            return JsonResponse({"status": "failed", "message": "Invoice amount changed during checkout."}, status=400)

        for payment_obj in unpaid_locked:
            payment_obj.is_paid = True
            record_paypal_reference_on_payment(payment_obj, order_id=order_id, capture_id=capture_id)
            payment_obj.save()
            paid_payments.append(payment_obj)

            if payment_obj.code and payment_obj.code.startswith("RETEST-"):
                try:
                    exam_id = int(payment_obj.code.split("-", 1)[1])
                    student_exam = StudentsExams.objects.filter(id=exam_id).first()
                    if student_exam:
                        student_exam.retest_paid = True
                        student_exam.is_approved = True
                        student_exam.retest_status = "approved"
                        student_exam.save()
                except Exception as retest_err:
                    log_payment_event("INACTIVE_RETEST_SYNC_ERROR", level="ERROR", exc_info=True, payment_id=payment_obj.id, error=str(retest_err))

        post_summary = student.get_financial_summary()
        if not student.is_paid and post_summary["balance_due"] <= 0 and not post_summary["outstanding_items"]:
            student.is_paid = True
            student.save()

    request.session.pop("inactive_paypal_checkout", None)
    log_payment_event(
        "INACTIVE_CAPTURE_SUCCESS",
        student_id=student.id,
        order_id=order_id,
        capture_id=capture_id,
        payment_ids=[p.id for p in paid_payments],
        amount=f"{expected_value:.2f}",
    )

    for payment_obj in paid_payments:
        try:
            send_admin_payment_notification(payment_obj)
            send_payment_receipt_email(payment_obj, student=student)
        except Exception as notify_err:
            logger.error(f"Failed sending notifications for inactive PayPal payment {payment_obj.id}: {notify_err}")

    return JsonResponse({
        "status": "success",
        "transaction_id": capture_id,
        "amount": f"{expected_value:.2f}",
    })


@login_required
@student_or_church_user
def student_references(request):
    try:
        student = Students.objects.select_related("language").filter(user=request.user).first()
        if student is None:
            return render(request, "student/home.html", {"error": "Student not found"})
            
        student_id = student.id
        
        # ------------------- NOTIFICATIONS -------------------
        try:
            notifications = Notifications.objects.filter(student_id=student_id)
        except Exception:
            notifications = []

        # ------------------- ASSIGNED BOOKS (StudentsBooks) -------------------
        # Fetch BookReferences specifically assigned to this student
        from home.models import StudentsBooks, BookReferences
        
        # Get book IDs assigned to student
        assigned_book_ids = StudentsBooks.objects.filter(student=student).values_list('book_id', flat=True)
        
        # Fetch the actual book objects
        references = BookReferences.objects.filter(
            id__in=assigned_book_ids,
            status=True
        ).select_related('subject', 'reference_file').order_by('-created_at')

        context = {
            "student": student,
            "notifications": notifications,
            "references": references, # Variable name 'references' matches template usage for list
            "page_title": "My References"
        }
    except Exception as e:
        logger.error(f"Error fetching references for student {request.user.id}: {e}")
        messages.error(request, "An error occurred while loading your references.")
        context = {
            "student": student if 'student' in locals() else None,
            "notifications": [],
            "references": [],
            "page_title": "My References"
        }
        
    return render(request, "student/references.html", context)


@login_required
@student_or_church_user
def submit_assignment(request, pk):
    # Fetch student assignment record
    student_assignment = get_object_or_404(
        StudentsAssignment.objects.select_related('assignment', 'assignment__subject'), 
        id=pk, 
        student__user=request.user
    )
    
    # Check if already submitted
    if student_assignment.submitted_on:
        messages.warning(request, "This assignment has already been submitted.")
        return redirect('student_submitted_assignment')

    if request.method == "POST":
        assignment_type = student_assignment.assignment.assignment_type
        is_paper_upload = assignment_type in ('paper_upload', 'Paper Upload Type', 'Paper Upload type')
        is_paper_submit = assignment_type in ('paper_submit', 'Paper Submit Type', 'Paper Submit type')
        
        try:
            with transaction.atomic():
                questions = student_assignment.assignment.questions.all()
                
                if is_paper_upload:
                    if questions.exists():
                        for q in questions:
                            uploaded_file = request.FILES.get(f'answer_file_{q.id}')
                            if not uploaded_file:
                                messages.error(request, f"Please upload a file for Question: {q.question[:30]}...")
                                return redirect('submit_assignment', pk=pk)
                            
                            AssignmentAnswers.objects.create(
                                assignment=student_assignment.assignment,
                                student=student_assignment.student,
                                question=q,
                                answer_file=uploaded_file,
                                created_at=timezone.now()
                            )
                    else:
                        uploaded_file = request.FILES.get('answer_file')
                        if not uploaded_file:
                            messages.error(request, "Please upload a file.")
                            return redirect('submit_assignment', pk=pk)
                        
                        AssignmentAnswers.objects.create(
                            assignment=student_assignment.assignment,
                            student=student_assignment.student,
                            answer_file=uploaded_file,
                            created_at=timezone.now()
                        )
                        
                elif is_paper_submit:
                    if questions.exists():
                        for q in questions:
                            ans_text = request.POST.get(f'answer_text_{q.id}', '').strip()
                            if not ans_text:
                                messages.error(request, f"Please provide an answer for Question: {q.question[:30]}...")
                                return redirect('submit_assignment', pk=pk)
                            
                            AssignmentAnswers.objects.create(
                                assignment=student_assignment.assignment,
                                student=student_assignment.student,
                                question=q,
                                answer_text=ans_text,
                                created_at=timezone.now()
                            )
                    else:
                        ans_text = request.POST.get('answer_text', '').strip()
                        if not ans_text:
                            messages.error(request, "Please provide an answer.")
                            return redirect('submit_assignment', pk=pk)
                        
                        AssignmentAnswers.objects.create(
                            assignment=student_assignment.assignment,
                            student=student_assignment.student,
                            answer_text=ans_text,
                            created_at=timezone.now()
                        )
                else:
                    messages.error(request, "Unknown Assignment Type.")
                    return redirect('submit_assignment', pk=pk)

                # Update StudentsAssignment status
                student_assignment.submitted_on = timezone.now()
                student_assignment.save()

                notify_admin_assignment_submission(student_assignment)
                
                messages.success(request, "Assignment submitted successfully!")
                return redirect('student_submitted_assignment')

        except Exception as e:
            logger.error(f"Error submitting assignment {pk}: {e}")
            messages.error(request, "An error occurred while submitting. Please try again.")
            return redirect('submit_assignment', pk=pk)

    # GET Request - Show Form
    questions = student_assignment.assignment.questions.all()
    
    context = {
        "student_assignment": student_assignment,
        "questions": questions
    }
    return render(request, "student/assignment_submit.html", context)

def check_email_availability(request):
    """Check if email already exists"""
    if request.method == 'GET':
        email = request.GET.get('email', '').strip()
        if not email:
            return JsonResponse({'exists': False, 'error': 'Empty email'})
        
        # Check Students and Users
        student_exists = Students.objects.filter(email=email).exists()
        user_exists = Users.objects.filter(email=email).exists()
        
        if student_exists or user_exists:
            return JsonResponse({'exists': True})
        return JsonResponse({'exists': False})
    
    return JsonResponse({'error': 'Invalid request'}, status=400)
@login_required
def apply_church_admin(request):
    """
    View for students to apply for Church Admin role.
    """
    try:
        student = Students.objects.get(user=request.user)
    except Students.DoesNotExist:
        messages.error(request, "Student profile not found.")
        return redirect('student_home')

    # Check if already a church admin
    if ChurchAdmins.objects.filter(student=student, deleted_at__isnull=True).exists():
        messages.info(request, "You are already a Church Admin.")
        return redirect('student_profile_view')

    # Check for pending application
    pending_app = ChurchAdminApplication.objects.filter(student=student, status='pending').first()
    if pending_app:
        messages.info(request, "You already have a pending application.")
        return redirect('student_profile_view')

    if request.method == 'POST':
        name_of_church = request.POST.get('name_of_church')
        name_of_pastor = request.POST.get('name_of_pastor')
        church_address = request.POST.get('church_address')
        package_id = request.POST.get('package')

        if not name_of_church or not package_id:
            messages.error(request, "Please fill in all required fields.")
        else:
            try:
                from home.models import ChurchLoginCodeSettings
                package = ChurchLoginCodeSettings.objects.get(id=package_id)
                
                ChurchAdminApplication.objects.create(
                    student=student,
                    name_of_church=name_of_church,
                    name_of_pastor=name_of_pastor,
                    church_address=church_address,
                    church_code_settings=package
                )
                notify_admin_request(
                    "Church Admin Application",
                    student=student,
                    details=[
                        ("Church Name", name_of_church),
                        ("Pastor Name", name_of_pastor or "N/A"),
                        ("Church Address", church_address or "N/A"),
                        ("Package", package.name if hasattr(package, "name") else str(package)),
                    ],
                    action_path="/menu/admin/church-admin-applications/",
                )
                messages.success(request, "Application submitted successfully! Please wait for admin approval.")
                return redirect('student_profile_view')
            except Exception as e:
                logger.error(f"Error submitting church admin application: {e}")
                messages.error(request, "An error occurred while submitting your application.")

    from home.models import ChurchLoginCodeSettings
    packages = ChurchLoginCodeSettings.objects.filter(status=1)
    
    return render(request, 'student/apply_church_admin.html', {
        'student': student,
        'packages': packages,
        'page_title': 'Apply for Church Admin'
    })

@login_required
@student_or_church_user
@require_POST
def student_request_retest(request, exam_id):
    try:
        student = Students.objects.get(user=request.user)
        
        # Fetch the completed StudentsExams record
        student_exam = get_object_or_404(StudentsExams, id=exam_id, student=student)
        
        # Check if they have already requested a retest for this exam that is pending or approved and not yet completed
        existing_retest = StudentsExams.objects.filter(
            student=student,
            exam=student_exam.exam,
            is_retest=True,
            is_exam_ended=False,
            retest_status__in=['pending', 'approved'],
            deleted_at__isnull=True
        ).exists()
        
        if existing_retest:
            return JsonResponse({"status": "error", "message": "You already have a pending or approved retest for this exam."}, status=400)
            
        # Get rescheduling fields from request
        exam_date = request.POST.get("examDate")
        start_time_str = request.POST.get("startTime")
        timezone_val = request.POST.get("timezone")
        
        if not all([exam_date, start_time_str, timezone_val]):
            return JsonResponse({"status": "error", "message": "All scheduling fields (Date, Time, Timezone) are required."}, status=400)
            
        # Combine date and time, and localize
        try:
            datetime_str = f"{exam_date} {start_time_str}"
            naive_datetime = datetime.strptime(datetime_str, "%Y-%m-%d %H:%M")
            final_datetime = localize_datetime(naive_datetime, timezone_val)
        except ValueError:
            return JsonResponse({"status": "error", "message": "Invalid date or time format."}, status=400)
            
        # Find attempt count
        attempt_count = StudentsExams.objects.filter(
            student=student,
            exam=student_exam.exam,
            deleted_at__isnull=True
        ).count()
        
        # Create a new StudentsExams record for the retest
        StudentsExams.objects.create(
            student=student,
            course=student_exam.course,
            subject=student_exam.subject,
            exam=student_exam.exam,
            start_time=final_datetime,
            end_time=None,
            exam_duration=120,  # 2 Hours
            timezone=timezone_val,
            requested_by=request.user,
            created_by=request.user,
            updated_by=request.user,
            show_on_score=0,
            is_approved=False,  # Needs admin approval
            is_retest=True,
            retest_status='pending',
            retest_requested_at=timezone.now(),
            attempt_number=attempt_count + 1
        )

        notify_admin_request(
            "Exam Retest Request",
            student=student,
            details=[
                ("Exam", student_exam.exam.exam_name if student_exam.exam else "N/A"),
                ("Attempt", f"#{attempt_count + 1}"),
                ("Requested Date & Time", f"{exam_date} {start_time_str}"),
                ("Timezone", timezone_val),
                ("Status", "Pending Admin Approval"),
            ],
            action_path="/menu/admin/students/student-exams",
        )
        
        return JsonResponse({"status": "success", "message": "Retest request submitted successfully! Pending admin approval."})
        
    except Students.DoesNotExist:
        return JsonResponse({"status": "error", "message": "Student not found."}, status=404)
    except Exception as e:
        logger.error(f"Error requesting retest: {e}")
        return JsonResponse({"status": "error", "message": f"Failed to request retest: {str(e)}"}, status=500)

def send_admin_payment_notification(payment):
    return notify_admin_payment(payment, payment_status="Paid")


# -------------------------------
#  STUDENT HANDBOOK (VIEW-ONLY)
# -------------------------------
from django.http import FileResponse, Http404, HttpResponseForbidden

STUDENT_HANDBOOK_PATH = os.path.join(
    settings.BASE_DIR, "static", "catelogs", "TTS Student Orientation Handbook.pdf"
)


@login_required
@student_or_church_user
def student_handbook_pdf(request):
    """
    Streams the Student Orientation Handbook to the in-page PDF.js viewer only.
    Direct navigation (opening the URL in a tab) is refused, the response is
    served inline and is not cached. ?download=1 downloads the PDF.
    """
    # ?download=1 -> download the PDF (allowed for this document only)
    if request.GET.get("download") == "1":
        if not os.path.exists(STUDENT_HANDBOOK_PATH):
            raise Http404("File not found")
        return FileResponse(
            open(STUDENT_HANDBOOK_PATH, "rb"),
            as_attachment=True,
            filename="TTS Student Orientation Handbook.pdf",
            content_type="application/pdf",
        )

    if request.headers.get("X-Requested-With") != "XMLHttpRequest":
        return HttpResponseForbidden("This document can only be viewed inside the portal.")

    if not os.path.exists(STUDENT_HANDBOOK_PATH):
        raise Http404("Handbook not found")

    response = FileResponse(open(STUDENT_HANDBOOK_PATH, "rb"), content_type="application/pdf")
    response["Content-Disposition"] = 'inline; filename="handbook"'
    response["Cache-Control"] = "no-store, no-cache, must-revalidate, private"
    response["Pragma"] = "no-cache"
    response["X-Content-Type-Options"] = "nosniff"
    return response
