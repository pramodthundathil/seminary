"""
Admin notifications and dashboard quick-access counts.

Notifications are not stored: they are derived from live data (new applications, pending requests,
payment proofs, payments received, submissions). Each one has a stable `key` (e.g. "student:12"),
and AdminNotificationRead records which keys an admin has opened, so read/unread survives reloads.
The feed is bounded (recent window, a cap per source) so it stays cheap on every admin page.
"""
from datetime import timedelta

from django.urls import reverse
from django.utils import timezone

WINDOW_DAYS = 30            # notifications older than this drop off the feed
PER_SOURCE = 60             # newest items taken from each source
DROPDOWN_SIZE = 8           # items shown under the bell

# kind -> (label, badge css class, permission)
KINDS = {
    "application": ("New application", "badge-new", "list-students"),
    "subject": ("Subject request", "badge-warn", "manage-subject-assignments"),
    "book": ("Book request", "badge-warn", "manage-book-assignments"),
    "exam_request": ("Exam request", "badge-alert", "manage-exam-assignment"),
    "exam_submitted": ("Exam submitted", "badge-info", "manage-exam-assignment"),
    "assignment_submitted": ("Assignment submitted", "badge-info", "manage-assignment-assignment"),
    "proof": ("Payment proof", "badge-warn", "manage-payments"),
    "payment": ("Payment Received", "badge-ok", "manage-payments"),
}

# Dashboard quick access: section -> (label, icon, url name, permission)
SECTIONS = {
    "students": ("All Students", "fa-user-graduate", "student_list", "list-students"),
    "exams": ("Exam Submissions", "fa-file-signature", "student_submitted_exams_list", "manage-exam-assignment"),
    "assignments": ("Assignment Submissions", "fa-tasks", "student_submitted_assignment_list", "manage-assignment-assignment"),
    "payments": ("Payments", "fa-credit-card", "payments_list", "manage-payments"),
}


def _permissions(user):
    """
    Permission names this admin holds. Same rule as the sidebar (menu/templatetags/admin_tags.py):
    the "Admin" role has everything, any other role only what Roles & Permissions grants it.
    The Django superuser flag is deliberately ignored, as the sidebar ignores it.
    """
    from home.models import RoleHasPermissions
    wanted = {k[2] for k in KINDS.values()} | {s[3] for s in SECTIONS.values()}
    role_user = user.user_roles.select_related("role").first() if hasattr(user, "user_roles") else None
    role = role_user.role if role_user else None
    if not role:
        return set()
    if role.name == "Admin":
        return wanted
    return set(RoleHasPermissions.objects.filter(role=role, permission__name__in=wanted).values_list("permission__name", flat=True))


def build_feed(user, kinds=None):
    """All notifications this admin may see, newest first. Each item is a dict."""
    from home.installments import with_registration_paid
    from home.models import Payments, Students, StudentsAssignment, StudentsBooks, StudentsExams, StudentsSubjects

    allowed = _permissions(user)
    since = timezone.now() - timedelta(days=WINDOW_DAYS)
    want = lambda kind: KINDS[kind][2] in allowed and (not kinds or kind in kinds)
    items = []

    def add(kind, key, title, url, at, badge=None, badge_class=None):
        label, css, _ = KINDS[kind]
        items.append({"kind": kind, "key": key, "title": title, "url": url, "at": at,
                      "badge": badge or label, "badge_class": badge_class or css})

    if want("application"):
        for s in with_registration_paid(Students.objects.filter(status=False, created_at__gte=since)).order_by("-created_at")[:PER_SOURCE]:
            badge, css = ("New application", "badge-new") if s.is_paid else (
                ("New application · plan", "badge-new") if s.registration_settled else ("New application · unpaid", "badge-alert"))
            add("application", f"student:{s.id}", f"{s.first_name} {s.last_name or ''}".strip() + " registered",
                reverse("student_detail", args=[s.id]), s.created_at, badge, css)

    if want("subject"):
        for r in StudentsSubjects.objects.filter(is_approved=False, deleted_at__isnull=True, created_at__gte=since).select_related("student", "subject").order_by("-created_at")[:PER_SOURCE]:
            add("subject", f"subject:{r.id}", f"{r.student.first_name}: {r.subject.subject_name if r.subject else 'subject'}",
                reverse("student_subjects_list") + "?status=pending", r.created_at)

    if want("book"):
        for r in StudentsBooks.objects.filter(is_approved=False, deleted_at__isnull=True, created_at__gte=since).select_related("student", "book").order_by("-created_at")[:PER_SOURCE]:
            add("book", f"book:{r.id}", f"{r.student.first_name}: {r.book.title if r.book else 'book'}",
                reverse("student_books_list") + "?status=pending", r.created_at)

    exams = StudentsExams.objects.filter(deleted_at__isnull=True).select_related("student", "exam")
    if want("exam_request"):
        for r in exams.filter(is_approved=False, created_at__gte=since).order_by("-created_at")[:PER_SOURCE]:
            add("exam_request", f"exam:{r.id}", f"{r.student.first_name}: {r.exam.exam_name}",
                reverse("student_exams_list"), r.created_at)
    if want("exam_submitted"):
        for r in exams.filter(is_exam_ended=True, updated_at__gte=since).order_by("-updated_at")[:PER_SOURCE]:
            add("exam_submitted", f"examdone:{r.id}", f"{r.student.first_name} {r.student.last_name or ''}".strip() + f" finished {r.exam.exam_name}",
                reverse("view_answer_sheet", args=[r.id]), r.updated_at)

    if want("assignment_submitted"):
        for r in StudentsAssignment.objects.filter(deleted_at__isnull=True, submitted_on__gte=since).select_related("student", "assignment").order_by("-submitted_on")[:PER_SOURCE]:
            add("assignment_submitted", f"assign:{r.id}", f"{r.student.first_name} {r.student.last_name or ''}".strip() + f" submitted {r.assignment}",
                reverse("view_assignment_answer_sheet", args=[r.id]), r.submitted_on)

    if want("proof") or want("payment"):
        pay_url = lambda p: (reverse("student_detail", args=[p.student_id]) + "#fee") if p.student_id else reverse("payments_view", args=[p.id])
        who = lambda p: f"{p.name or 'Payer'} ({(p.person_group or 'guest').title()})"
        live = Payments.objects.filter(deleted_at__isnull=True)
        if want("proof"):
            proofs = (live.filter(is_paid=False, zelle_submitted_at__gte=since,
                                  payment_method__in=[k for k, _ in Payments.MANUAL_PROOF_METHOD_CHOICES])
                      .exclude(zelle_screenshot__in=("", None)).order_by("-zelle_submitted_at")[:PER_SOURCE])
            for p in proofs:
                add("proof", f"proof:{p.id}:{int(p.zelle_submitted_at.timestamp())}", f"{who(p)}: ${p.amount:,.2f} awaiting verification",
                    pay_url(p), p.zelle_submitted_at, f"{p.payment_method_label} Proof Pending")
        if want("payment"):
            for p in live.filter(is_paid=True, updated_at__gte=timezone.now() - timedelta(days=7)).order_by("-updated_at")[:PER_SOURCE]:
                add("payment", f"paid:{p.id}", f"{who(p)}: ${float(p.amount or 0):,.2f} ({p.payment_method_label})",
                    pay_url(p), p.updated_at)

    epoch = timezone.now() - timedelta(days=36500)
    items.sort(key=lambda i: i["at"] or epoch, reverse=True)
    return items


def mark_unread(user, items):
    """Set item["unread"] on each item for this admin; return the number unread."""
    from home.models import AdminNotificationRead
    if not items:
        return 0
    read = set(AdminNotificationRead.objects.filter(user=user, key__in=[i["key"] for i in items]).values_list("key", flat=True))
    for i in items:
        i["unread"] = i["key"] not in read
    return sum(1 for i in items if i["unread"])


def set_read(user, keys, read=True):
    from home.models import AdminNotificationRead
    keys = [k for k in dict.fromkeys(keys) if k][:1000]
    if read:
        AdminNotificationRead.objects.bulk_create([AdminNotificationRead(user=user, key=k) for k in keys], ignore_conflicts=True)
    else:
        AdminNotificationRead.objects.filter(user=user, key__in=keys).delete()


def bell_context(user):
    """Bell badge (unread count) and the few newest notifications for the top bar."""
    items = build_feed(user)
    unread = mark_unread(user, items)
    return {"admin_notif_items": items[:DROPDOWN_SIZE], "admin_notif_unread": unread, "admin_notif_total": len(items)}


# ------------------------------------------------------------------------------
# Dashboard quick access
# ------------------------------------------------------------------------------

def quick_access(user):
    """Buttons for the dashboard with the number of items new since this admin last opened each section."""
    from django.db.models import Q
    from home.models import AdminSectionSeen, Payments, Students, StudentsAssignment, StudentsExams

    allowed = _permissions(user)
    seen = dict(AdminSectionSeen.objects.filter(user=user).values_list("section", "seen_at"))
    default_since = timezone.now() - timedelta(days=7)    # never opened: count the last week
    counts = {
        "students": lambda t: Students.objects.filter(created_at__gt=t).count(),
        "exams": lambda t: StudentsExams.objects.filter(deleted_at__isnull=True, is_exam_ended=True, updated_at__gt=t).count(),
        "assignments": lambda t: StudentsAssignment.objects.filter(deleted_at__isnull=True, submitted_on__gt=t).count(),
        "payments": lambda t: Payments.objects.filter(deleted_at__isnull=True).filter(
            Q(is_paid=True, updated_at__gt=t) | Q(is_paid=False, zelle_submitted_at__gt=t)).count(),
    }
    buttons = []
    for key, (label, icon, _url, perm) in SECTIONS.items():
        if perm in allowed:
            buttons.append({"key": key, "label": label, "icon": icon,
                            "url": reverse("admin_quick_access", args=[key]),
                            "new": counts[key](seen.get(key) or default_since)})
    return buttons


def can_open_section(user, section):
    entry = SECTIONS.get(section)
    return bool(entry) and entry[3] in _permissions(user)


def mark_section_seen(user, section):
    from home.models import AdminSectionSeen
    AdminSectionSeen.objects.update_or_create(user=user, section=section, defaults={"seen_at": timezone.now()})
