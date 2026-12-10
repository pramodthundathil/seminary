from datetime import timedelta
from decimal import Decimal
import json
from unittest.mock import Mock, patch

from django.conf import settings
from django.core import mail
from django.core.cache import cache
from django.template import TemplateDoesNotExist
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from home.emails import get_admin_emails, send_admin_notification
from home.models import (
    Assignments,
    Branches,
    ChurchAdminApplication,
    ChurchAdmins,
    ChurchLoginCodeSettings,
    Contacts,
    Countries,
    Courses,
    DescriptiveQuestions,
    Exams,
    Languages,
    ObjectiveQuestions,
    Payments,
    Qualifications,
    ReferenceForm,
    RoleUsers,
    Roles,
    Students,
    StudentsAssignment,
    StudentsExams,
    StudentsSubjects,
    Subjects,
    Support,
    Users,
)
from student.views import send_admin_payment_notification


class FakePayPal:
    """
    In-memory stand-in for the PayPal REST API used by home.paypal_utils.
    Patches requests.post (OAuth token) and requests.request (orders/capture/webhook verify).
    """

    def __init__(self, webhook_verification="SUCCESS"):
        self.orders = {}
        self.capture_overrides = {}
        self.webhook_verification = webhook_verification
        self.calls = []
        self._next_id = 1

    def add_order(self, order_id, custom_id, amount, status="APPROVED"):
        self.orders[order_id] = {
            "id": order_id,
            "status": status,
            "purchase_units": [{
                "custom_id": custom_id,
                "amount": {"currency_code": "USD", "value": str(amount)},
            }],
        }
        return order_id

    def set_capture(self, order_id, status_code, body):
        self.capture_overrides[order_id] = (status_code, body)

    @staticmethod
    def _resp(status_code, body):
        r = Mock(status_code=status_code)
        r.json.return_value = body
        r.text = json.dumps(body)
        return r

    def post(self, url, **kwargs):
        self.calls.append(("POST", url, kwargs))
        return self._resp(200, {"access_token": "tok_test", "expires_in": 32400})

    def request(self, method, url, json=None, headers=None, timeout=None):
        self.calls.append((method, url, {"json": json, "headers": headers}))
        path = url.split("paypal.com", 1)[1]
        if path == "/v1/notifications/verify-webhook-signature":
            return self._resp(200, {"verification_status": self.webhook_verification})
        if method == "POST" and path == "/v2/checkout/orders":
            order_id = f"FAKE-ORDER-{self._next_id}"
            self._next_id += 1
            unit = json["purchase_units"][0]
            self.add_order(order_id, unit["custom_id"], unit["amount"]["value"])
            return self._resp(201, {"id": order_id, "status": "CREATED"})
        parts = path.strip("/").split("/")  # v2 checkout orders {id} [capture]
        order_id = parts[3]
        order = self.orders.get(order_id)
        if order is None:
            return self._resp(404, {"name": "RESOURCE_NOT_FOUND"})
        if method == "GET":
            return self._resp(200, order)
        if order_id in self.capture_overrides:
            return self._resp(*self.capture_overrides[order_id])
        unit = order["purchase_units"][0]
        order["status"] = "COMPLETED"
        unit["payments"] = {"captures": [{
            "id": f"CAP-{order_id}",
            "status": "COMPLETED",
            "custom_id": unit["custom_id"],
            "amount": dict(unit["amount"]),
        }]}
        return self._resp(201, order)

    def patch(self):
        from contextlib import ExitStack
        stack = ExitStack()
        stack.enter_context(patch("home.paypal_utils.requests.post", side_effect=self.post))
        stack.enter_context(patch("home.paypal_utils.requests.request", side_effect=self.request))
        return stack


@override_settings(
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    ADMIN_EMAIL="admin@mytts.org",
    DEFAULT_FROM_EMAIL="mytrinitytheologicalseminary@gmail.com",
    SITE_URL="https://mytts.org/",
)

class AdminEmailNotificationSystemTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = Client()
        mail.outbox = []

        self.role_student = Roles.objects.create(name="Student", guard_name="web")
        self.role_church_user = Roles.objects.create(name="Church User", guard_name="web")
        self.role_admin = Roles.objects.create(name="Admin", guard_name="web")

        # Admin user (created first so created_by/updated_by FKs can reference it)
        self.admin_user = Users.objects.create(
            name="Super Admin",
            email="admin@mytts.org",
            username="superadmin",
            is_active=True,
            is_staff=True,
            is_superuser=True,
        )
        self.admin_user.set_password("secret123")
        self.admin_user.save()
        RoleUsers.objects.create(user=self.admin_user, role=self.role_admin)

        now = timezone.now()
        self.language = Languages.objects.create(
            language_name="English",
            status=True,
            created_by=self.admin_user,
            updated_by=self.admin_user,
        )
        self.country = Countries.objects.create(
            sortname="US", name="United States", phonecode=1, created_at=now
        )
        self.qualification = Qualifications.objects.create(
            qualification_name="Bachelor",
            display_order=1,
            status=True,
            created_by=self.admin_user,
            updated_by=self.admin_user,
        )
        self.branch = Branches.objects.create(
            branch_name="Main Branch",
            branch_code="MAIN",
            is_associate_degree=True,
            status=True,
            created_by=self.admin_user,
            updated_by=self.admin_user,
        )
        self.course_paid = Courses.objects.create(
            course_code="BTH",
            course_name="Bachelor of Theology",
            highest_qualification=self.qualification,
            credit_hours=110,
            fees=150.0,
            status=1,
            created_by=self.admin_user,
            updated_by=self.admin_user,
        )
        self.course_free = Courses.objects.create(
            course_code="FREE",
            course_name="Free Certificate",
            highest_qualification=self.qualification,
            credit_hours=20,
            fees=0.0,
            status=1,
            created_by=self.admin_user,
            updated_by=self.admin_user,
        )
        self.package = ChurchLoginCodeSettings.objects.create(
            name="Starter Church Package",
            branches=self.branch,
            max_user_no=10,
            amount=50.0,
            expired_in_days="365",
            status=1,
        )

        # Active paid student
        self.student_user = Users.objects.create(
            name="John Student",
            email="john.student@example.com",
            username="john.student@example.com",
            is_active=True,
        )
        self.student_user.set_password("secret123")
        self.student_user.save()
        RoleUsers.objects.create(user=self.student_user, role=self.role_student)
        self.student = Students.objects.create(
            student_id="TTSBTH0001",
            user=self.student_user,
            first_name="John",
            last_name="Student",
            email="john.student@example.com",
            timezone="UTC",
            language=self.language,
            course_applied=self.course_paid,
            country=self.country,
            citizenship=self.country,
            phone_number="1234567890",
            status=True,
            active=True,
            is_paid=True,
        )

        # Church admin + church user
        self.ca_user = Users.objects.create(
            name="Pastor Admin",
            email="pastor@church.org",
            username="pastor@church.org",
            is_active=True,
        )
        self.ca_user.set_password("secret123")
        self.ca_user.save()
        self.ca_student = Students.objects.create(
            student_id="CHAB001",
            user=self.ca_user,
            first_name="Pastor",
            last_name="Admin",
            email="pastor@church.org",
            timezone="UTC",
            language=self.language,
            status=True,
            active=True,
            is_paid=True,
        )
        self.church_admin = ChurchAdmins.objects.create(
            student=self.ca_student,
            name_of_church="Grace Chapel",
            name_of_paster="Pastor Admin",
            church_code=self.package,
            code="GRACE1",
            amount=50.0,
            max_user_no=10,
            current_user_no=2,
            is_paid=True,
        )

        self.church_user = Users.objects.create(
            name="Mary Church",
            email="mary.church@example.com",
            username="mary.church@example.com",
            church_admin=self.church_admin,
            is_active=True,
        )
        self.church_user.set_password("secret123")
        self.church_user.save()
        RoleUsers.objects.create(user=self.church_user, role=self.role_church_user)
        self.church_student = Students.objects.create(
            student_id="CHUB001",
            user=self.church_user,
            first_name="Mary",
            last_name="Church",
            email="mary.church@example.com",
            timezone="UTC",
            language=self.language,
            status=True,
            active=True,
            is_paid=True,
        )

        # Subject, Exam, Assignment
        self.subject = Subjects.objects.create(
            subject_code="BIB101",
            subject_name="Biblical Foundations",
            branches=self.branch,
            no_of_exams=1,
            class_hours=Decimal("10.00"),
            fees=25.0,
            created_by=self.admin_user,
            updated_by=self.admin_user,
        )
        self.other_subject = Subjects.objects.create(
            subject_code="THE201",
            subject_name="Systematic Theology",
            branches=self.branch,
            no_of_exams=1,
            class_hours=Decimal("10.00"),
            fees=30.0,
            created_by=self.admin_user,
            updated_by=self.admin_user,
        )
        StudentsSubjects.objects.create(
            student=self.student,
            subject=self.subject,
            is_approved=True,
            created_by=self.admin_user,
            updated_by=self.admin_user,
        )

        self.exam = Exams.objects.create(
            code="EX101",
            exam_name="Foundations Midterm",
            exam_type="objective",
            subject=self.subject,
            created_by=self.admin_user,
            updated_by=self.admin_user,
        )
        self.obj_q = ObjectiveQuestions.objects.create(
            exam=self.exam,
            question="Who led the Israelites out of Egypt?",
            option1="Moses",
            option2="David",
            option3="Noah",
            option4="Abraham",
            answer_option="option1",
            marks=10,
            created_by=self.admin_user,
            updated_by=self.admin_user,
        )
        self.desc_q = DescriptiveQuestions.objects.create(
            exam=self.exam,
            question="Summarize Genesis 1.",
            mark=20,
            created_by=self.admin_user,
            updated_by=self.admin_user,
        )

        self.assignment = Assignments.objects.create(
            code="ASN101",
            assignment_name="Hermeneutics Essay",
            assignment_type="paper_submit",
            subject=self.subject,
            total_score=100,
            created_by=self.admin_user,
            updated_by=self.admin_user,
        )

    def _admin_emails(self):
        return [m for m in mail.outbox if "admin@mytts.org" in m.to]

    def _mock_recaptcha_ok(self):
        resp = Mock()
        resp.json.return_value = {"success": True}
        return resp

    def test_settings_and_helper_defaults(self):
        self.assertEqual(settings.ADMIN_EMAIL, "admin@mytts.org")
        self.assertEqual(get_admin_emails(), ["admin@mytts.org"])
        from home.emails import build_site_url
        self.assertEqual(settings.SITE_URL, "https://mytts.org/")
        self.assertEqual(build_site_url("/signin/"), "https://mytts.org/signin/")
        self.assertEqual(build_site_url("http://127.0.0.1:8000/register/payment/"), "https://mytts.org/register/payment/")

        ok = send_admin_notification(
            subject="Test Subject",
            title="Test Title",
            summary="Summary <script>alert(1)</script>",
            details=[("Field", "Value & <tag>")],
            action_path="/menu/admin/dashboard",
        )
        self.assertTrue(ok)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["admin@mytts.org"])
        self.assertEqual(mail.outbox[0].from_email, "mytrinitytheologicalseminary@gmail.com")
        self.assertIn("&lt;script&gt;", mail.outbox[0].alternatives[0][0])

    def test_helper_resilience_on_smtp_failure(self):
        with patch("home.emails.send_mail", side_effect=RuntimeError("SMTP down")):
            ok = send_admin_notification("Test", "Title", "Summary")
        self.assertFalse(ok)

    def test_student_registration_paid_and_free_send_admin_email(self):
        # Paid course registration
        res = self.client.post(
            reverse("signup_student"),
            {
                "first_name": "Alice",
                "last_name": "Paid",
                "email": "alice.paid@example.com",
                "gender": "Female",
                "phone_code": "1",
                "phone_number": "5550001111",
                "date_of_birth": "1998-01-15",
                "timezone": "UTC",
                "course_applied": self.course_paid.id,
                "language": self.language.id,
                "country": self.country.id,
                "citizenship": self.country.id,
            },
        )
        self.assertEqual(res.status_code, 302)
        admin_msgs = self._admin_emails()
        self.assertEqual(len(admin_msgs), 1)
        self.assertIn("Alice Paid", admin_msgs[0].subject)
        self.assertIn("Pending Payment", admin_msgs[0].body)

        # Free course registration
        mail.outbox = []
        res2 = self.client.post(
            reverse("signup_student"),
            {
                "first_name": "Bob",
                "last_name": "Free",
                "email": "bob.free@example.com",
                "gender": "Male",
                "phone_code": "1",
                "phone_number": "5550002222",
                "date_of_birth": "1997-02-20",
                "timezone": "UTC",
                "course_applied": self.course_free.id,
                "language": self.language.id,
                "country": self.country.id,
                "citizenship": self.country.id,
            },
        )
        self.assertEqual(res2.status_code, 302)
        admin_msgs2 = self._admin_emails()
        self.assertEqual(len(admin_msgs2), 1)
        self.assertIn("Bob Free", admin_msgs2[0].subject)
        self.assertNotIn("contact@byteboot.in", str(admin_msgs2[0].to))

    @patch("home.views.requests.post")
    def test_guest_and_church_registrations_send_admin_email(self, mock_post):
        mock_post.return_value = self._mock_recaptcha_ok()

        # Guest registration
        res = self.client.post(
            reverse("guest_register"),
            {
                "first_name": "Gary",
                "last_name": "Guest",
                "email": "gary.guest@example.com",
                "phone_code": "1",
                "phone_number": "5551112222",
                "date_of_birth": "1995-05-05",
                "gender": "Male",
                "mailing_address": "123 Main St",
                "city": "Dallas",
                "state": "TX",
                "country": self.country.id,
                "zipcode": "75001",
                "timezone": "UTC",
                "language": self.language.id,
                "church_affiliation": "Hope Church",
                "associate_degree": self.branch.id,
                "g-recaptcha-response": "ok",
            },
        )
        self.assertEqual(res.status_code, 302)
        self.assertEqual(len(self._admin_emails()), 1)
        self.assertIn("Guest Registration", self._admin_emails()[0].subject)

        # Church user registration
        mail.outbox = []
        res_cu = self.client.post(
            reverse("church_admin_register"),
            {
                "register_as": "user",
                "first_name": "Clara",
                "last_name": "ChurchUser",
                "email": "clara.cu@example.com",
                "phone_code": "1",
                "phone_number": "5553334444",
                "date_of_birth": "1994-03-10",
                "gender": "Female",
                "mailing_address": "456 Oak St",
                "city": "Austin",
                "state": "TX",
                "country": self.country.id,
                "zipcode": "78701",
                "timezone": "UTC",
                "language": self.language.id,
                "church_code": "GRACE1",
                "church_affiliation": "Grace Chapel",
                "g-recaptcha-response": "ok",
            },
        )
        self.assertEqual(res_cu.status_code, 302)
        self.assertEqual(len(self._admin_emails()), 1)
        self.assertIn("Church User Registration", self._admin_emails()[0].subject)

        # Church admin registration
        mail.outbox = []
        res_ca = self.client.post(
            reverse("church_admin_register"),
            {
                "register_as": "admin",
                "first_name": "David",
                "last_name": "ChurchAdmin",
                "email": "david.ca@example.com",
                "phone_code": "1",
                "phone_number": "5554445555",
                "date_of_birth": "1985-08-12",
                "gender": "Male",
                "mailing_address": "789 Pine St",
                "city": "Houston",
                "state": "TX",
                "country": self.country.id,
                "zipcode": "77001",
                "timezone": "UTC",
                "language": self.language.id,
                "associate_degree": self.branch.id,
                "package": self.package.id,
                "name_of_church": "New Life Church",
                "g-recaptcha-response": "ok",
            },
        )
        self.assertEqual(res_ca.status_code, 302)
        self.assertEqual(len(self._admin_emails()), 1)
        self.assertIn("Church Admin Registration", self._admin_emails()[0].subject)

    @patch("home.views.requests.post")
    def test_contact_reference_and_chatbot_send_admin_email(self, mock_post):
        mock_post.return_value = self._mock_recaptcha_ok()

        # Contact Us
        res_contact = self.client.post(
            reverse("contact-us"),
            {
                "name": "Sam Visitor",
                "email": "sam@example.com",
                "subject": "Admission Question",
                "message": "How do I enroll?",
                "g-recaptcha-response": "ok",
            },
        )
        self.assertEqual(res_contact.status_code, 302)
        self.assertEqual(Contacts.objects.count(), 1)
        self.assertEqual(len(self._admin_emails()), 1)
        self.assertIn("Contact Us Inquiry", self._admin_emails()[0].subject)

        # Reference Form
        mail.outbox = []
        res_ref = self.client.post(
            reverse("reference_form"),
            {
                "first_name": "Pastor",
                "last_name": "Ref",
                "email": "ref@church.org",
                "contact": "5559990000",
                "nationality": "US",
                "applicant_name": "John Student",
                "relationship": "Pastor",
                "known_since": "2020",
                "spiritual_commitment": "Excellent",
                "biblical_knowledge": "Good",
                "recommendation": "Highly Recommend",
                "comments": "Strong character.",
                "g-recaptcha-response": "ok",
            },
        )
        self.assertEqual(res_ref.status_code, 302)
        self.assertEqual(ReferenceForm.objects.count(), 1)
        self.assertEqual(len(self._admin_emails()), 1)
        self.assertIn("Reference Form Submission", self._admin_emails()[0].subject)

        # AI Chatbot
        mail.outbox = []
        with patch(
            "home.views.generate_chat_reply",
            return_value={"success": True, "reply": "You can apply online.", "model": "gemini"},
        ):
            res_chat = self.client.post(
                reverse("chatbot_api"),
                data=json.dumps({"message": "How do I apply?", "history": []}),
                content_type="application/json",
            )
        self.assertEqual(res_chat.status_code, 200)
        self.assertEqual(len(self._admin_emails()), 1)
        self.assertIn("AI Chatbot Message", self._admin_emails()[0].subject)

    def test_student_and_church_exam_submissions_send_admin_email(self):
        # Student exam submission
        self.client.force_login(self.student_user)
        se = StudentsExams.objects.create(
            student=self.student,
            course=self.course_paid,
            subject=self.subject,
            exam=self.exam,
            start_time=timezone.now() - timedelta(minutes=15),
            is_approved=True,
            is_exam_started=True,
            timezone="UTC",
            show_on_score=0,
            created_by=self.student_user,
            updated_by=self.student_user,
        )
        res = self.client.post(
            reverse("submit_exam", args=[se.id]),
            {
                f"obj_q_{self.obj_q.id}": "1",
                f"desc_q_{self.desc_q.id}": "God created the heavens and the earth.",
            },
        )
        self.assertEqual(res.status_code, 302)
        se.refresh_from_db()
        self.assertTrue(se.is_exam_ended)
        self.assertEqual(se.show_on_score, 10)
        self.assertEqual(len(self._admin_emails()), 1)
        self.assertIn("Exam Submitted", self._admin_emails()[0].subject)
        self.assertIn("Foundations Midterm", self._admin_emails()[0].body)

        # Church user exam submission
        mail.outbox = []
        self.client.force_login(self.church_user)
        cu_se = StudentsExams.objects.create(
            student=self.church_student,
            subject=self.subject,
            exam=self.exam,
            start_time=timezone.now() - timedelta(minutes=10),
            is_approved=True,
            is_exam_started=True,
            timezone="UTC",
            show_on_score=0,
            created_by=self.church_user,
            updated_by=self.church_user,
        )
        res_cu = self.client.post(
            reverse("church_user_submit_exam", args=[cu_se.id]),
            {
                f"obj_q_{self.obj_q.id}": "1",
                f"desc_q_{self.desc_q.id}": "Creation summary.",
            },
        )
        self.assertEqual(res_cu.status_code, 302)
        cu_se.refresh_from_db()
        self.assertTrue(cu_se.is_exam_ended)
        self.assertEqual(cu_se.show_on_score, 10)
        self.assertEqual(len(self._admin_emails()), 1)
        self.assertIn("Exam Submitted", self._admin_emails()[0].subject)
        self.assertIn("Church User", self._admin_emails()[0].body)

    def test_student_and_church_assignment_submissions_send_admin_email(self):
        # Student assignment submission
        self.client.force_login(self.student_user)
        sa = StudentsAssignment.objects.create(
            student=self.student,
            assignment=self.assignment,
            created_by=self.admin_user,
            updated_by=self.admin_user,
        )
        res = self.client.post(
            reverse("submit_assignment", args=[sa.id]),
            {"answer_text": "My hermeneutics essay response."},
        )
        self.assertEqual(res.status_code, 302)
        sa.refresh_from_db()
        self.assertIsNotNone(sa.submitted_on)
        self.assertEqual(len(self._admin_emails()), 1)
        self.assertIn("Assignment Submitted", self._admin_emails()[0].subject)

        # Church user submit_assignment view
        mail.outbox = []
        self.client.force_login(self.church_user)
        cu_sa = StudentsAssignment.objects.create(
            student=self.church_student,
            assignment=self.assignment,
            created_by=self.admin_user,
            updated_by=self.admin_user,
        )
        res_cu = self.client.post(
            reverse("church_submit_assignment", args=[cu_sa.id]),
            {"answer_text": "Church user assignment response."},
        )
        self.assertEqual(res_cu.status_code, 302)
        self.assertEqual(len(self._admin_emails()), 1)
        self.assertIn("Assignment Submitted", self._admin_emails()[0].subject)

        # Church user view_assignment direct POST
        mail.outbox = []
        asn2 = Assignments.objects.create(
            code="ASN102",
            assignment_name="Exegesis Paper",
            assignment_type="paper_submit",
            subject=self.subject,
            total_score=100,
            created_by=self.admin_user,
            updated_by=self.admin_user,
        )
        res_cu2 = self.client.post(
            reverse("church_user_view_assignment", args=[asn2.id]),
            {"answer_text": "Exegesis response."},
        )
        self.assertEqual(res_cu2.status_code, 302)
        self.assertEqual(len(self._admin_emails()), 1)
        self.assertIn("Exegesis Paper", self._admin_emails()[0].subject)

    def test_student_requests_and_profile_actions_send_admin_email(self):
        self.client.force_login(self.student_user)

        # Subject request
        res_sub = self.client.post(
            reverse("request_subject"), {"subject_id": self.other_subject.id}
        )
        self.assertEqual(res_sub.status_code, 200)
        self.assertEqual(len(self._admin_emails()), 1)
        self.assertIn("Subject Request", self._admin_emails()[0].subject)

        # Exam request
        mail.outbox = []
        res_ex = self.client.post(
            reverse("submit-request-exam"),
            {
                "subject": self.subject.id,
                "exam": self.exam.id,
                "timezone": "UTC",
                "examDate": "2026-12-01",
                "startTime": "10:00",
            },
        )
        self.assertEqual(res_ex.status_code, 302)
        self.assertEqual(len(self._admin_emails()), 1)
        self.assertIn("Exam Schedule Request", self._admin_emails()[0].subject)

        # Reschedule (missed) + retest request
        se = StudentsExams.objects.filter(student=self.student, exam=self.exam).first()
        mail.outbox = []
        res_resched = self.client.post(
            reverse("student_reschedule_exam"),
            {
                "exam_id": se.id,
                "examDate": "2026-12-05",
                "startTime": "14:00",
                "timezone": "UTC",
            },
        )
        self.assertEqual(res_resched.status_code, 200)
        self.assertEqual(len(self._admin_emails()), 1)
        self.assertIn("Exam Reschedule", self._admin_emails()[0].subject)

        # Retest request via scorecard
        se.is_exam_ended = True
        se.is_exam_started = True
        se.save()
        mail.outbox = []
        res_retest = self.client.post(
            reverse("student_request_retest", args=[se.id]),
            {"examDate": "2026-12-10", "startTime": "15:00", "timezone": "UTC"},
        )
        self.assertEqual(res_retest.status_code, 200)
        self.assertEqual(len(self._admin_emails()), 1)
        self.assertIn("Exam Retest Request", self._admin_emails()[0].subject)

        # Church admin application
        mail.outbox = []
        res_ca_app = self.client.post(
            reverse("apply_church_admin"),
            {
                "name_of_church": "Faith Fellowship",
                "name_of_pastor": "John Student",
                "church_address": "100 Church Rd",
                "package": self.package.id,
            },
        )
        self.assertEqual(res_ca_app.status_code, 302)
        self.assertEqual(ChurchAdminApplication.objects.count(), 1)
        self.assertEqual(len(self._admin_emails()), 1)
        self.assertIn("Church Admin Application", self._admin_emails()[0].subject)

        # Profile update via AJAX
        mail.outbox = []
        res_prof = self.client.post(
            reverse("student_profile_view"),
            data=json.dumps({"city": "Dallas"}),
            content_type="application/json",
        )
        self.assertEqual(res_prof.status_code, 200)
        self.assertEqual(len(self._admin_emails()), 1)
        self.assertIn("Student Profile Updated", self._admin_emails()[0].subject)

        # Forgot password (should notify admin WITHOUT exposing password)
        mail.outbox = []
        res_fp = self.client.post(
            reverse("forgot_password"), {"email": self.student.email}
        )
        self.assertEqual(res_fp.status_code, 302)
        self.assertEqual(len(self._admin_emails()), 1)
        self.assertIn("Password Reset Request", self._admin_emails()[0].subject)
        self.assertNotIn("Temporary Password:", self._admin_emails()[0].body)

    def test_support_and_doubt_chats_send_admin_email(self):
        # Student creates support query + replies
        self.client.force_login(self.student_user)
        res_sup = self.client.post(
            reverse("student_support_create"),
            {"doubt": "Need help with syllabus", "category": "subject"},
        )
        self.assertEqual(res_sup.status_code, 201)
        self.assertEqual(len(self._admin_emails()), 1)
        self.assertIn("New Support / Doubt Query", self._admin_emails()[0].subject)

        ticket = Support.objects.filter(student=self.student).first()
        mail.outbox = []
        res_rep = self.client.post(
            reverse("student_doubt_view", args=[ticket.id]),
            {"doubt_answer": "Here is a follow-up question."},
        )
        self.assertEqual(res_rep.status_code, 302)
        self.assertEqual(len(self._admin_emails()), 1)
        self.assertIn("Support / Doubt Chat Reply", self._admin_emails()[0].subject)

        # Church user creates support query + replies (also verifies fixed model kwargs)
        mail.outbox = []
        self.client.force_login(self.church_user)
        res_cu_sup = self.client.post(
            reverse("church_user_support_create"),
            {"doubt": "Question about class video", "category": "general"},
        )
        self.assertEqual(res_cu_sup.status_code, 200)
        self.assertTrue(res_cu_sup.json()["success"])
        self.assertEqual(len(self._admin_emails()), 1)
        self.assertIn("New Church User Support / Doubt Query", self._admin_emails()[0].subject)

        cu_ticket = Support.objects.filter(student=self.church_student).first()
        mail.outbox = []
        res_cu_rep = self.client.post(
            reverse("church_user_doubt_view", args=[cu_ticket.id]),
            {"doubt_answer": "Follow up from church user."},
        )
        self.assertEqual(res_cu_rep.status_code, 302)
        self.assertEqual(len(self._admin_emails()), 1)
        self.assertIn("Church User Support / Doubt Chat Reply", self._admin_emails()[0].subject)

    @override_settings(
        ALLOW_DIRECT_PAYMENT_BYPASS=True,
        PAYPAL_CLIENT_ID="test-client-id",
        PAYPAL_CLIENT_SECRET="test-client-secret",
    )
    def test_all_fee_payment_paths_send_admin_email_to_admin_address(self):
        payment = Payments.objects.create(
            code="PAY001",
            name="John Student",
            email="john.student@example.com",
            phone="1234567890",
            person_group="student",
            amount=Decimal("100.00"),
            message="Tuition fee",
            is_paid=False,
            student=self.student,
        )

        # Direct helper
        send_admin_payment_notification(payment)
        self.assertEqual(len(self._admin_emails()), 1)
        self.assertNotIn("info@mytts.org", str([m.to for m in mail.outbox]))

        # process_direct_payment
        mail.outbox = []
        self.client.force_login(self.student_user)
        session = self.client.session
        session["payment_temp"] = {"id": payment.id}
        session.save()
        res_dp = self.client.post(reverse("process_direct_payment"))
        self.assertEqual(res_dp.status_code, 200)
        self.assertEqual(len(self._admin_emails()), 1)
        self.assertIn("Fee Payment Paid", self._admin_emails()[0].subject)

        # capture_registration_payment (student)
        mail.outbox = []
        reg_pay = Payments.objects.create(
            code="REG001",
            name="John Student",
            email="john.student@example.com",
            person_group="student",
            amount=Decimal("150.00"),
            is_paid=False,
            student=self.student,
        )
        session = self.client.session
        session["registration_payment_id"] = reg_pay.id
        session.save()
        fake = FakePayPal()
        fake.add_order("ORD123", f"payment:{reg_pay.id}", "150.00")
        with fake.patch():
            res_cap = self.client.post(
                reverse("capture_registration_payment"),
                data=json.dumps({"orderID": "ORD123"}),
                content_type="application/json",
            )
        self.assertEqual(res_cap.status_code, 200)
        self.assertEqual(len(self._admin_emails()), 1)
        self.assertIn("Paid (Student Registration)", self._admin_emails()[0].subject)

        # capture_registration_payment (church_admin)
        mail.outbox = []
        ca_pay = Payments.objects.create(
            code="CA001",
            name="Pastor Admin",
            email="pastor@church.org",
            person_group="church_admin",
            amount=Decimal("50.00"),
            is_paid=False,
            church_admin=self.church_admin,
        )
        session = self.client.session
        session["registration_payment_id"] = ca_pay.id
        session.save()
        fake.add_order("ORD456", f"payment:{ca_pay.id}", "50.00")
        with fake.patch():
            res_ca_cap = self.client.post(
                reverse("capture_registration_payment"),
                data=json.dumps({"orderID": "ORD456"}),
                content_type="application/json",
            )
        self.assertEqual(res_ca_cap.status_code, 200)
        self.assertEqual(len(self._admin_emails()), 1)
        self.assertIn("Paid (Church Admin Registration)", self._admin_emails()[0].subject)

        # capture_retest_payment
        mail.outbox = []
        se_retest = StudentsExams.objects.create(
            student=self.student,
            exam=self.exam,
            is_retest=True,
            retest_fee=Decimal("25.00"),
            retest_status="pending",
            timezone="UTC",
            show_on_score=0,
            created_by=self.student_user,
            updated_by=self.student_user,
        )
        fake.add_order("ORD789", f"retest:{se_retest.id}", "25.00")
        with fake.patch():
            res_ret = self.client.post(
                reverse("capture_retest_payment"),
                data=json.dumps({"orderID": "ORD789", "student_exam_id": se_retest.id}),
                content_type="application/json",
            )
        self.assertEqual(res_ret.status_code, 200)
        self.assertEqual(len(self._admin_emails()), 1)
        self.assertIn("Fee Payment Paid", self._admin_emails()[0].subject)

        # capture_paypal_order
        mail.outbox = []
        pay_pp = Payments.objects.create(
            code="PAYPP01",
            name="John Student",
            email="john.student@example.com",
            person_group="student",
            amount=Decimal("75.00"),
            is_paid=False,
            student=self.student,
        )
        session = self.client.session
        session["payment_temp"] = {"id": pay_pp.id}
        session.save()
        fake.add_order("ORDPP01", f"payment:{pay_pp.id}", "75.00")
        with fake.patch():
            res_pp = self.client.post(
                reverse("capture_paypal_order"),
                data=json.dumps({"orderID": "ORDPP01"}),
                content_type="application/json",
            )
        self.assertEqual(res_pp.status_code, 200)
        self.assertEqual(len(self._admin_emails()), 1)
        self.assertIn("Fee Payment Paid", self._admin_emails()[0].subject)

        # make_payment (legacy endpoint still notifies admin before template render)
        mail.outbox = []
        try:
            self.client.post(
                reverse("make_payment"),
                {
                    "name": "John Student",
                    "email": "john.student@example.com",
                    "phone": "1234567890",
                    "amount": "40.00",
                    "message": "Library fee",
                },
            )
        except TemplateDoesNotExist:
            pass
        self.assertEqual(len(self._admin_emails()), 1)
        self.assertIn("Submitted (Pending Verification)", self._admin_emails()[0].subject)

    def test_approval_emails_use_admin_email_and_default_sender(self):
        self.client.force_login(self.admin_user)
        res = self.client.post(reverse("student_approve_action", args=[self.church_student.id]))
        self.assertEqual(res.status_code, 302)
        admin_msgs = self._admin_emails()
        self.assertEqual(len(admin_msgs), 1)
        self.assertIn("Church User Approved", admin_msgs[0].subject)
        for m in mail.outbox:
            self.assertNotEqual(m.from_email, "contact@byteboot.in")
            self.assertNotIn("contact@byteboot.in", m.to)

        # Church admin approving church user
        mail.outbox = []
        self.client.force_login(self.ca_user)
        res_ca = self.client.post(reverse("church_student_approve", args=[self.church_student.id]))
        self.assertEqual(res_ca.status_code, 302)
        self.assertEqual(len(self._admin_emails()), 1)
        self.assertIn("Church User Approved", self._admin_emails()[0].subject)
        for m in mail.outbox:
            self.assertNotEqual(m.from_email, "contact@byteboot.in")
            self.assertNotIn("contact@byteboot.in", m.to)

        # Church user starting an exam + student exam auto-expiry
        mail.outbox = []
        self.church_user.refresh_from_db()
        self.client.force_login(self.church_user)
        res_start = self.client.get(reverse("church_user_start_exam", args=[self.exam.id]))
        self.assertEqual(res_start.status_code, 302)
        self.assertEqual(len(self._admin_emails()), 1)
        self.assertIn("Church User Exam Started", self._admin_emails()[0].subject)

        mail.outbox = []
        self.client.force_login(self.student_user)
        expired_se = StudentsExams.objects.create(
            student=self.student,
            exam=self.exam,
            start_time=timezone.now() - timedelta(minutes=200),
            exam_duration=150,
            is_approved=True,
            is_exam_started=True,
            is_exam_ended=False,
            timezone="UTC",
            show_on_score=0,
            created_by=self.student_user,
            updated_by=self.student_user,
        )
        res_exp = self.client.get(reverse("take_exam", args=[expired_se.id]))
        self.assertEqual(res_exp.status_code, 302)
        expired_se.refresh_from_db()
        self.assertTrue(expired_se.is_exam_ended)
        self.assertEqual(len(self._admin_emails()), 1)
        self.assertIn("Exam Submitted", self._admin_emails()[0].subject)

    def test_manual_marking_and_church_admin_toggle_send_notifications(self):
        # 1. Admin manually marks student paid via manual_mark_paid
        mail.outbox = []
        self.client.force_login(self.admin_user)
        unpaid_user = Users.objects.create(
            name="Unpaid Student",
            email="unpaid@example.com",
            username="unpaid@example.com",
            is_active=False,
        )
        unpaid_student = Students.objects.create(
            student_id="TTSUNP0001",
            user=unpaid_user,
            first_name="Unpaid",
            last_name="Student",
            email="unpaid@example.com",
            timezone="UTC",
            language=self.language,
            course_applied=self.course_paid,
            status=False,
            active=False,
            is_paid=False,
        )

        res = self.client.post(reverse("manual_mark_paid", args=[unpaid_student.id]), {"payment_note": "Cash received"})
        self.assertEqual(res.status_code, 302)
        unpaid_student.refresh_from_db()
        self.assertTrue(unpaid_student.is_paid)
        # Should have sent admin notification and student receipt
        self.assertTrue(any("Fee Payment Manually Marked Paid" in m.subject for m in self._admin_emails()))
        self.assertTrue(any("unpaid@example.com" in m.to for m in mail.outbox))

        # 2. Admin manually marks a payment record paid via manual_mark_payment_paid
        mail.outbox = []
        payment = Payments.objects.create(
            name="Unpaid Student",
            email="unpaid@example.com",
            amount=Decimal("150.00"),
            is_paid=False,
            student=unpaid_student,
            church_admin=self.church_admin,
        )
        res_pay = self.client.post(reverse("manual_mark_payment_paid", args=[payment.id]))
        self.assertEqual(res_pay.status_code, 302)
        payment.refresh_from_db()
        self.assertTrue(payment.is_paid)
        self.assertTrue(any("Fee Payment Manually Marked Paid" in m.subject for m in self._admin_emails()))
        self.assertTrue(any("unpaid@example.com" in m.to for m in mail.outbox))

        # 3. Admin approves student via student_approve_action
        mail.outbox = []
        res_app = self.client.post(reverse("student_approve_action", args=[unpaid_student.id]))
        self.assertEqual(res_app.status_code, 302)
        unpaid_student.refresh_from_db()
        self.assertTrue(unpaid_student.status)
        self.assertTrue(unpaid_student.active)
        # Verify student received branded approval email
        student_emails = [m for m in mail.outbox if "unpaid@example.com" in m.to]
        self.assertTrue(len(student_emails) >= 1)
        self.assertIn("Registration Approved", student_emails[0].subject)
        # Verify super admin received approval notification
        self.assertTrue(any("Student Approved" in m.subject for m in self._admin_emails()))

        # 4. Admin toggles church admin payment status
        mail.outbox = []
        initial_paid = self.church_admin.is_paid
        res_toggle = self.client.get(reverse("church_admin_toggle_payment", args=[self.church_admin.id]))
        self.assertEqual(res_toggle.status_code, 302)
        self.church_admin.refresh_from_db()
        self.assertNotEqual(self.church_admin.is_paid, initial_paid)
        self.assertEqual(len(self._admin_emails()), 1)
        self.assertIn("Church Admin Payment Status", self._admin_emails()[0].subject)


@override_settings(
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    ADMIN_EMAIL="admin@mytts.org",
    DEFAULT_FROM_EMAIL="mytrinitytheologicalseminary@gmail.com",
    SITE_URL="https://mytts.org/",
    PASSWORD_HASHERS=["django.contrib.auth.hashers.PBKDF2PasswordHasher"],
)
class StudentPaymentLedgerTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = Client()
        self.role_student = Roles.objects.create(name="Student", guard_name="web")
        self.role_admin = Roles.objects.create(name="Admin", guard_name="web")

        self.admin_user = Users.objects.create(
            name="Super Admin",
            email="admin@mytts.org",
            username="admin@mytts.org",
            is_active=True,
            is_staff=True,
            is_superuser=True,
        )
        self.admin_user.set_password("secret123")
        self.admin_user.save()
        RoleUsers.objects.create(user=self.admin_user, role=self.role_admin)

        self.language = Languages.objects.create(
            language_name="English",
            status=True,
            created_by=self.admin_user,
            updated_by=self.admin_user,
        )
        self.qualification = Qualifications.objects.create(
            qualification_name="Master",
            display_order=1,
            status=True,
            created_by=self.admin_user,
            updated_by=self.admin_user,
        )
        self.branch = Branches.objects.create(
            branch_name="Main",
            branch_code="MAIN",
            is_associate_degree=True,
            status=True,
            created_by=self.admin_user,
            updated_by=self.admin_user,
        )
        self.course_free = Courses.objects.create(
            course_code="MDIV",
            course_name="Master of Divinity (M.Div.)",
            highest_qualification=self.qualification,
            credit_hours=90,
            fees=None,
            status=1,
            created_by=self.admin_user,
            updated_by=self.admin_user,
        )
        self.subject_paid = Subjects.objects.create(
            subject_code="SUB100",
            subject_name="Biblical Greek",
            branches=self.branch,
            no_of_exams=1,
            class_hours=Decimal("10.00"),
            fees=100.0,
            created_by=self.admin_user,
            updated_by=self.admin_user,
        )

        self.student_user = Users.objects.create(
            name="Pramod Student",
            email="pramod@example.com",
            username="pramod@example.com",
            is_active=True,
        )
        self.student_user.set_password("secret123")
        self.student_user.save()
        RoleUsers.objects.create(user=self.student_user, role=self.role_student)

        self.student = Students.objects.create(
            student_id="TTSMDIV123",
            user=self.student_user,
            first_name="Pramod",
            last_name="Test",
            email="pramod@example.com",
            timezone="UTC",
            language=self.language,
            course_applied=self.course_free,
            status=True,
            active=True,
            is_paid=True,
        )

    def test_admin_fee_not_double_counted_in_admin_and_student_views(self):
        self.client.force_login(self.admin_user)
        res = self.client.post(
            reverse("admin_add_student_fee", args=[self.student.id]),
            {"add_mode": "new", "amount": "9000.00", "reason": "Graduation fee"},
        )
        self.assertEqual(res.status_code, 302)

        summary = self.student.get_financial_summary()
        self.assertEqual(summary["course_fee"], 0.0)
        self.assertEqual(summary["admin_fees_total"], 9000.0)
        self.assertEqual(summary["total_fee_expected"], 9000.0)
        self.assertEqual(summary["balance_due"], 9000.0)
        self.assertEqual(len(summary["payments"]), 1)

        admin_res = self.client.get(reverse("student_ledger", args=[self.student.id]))
        self.assertEqual(admin_res.status_code, 200)
        self.assertEqual(admin_res.context["total_fee_expected"], 9000.0)
        self.assertEqual(admin_res.context["balance_due"], 9000.0)
        self.assertContains(admin_res, "Graduation fee")
        self.assertNotContains(admin_res, "$18000.00")

        self.client.force_login(self.student_user)
        stu_res = self.client.get(reverse("student_my_payments"))
        self.assertEqual(stu_res.status_code, 200)
        self.assertEqual(stu_res.context["total_fee_expected"], 9000.0)
        self.assertEqual(stu_res.context["balance_due"], 9000.0)
        self.assertContains(stu_res, "Graduation fee")
        self.assertNotContains(stu_res, "$18000.00")

    def test_add_fee_new_vs_existing_and_discount_with_item_selection_and_reason(self):
        self.client.force_login(self.admin_user)
        # 1. Add new fee row ($9000)
        self.client.post(
            reverse("admin_add_student_fee", args=[self.student.id]),
            {"add_mode": "new", "amount": "9000.00", "reason": "Graduation fee"},
        )
        p1 = Payments.objects.filter(student=self.student, code="ADMIN_FEE").first()
        self.assertIsNotNone(p1)

        # 2. Add to existing payment ($500)
        self.client.post(
            reverse("admin_add_student_fee", args=[self.student.id]),
            {
                "add_mode": "existing",
                "target_payment_id": f"payment:{p1.id}",
                "amount": "500.00",
                "reason": "Late processing fee",
            },
        )
        p1.refresh_from_db()
        self.assertEqual(p1.amount, Decimal("9500.00"))
        self.assertIn("Added $500.00: Late processing fee", p1.message)
        self.assertEqual(Payments.objects.filter(student=self.student).count(), 1)

        # 3. Add a second new row ($300) and assign a paid subject ($100)
        self.client.post(
            reverse("admin_add_student_fee", args=[self.student.id]),
            {"add_mode": "new", "amount": "300.00", "reason": "Library fee"},
        )
        p2 = Payments.objects.filter(student=self.student, message="Library fee").first()
        self.assertIsNotNone(p2)

        StudentsSubjects.objects.create(
            student=self.student,
            subject=self.subject_paid,
            is_approved=True,
            created_by=self.admin_user,
            updated_by=self.admin_user,
        )

        # 4. Missing reason should fail validation
        res_no_reason = self.client.post(
            reverse("manual_apply_discount", args=[self.student.id]),
            {"payment_items": [f"payment:{p1.id}"], "discount_amount": "500.00", "discount_reason": ""},
        )
        self.assertEqual(res_no_reason.status_code, 302)
        p1.refresh_from_db()
        self.assertEqual(p1.amount, Decimal("9500.00"))

        # 5. Apply discount across multiple selected items (p2 $300 + subject $100) with reason
        res_disc = self.client.post(
            reverse("manual_apply_discount", args=[self.student.id]),
            {
                "payment_items": [f"payment:{p2.id}", f"subject:{self.subject_paid.id}"],
                "discount_percent": "50",
                "discount_reason": "Merit Scholarship",
            },
        )
        self.assertEqual(res_disc.status_code, 302)
        p2.refresh_from_db()
        self.assertEqual(p2.amount, Decimal("150.00"))
        self.assertIn("Reason: Merit Scholarship", p2.message)

        p_sub = Payments.objects.filter(student=self.student, subjects_id=self.subject_paid).first()
        self.assertIsNotNone(p_sub)
        self.assertEqual(p_sub.amount, Decimal("50.00"))
        self.assertIn("Reason: Merit Scholarship", p_sub.message)

        # Totals check: 9500 + 300 + 100 = 9900 expected; discount = 150 + 50 = 200; balance = 9700
        summary = self.student.get_financial_summary()
        self.assertEqual(summary["total_fee_expected"], 9900.0)
        self.assertEqual(summary["discount"], 200.0)
        self.assertEqual(summary["balance_due"], 9700.0)

        # 6. Adding to an already-discounted payment keeps Original & discount accurate
        self.client.post(
            reverse("admin_add_student_fee", args=[self.student.id]),
            {
                "add_mode": "existing",
                "target_payment_id": f"payment:{p2.id}",
                "amount": "50.00",
                "reason": "Reprint fee",
            },
        )
        p2.refresh_from_db()
        self.assertEqual(p2.amount, Decimal("200.00"))
        summary_after = self.student.get_financial_summary()
        self.assertEqual(summary_after["total_fee_expected"], 9950.0)
        self.assertEqual(summary_after["discount"], 200.0)
        self.assertEqual(summary_after["balance_due"], 9750.0)

        # 6b. Revert discount on p2 (restores 300 + 50 = 350 and clears its discount)
        res_revert = self.client.post(
            reverse("manual_revert_discount", args=[self.student.id, p2.id]),
        )
        self.assertEqual(res_revert.status_code, 302)
        p2.refresh_from_db()
        self.assertEqual(p2.amount, Decimal("350.00"))
        self.assertNotIn("Discount applied:", p2.message)
        self.assertIn("Added $50.00: Reprint fee", p2.message)
        summary_reverted = self.student.get_financial_summary()
        self.assertEqual(summary_reverted["total_fee_expected"], 9950.0)
        self.assertEqual(summary_reverted["discount"], 50.0)
        self.assertEqual(summary_reverted["balance_due"], 9900.0)

        # Re-apply $150 discount on p2 so step 7 offline payment assertions remain identical
        self.client.post(
            reverse("manual_apply_discount", args=[self.student.id]),
            {
                "payment_items": [f"payment:{p2.id}"],
                "discount_amount": "150.00",
                "discount_reason": "Re-applied Scholarship",
            },
        )
        p2.refresh_from_db()
        self.assertEqual(p2.amount, Decimal("200.00"))

        # 7. Log Offline Payment selecting specific payment items (p2 $200 and p_sub $50)
        res_offline = self.client.post(
            reverse("manual_mark_paid", args=[self.student.id]),
            {
                "payment_items": [f"payment:{p2.id}", f"payment:{p_sub.id}"],
                "payment_note": "Cash #501",
            },
        )
        self.assertEqual(res_offline.status_code, 302)
        p1.refresh_from_db()
        p2.refresh_from_db()
        p_sub.refresh_from_db()
        self.assertFalse(p1.is_paid)
        self.assertTrue(p2.is_paid)
        self.assertTrue(p_sub.is_paid)
        self.assertIn("Manually marked paid: Cash #501", p2.message)

        summary_paid = self.student.get_financial_summary()
        self.assertEqual(summary_paid["total_paid"], 250.0)
        self.assertEqual(summary_paid["balance_due"], 9500.0)

        # 8. Delete transaction: paid p2 must NOT be deleted; unpaid p1 CAN be deleted
        res_del_paid = self.client.post(
            reverse("manual_delete_payment", args=[self.student.id, p2.id]),
        )
        self.assertEqual(res_del_paid.status_code, 302)
        p2.refresh_from_db()
        self.assertIsNone(p2.deleted_at)

        res_del_unpaid = self.client.post(
            reverse("manual_delete_payment", args=[self.student.id, p1.id]),
        )
        self.assertEqual(res_del_unpaid.status_code, 302)
        p1.refresh_from_db()
        self.assertIsNotNone(p1.deleted_at)

        summary_after_del = self.student.get_financial_summary()
        self.assertEqual(summary_after_del["total_fee_expected"], 450.0)
        self.assertEqual(summary_after_del["balance_due"], 0.0)

    @override_settings(PAYPAL_CLIENT_ID="test-client-id", PAYPAL_CLIENT_SECRET="test-client-secret")
    def test_inactive_page_secure_paypal_order_and_capture(self):
        # Make student inactive with two pending fees
        self.student.active = False
        self.student.is_paid = True
        self.student.save()

        fee1 = Payments.objects.create(
            student=self.student,
            code="ADMIN_FEE",
            name="Pramod Test",
            email=self.student.email,
            person_group="student",
            amount=Decimal("4500.00"),
            message="Graduation fee",
            is_paid=False,
        )
        fee2 = Payments.objects.create(
            student=self.student,
            code="ADMIN_FEE",
            name="Pramod Test",
            email=self.student.email,
            person_group="student",
            amount=Decimal("150.00"),
            message="Registration fee",
            is_paid=False,
        )

        # Unauthenticated request must redirect
        anon_res = self.client.post(
            reverse("inactive_create_paypal_order"),
            data=json.dumps({"item_keys": [f"payment:{fee1.id}"]}),
            content_type="application/json",
        )
        self.assertEqual(anon_res.status_code, 302)

        self.client.force_login(self.student_user)
        inactive_res = self.client.get(reverse("student_inactive"))
        self.assertEqual(inactive_res.status_code, 200)
        self.assertContains(inactive_res, "Pending Payment Details")
        self.assertContains(inactive_res, "4650.00")
        self.assertContains(inactive_res, "paypal-button-container")

        # Create PayPal order (even if client tries to inject a fake 'amount': '0.01', server ignores it)
        fake = FakePayPal()
        with fake.patch():
            create_res = self.client.post(
                reverse("inactive_create_paypal_order"),
                data=json.dumps({
                    "item_keys": [f"payment:{fee1.id}", f"payment:{fee2.id}"],
                    "amount": "0.01",
                }),
                content_type="application/json",
            )
        self.assertEqual(create_res.status_code, 200)
        create_data = create_res.json()
        order_id = create_data["orderID"]
        self.assertEqual(create_data["amount"], "4650.00")
        # Verify exact server-side amount sent to PayPal
        sent_payload = [c for c in fake.calls if c[0] == "POST" and c[1].endswith("/v2/checkout/orders")][0][2]["json"]
        self.assertEqual(sent_payload["purchase_units"][0]["amount"]["value"], "4650.00")

        # 1. Reject mismatched orderID
        bad_order_res = self.client.post(
            reverse("inactive_capture_paypal_order"),
            data=json.dumps({"orderID": "SPOOFED-ORDER"}),
            content_type="application/json",
        )
        self.assertEqual(bad_order_res.status_code, 400)

        # 2. Reject underpaid capture amount from PayPal
        fake.set_capture(order_id, 201, {
            "id": order_id,
            "status": "COMPLETED",
            "purchase_units": [{
                "payments": {
                    "captures": [{
                        "id": "CAP-BAD",
                        "status": "COMPLETED",
                        "amount": {"currency_code": "USD", "value": "0.01"},
                    }]
                }
            }],
        })
        with fake.patch():
            tamper_res = self.client.post(
                reverse("inactive_capture_paypal_order"),
                data=json.dumps({"orderID": order_id}),
                content_type="application/json",
            )
        self.assertEqual(tamper_res.status_code, 400)
        fee1.refresh_from_db()
        fee2.refresh_from_db()
        self.assertFalse(fee1.is_paid)
        self.assertFalse(fee2.is_paid)

        # 3. Valid capture marks both items paid and sends emails
        mail.outbox = []
        fake.capture_overrides.pop(order_id)
        with fake.patch():
            cap_res = self.client.post(
                reverse("inactive_capture_paypal_order"),
                data=json.dumps({"orderID": order_id}),
                content_type="application/json",
            )
        self.assertEqual(cap_res.status_code, 200)
        self.assertEqual(cap_res.json()["status"], "success")
        self.assertEqual(cap_res.json()["transaction_id"], f"CAP-{order_id}")

        fee1.refresh_from_db()
        fee2.refresh_from_db()
        self.assertTrue(fee1.is_paid)
        self.assertTrue(fee2.is_paid)
        self.assertIn(f"CAP-{order_id}", fee1.message)
        self.assertEqual(self.student.get_balance_due(), 0.0)
        self.assertTrue(len(mail.outbox) >= 2)

    @override_settings(PAYPAL_CLIENT_ID="test-client-id", PAYPAL_CLIENT_SECRET="test-client-secret")
    def test_inactive_screen_shows_pending_student_pay_items_even_with_paid_adhoc_fees(self):
        self.student.active = False
        self.student.is_paid = True
        self.student.save()

        # Paid discounted ADMIN_FEE ($9000 - $3600 = $5400 paid)
        Payments.objects.create(
            student=self.student,
            code="ADMIN_FEE",
            name="Pramod Test",
            email=self.student.email,
            person_group="student",
            amount=Decimal("5400.00"),
            message="Graduation fee | Discount applied: 40% ($3600.00) (Original: $9000.00, Reason: Merit)",
            is_paid=True,
        )
        # Paid $1 code=None + paid $1 STUDENT_PAY (must not mask unpaid items)
        Payments.objects.create(
            student=self.student,
            code=None,
            name="Pramod Test",
            email=self.student.email,
            person_group="student",
            amount=Decimal("1.00"),
            message="test",
            is_paid=True,
        )
        Payments.objects.create(
            student=self.student,
            code="STUDENT_PAY",
            name="Pramod Test",
            email=self.student.email,
            person_group="student",
            amount=Decimal("1.00"),
            message="Test | Paid via PayPal",
            is_paid=True,
        )
        # Two pending STUDENT_PAY invoices ($1.00 each)
        p_pending_1 = Payments.objects.create(
            student=self.student,
            code="STUDENT_PAY",
            name="Pramod Test",
            email=self.student.email,
            person_group="student",
            amount=Decimal("1.00"),
            message="Pending Fee 1",
            is_paid=False,
        )
        p_pending_2 = Payments.objects.create(
            student=self.student,
            code="STUDENT_PAY",
            name="Pramod Test",
            email=self.student.email,
            person_group="student",
            amount=Decimal("1.00"),
            message="Pending Fee 2",
            is_paid=False,
        )

        summary = self.student.get_financial_summary()
        self.assertEqual(summary["other_fees_total"], 4.0)
        self.assertEqual(summary["total_fee_expected"], 9004.0)
        self.assertEqual(summary["total_paid"], 5402.0)
        self.assertEqual(summary["balance_due"], 2.0)
        self.assertEqual(len(summary["outstanding_items"]), 2)

        # Admin detail view and inactive screen both report $2.00 due and both pending items
        self.client.force_login(self.admin_user)
        admin_res = self.client.get(reverse("student_detail", args=[self.student.id]))
        self.assertEqual(admin_res.status_code, 200)
        self.assertEqual(admin_res.context["balance_due"], 2.0)

        self.client.force_login(self.student_user)
        inactive_res = self.client.get(reverse("student_inactive"))
        self.assertEqual(inactive_res.status_code, 200)
        self.assertEqual(inactive_res.context["balance_due"], 2.0)
        self.assertContains(inactive_res, "Pending Payment Details")
        self.assertContains(inactive_res, "Balance Due: $2.00")
        self.assertContains(inactive_res, "paypal-button-container")
        self.assertContains(inactive_res, f'value="payment:{p_pending_1.id}"')
        self.assertContains(inactive_res, f'value="payment:{p_pending_2.id}"')
        self.assertNotContains(inactive_res, "All Fees Paid")

    def test_confirm_payment_handles_missing_and_present_paypal_config(self):
        pay = Payments.objects.create(
            student=self.student,
            code="STUDENT_PAY",
            name="Pramod Test",
            email=self.student.email,
            person_group="student",
            amount=Decimal("10.00"),
            message="Test payment",
            is_paid=False,
        )
        session = self.client.session
        session["payment_temp"] = {
            "id": pay.id,
            "name": "Pramod Test",
            "email": self.student.email,
            "phone": "1234567890",
            "group": "student",
            "student_name": "Pramod Test",
            "amount": "10.00",
            "message": "Test payment",
        }
        session.save()

        # Missing client ID: guest checkout shows clear unavailable message instead of blank PayPal box
        with override_settings(PAYPAL_CLIENT_ID="", PAYPAL_CLIENT_SECRET="secret"):
            res_guest_unconf = self.client.get(reverse("student_confirm_payment"))
            self.assertEqual(res_guest_unconf.status_code, 200)
            self.assertFalse(res_guest_unconf.context["paypal_configured"])
            self.assertContains(res_guest_unconf, "Online PayPal checkout is currently unavailable")
            # Integrated checkout SDK is not loaded (the separate hosted "Pay" button may still be present)
            self.assertNotContains(res_guest_unconf, "intent=capture&components=buttons")
            self.assertContains(res_guest_unconf, "components=hosted-buttons")

        # Present client ID & secret: renders PayPal button container and SDK script
        with override_settings(PAYPAL_CLIENT_ID="test-client-id", PAYPAL_CLIENT_SECRET="test-secret"):
            res_guest_conf = self.client.get(reverse("student_confirm_payment"))
            self.assertEqual(res_guest_conf.status_code, 200)
            self.assertTrue(res_guest_conf.context["paypal_configured"])
            self.assertContains(res_guest_conf, 'id="paypal-button-container"')
            self.assertContains(res_guest_conf, "client-id=test-client-id")

            # Student portal checkout also passes paypal_configured=True
            self.student.active = True
            self.student.is_paid = True
            self.student.save()
            self.client.force_login(self.student_user)
            res_stu_conf = self.client.get(reverse("student_confirm_payment"))
            self.assertEqual(res_stu_conf.status_code, 200)
            self.assertTrue(res_stu_conf.context["paypal_configured"])
            self.assertContains(res_stu_conf, "client-id=test-client-id")

    @override_settings(
        PAYPAL_CLIENT_ID="live-id",
        PAYPAL_CLIENT_SECRET="live-secret",
        PAYPAL_MODE="live",
        PAYPAL_WEBHOOK_ID="WH-TEST-123",
    )
    def test_all_paypal_paths_record_references_use_live_mode_and_verify_webhooks(self):
        # 1. process_direct_payment is blocked by default in production
        self.client.force_login(self.student_user)
        dp_res = self.client.post(reverse("process_direct_payment"))
        self.assertEqual(dp_res.status_code, 403)

        # 2. capture_registration_payment uses live PayPal endpoint & records Order/Txn ref
        reg_pay = Payments.objects.create(
            code=None,
            name="Pramod Test",
            email=self.student.email,
            person_group="student",
            amount=Decimal("200.00"),
            is_paid=False,
            student=self.student,
        )
        session = self.client.session
        session["registration_payment_id"] = reg_pay.id
        session.save()

        fake = FakePayPal()
        fake.add_order("ORD-REG-1", f"payment:{reg_pay.id}", "200.00")
        fake.set_capture("ORD-REG-1", 201, {
            "id": "ORD-REG-1",
            "status": "COMPLETED",
            "purchase_units": [{"payments": {"captures": [{"id": "CAP-BAD", "status": "COMPLETED", "amount": {"currency_code": "USD", "value": "1.00"}}]}}],
        })
        with fake.patch():
            bad_res = self.client.post(
                reverse("capture_registration_payment"),
                data=json.dumps({"orderID": "ORD-REG-1"}),
                content_type="application/json",
            )
        self.assertEqual(bad_res.status_code, 400)
        self.assertTrue(all(c[1].startswith("https://api-m.paypal.com/") for c in fake.calls))

        fake.set_capture("ORD-REG-1", 201, {
            "id": "ORD-REG-1",
            "status": "COMPLETED",
            "purchase_units": [{"payments": {"captures": [{"id": "CAP-REG-99", "status": "COMPLETED", "amount": {"currency_code": "USD", "value": "200.00"}}]}}],
        })
        with fake.patch():
            ok_res = self.client.post(
                reverse("capture_registration_payment"),
                data=json.dumps({"orderID": "ORD-REG-1"}),
                content_type="application/json",
            )
        self.assertEqual(ok_res.status_code, 200)
        reg_pay.refresh_from_db()
        self.assertTrue(reg_pay.is_paid)
        self.assertEqual(reg_pay.code, "CAP-REG-99")
        self.assertIn("Order: ORD-REG-1", reg_pay.message)
        self.assertIn("Txn: CAP-REG-99", reg_pay.message)

        # 3. capture_paypal_order records Order/Txn ref on payment_temp
        inv_pay = Payments.objects.create(
            code="ADMIN_FEE",
            name="Pramod Test",
            email=self.student.email,
            person_group="student",
            amount=Decimal("75.00"),
            message="Lab Fee",
            is_paid=False,
            student=self.student,
        )
        session = self.client.session
        session["payment_temp"] = {"id": inv_pay.id}
        session.save()

        fake.add_order("ORD-INV-1", f"payment:{inv_pay.id}", "75.00")
        fake.set_capture("ORD-INV-1", 201, {
            "id": "ORD-INV-1",
            "status": "COMPLETED",
            "purchase_units": [{"payments": {"captures": [{"id": "CAP-INV-77", "status": "COMPLETED", "amount": {"currency_code": "USD", "value": "75.00"}}]}}],
        })
        with fake.patch():
            inv_res = self.client.post(
                reverse("capture_paypal_order"),
                data=json.dumps({"orderID": "ORD-INV-1"}),
                content_type="application/json",
            )
        self.assertEqual(inv_res.status_code, 200)
        inv_pay.refresh_from_db()
        self.assertTrue(inv_pay.is_paid)
        self.assertEqual(inv_pay.code, "ADMIN_FEE")
        self.assertIn("Order: ORD-INV-1", inv_pay.message)
        self.assertIn("Txn: CAP-INV-77", inv_pay.message)

        # 4. capture_retest_payment updates existing RETEST-{id} row without duplicating
        exam = Exams.objects.create(
            code="EX900",
            exam_name="Final Hermeneutics",
            exam_type="objective",
            subject=self.subject_paid,
            created_by=self.admin_user,
            updated_by=self.admin_user,
        )
        se = StudentsExams.objects.create(
            student=self.student,
            exam=exam,
            is_retest=True,
            retest_fee=Decimal("35.00"),
            retest_status="pending",
            timezone="UTC",
            show_on_score=0,
            created_by=self.student_user,
            updated_by=self.student_user,
        )
        existing_ret_pay = Payments.objects.create(
            code=f"RETEST-{se.id}",
            name="Pramod Test",
            email=self.student.email,
            person_group="student",
            amount=Decimal("35.00"),
            message="Retest payment for exam: Final Hermeneutics",
            is_paid=False,
            student=self.student,
        )
        fake.add_order("ORD-RET-1", f"retest:{se.id}", "35.00")
        fake.set_capture("ORD-RET-1", 201, {
            "id": "ORD-RET-1",
            "status": "COMPLETED",
            "purchase_units": [{"payments": {"captures": [{"id": "CAP-RET-35", "status": "COMPLETED", "amount": {"currency_code": "USD", "value": "35.00"}}]}}],
        })
        with fake.patch():
            ret_res = self.client.post(
                reverse("capture_retest_payment"),
                data=json.dumps({"orderID": "ORD-RET-1", "student_exam_id": se.id}),
                content_type="application/json",
            )
        self.assertEqual(ret_res.status_code, 200)
        self.assertEqual(Payments.objects.filter(code=f"RETEST-{se.id}").count(), 1)
        existing_ret_pay.refresh_from_db()
        self.assertTrue(existing_ret_pay.is_paid)
        self.assertIn("Txn: CAP-RET-35", existing_ret_pay.message)

        # 5. Webhook rejects unverified signatures and processes verified PAYMENT.CAPTURE.COMPLETED
        wh_pay = Payments.objects.create(
            code="ADMIN_FEE",
            name="Pramod Test",
            email=self.student.email,
            person_group="student",
            amount=Decimal("120.00"),
            message="Library Fee",
            is_paid=False,
            student=self.student,
        )
        wh_event = {
            "event_type": "PAYMENT.CAPTURE.COMPLETED",
            "resource": {
                "id": "CAP-WH-120",
                "custom_id": f"payment:{wh_pay.id}",
                "amount": {"currency_code": "USD", "value": "120.00"},
                "supplementary_data": {"related_ids": {"order_id": "ORD-WH-120"}},
            },
        }
        fake.webhook_verification = "FAILURE"
        with fake.patch():
            bad_wh = self.client.post(reverse("paypal_webhook"), data=json.dumps(wh_event), content_type="application/json")
        self.assertEqual(bad_wh.status_code, 400)
        wh_pay.refresh_from_db()
        self.assertFalse(wh_pay.is_paid)

        fake.webhook_verification = "SUCCESS"
        with fake.patch():
            good_wh = self.client.post(reverse("paypal_webhook"), data=json.dumps(wh_event), content_type="application/json")
        self.assertEqual(good_wh.status_code, 200)
        wh_pay.refresh_from_db()
        self.assertTrue(wh_pay.is_paid)
        self.assertIn("Txn: CAP-WH-120", wh_pay.message)

    @override_settings(PAYPAL_CLIENT_ID="test-id", PAYPAL_CLIENT_SECRET="test-secret")
    def test_paypal_registration_order_ignores_stale_invoice_session_and_handles_declines(self):
        stale_invoice = Payments.objects.create(
            name="Pramod Test", email=self.student.email, person_group="student",
            amount=Decimal("75.00"), is_paid=False, student=self.student,
        )
        reg_pay = Payments.objects.create(
            name="Pramod Test", email=self.student.email, person_group="student",
            amount=Decimal("75.00"), is_paid=False, student=self.student,
        )
        session = self.client.session
        session["payment_temp"] = {"id": stale_invoice.id}  # leftover from another checkout
        session["registration_payment_id"] = reg_pay.id
        session.save()

        fake = FakePayPal()
        # Explicit purpose and legacy (no purpose) both resolve to the registration payment.
        for body in ({"purpose": "registration"}, {}):
            with fake.patch():
                res = self.client.post(reverse("create_paypal_order"), data=json.dumps(body), content_type="application/json")
            self.assertEqual(res.status_code, 200)
            order_id = res.json()["orderID"]
            self.assertEqual(fake.orders[order_id]["purchase_units"][0]["custom_id"], f"payment:{reg_pay.id}")

        # Card declined at capture -> 400, restart=True, nothing marked paid.
        fake.set_capture(order_id, 422, {
            "name": "UNPROCESSABLE_ENTITY",
            "details": [{"issue": "INSTRUMENT_DECLINED", "description": "declined"}],
            "debug_id": "dbg",
        })
        with fake.patch():
            res = self.client.post(reverse("capture_registration_payment"), data=json.dumps({"orderID": order_id}), content_type="application/json")
        self.assertEqual(res.status_code, 400)
        self.assertEqual(res.json()["issue"], "INSTRUMENT_DECLINED")
        self.assertTrue(res.json()["restart"])
        reg_pay.refresh_from_db()
        self.assertFalse(reg_pay.is_paid)

        # Buyer picks another card; same order now captures fine.
        fake.capture_overrides.pop(order_id)
        with fake.patch():
            res = self.client.post(reverse("capture_registration_payment"), data=json.dumps({"orderID": order_id}), content_type="application/json")
        self.assertEqual(res.status_code, 200)
        reg_pay.refresh_from_db()
        stale_invoice.refresh_from_db()
        self.assertTrue(reg_pay.is_paid)
        self.assertFalse(stale_invoice.is_paid)

    @override_settings(PAYPAL_CLIENT_ID="test-id", PAYPAL_CLIENT_SECRET="test-secret")
    def test_paypal_capture_rejects_order_for_other_payment_before_capturing(self):
        reg_pay = Payments.objects.create(
            name="Pramod Test", email=self.student.email, person_group="student",
            amount=Decimal("75.00"), is_paid=False, student=self.student,
        )
        other = Payments.objects.create(
            name="Pramod Test", email=self.student.email, person_group="student",
            amount=Decimal("75.00"), is_paid=False, student=self.student,
        )
        session = self.client.session
        session["registration_payment_id"] = reg_pay.id
        session.save()

        fake = FakePayPal()
        fake.add_order("ORD-OTHER", f"payment:{other.id}", "75.00")
        with fake.patch():
            res = self.client.post(reverse("capture_registration_payment"), data=json.dumps({"orderID": "ORD-OTHER"}), content_type="application/json")
        self.assertEqual(res.status_code, 400)
        self.assertEqual(res.json()["issue"], "ORDER_MISMATCH")
        self.assertFalse(any(c[1].endswith("/capture") for c in fake.calls), "must not capture money for the wrong payment")
        reg_pay.refresh_from_db()
        self.assertFalse(reg_pay.is_paid)

        # Pending capture (e.g. PayPal review) -> 202 pending, not marked paid (webhook finishes it).
        fake.add_order("ORD-PEND", f"payment:{reg_pay.id}", "75.00")
        fake.set_capture("ORD-PEND", 201, {
            "id": "ORD-PEND",
            "status": "COMPLETED",
            "purchase_units": [{"payments": {"captures": [{"id": "CAP-P", "status": "PENDING", "amount": {"currency_code": "USD", "value": "75.00"}}]}}],
        })
        with fake.patch():
            res = self.client.post(reverse("capture_registration_payment"), data=json.dumps({"orderID": "ORD-PEND"}), content_type="application/json")
        self.assertEqual(res.status_code, 202)
        self.assertEqual(res.json()["status"], "pending")
        reg_pay.refresh_from_db()
        self.assertFalse(reg_pay.is_paid)

        # If PayPal omits custom_id from the order, a correct-amount payment still succeeds.
        fake.add_order("ORD-NOCID", None, "75.00")
        with fake.patch():
            res = self.client.post(reverse("capture_registration_payment"), data=json.dumps({"orderID": "ORD-NOCID"}), content_type="application/json")
        self.assertEqual(res.status_code, 200)
        reg_pay.refresh_from_db()
        self.assertTrue(reg_pay.is_paid)

        # A client-supplied amount with no payment context never creates an order.
        session = self.client.session
        session.pop("registration_payment_id", None)
        session.save()
        with fake.patch():
            res = self.client.post(reverse("create_paypal_order"), data=json.dumps({"amount": "0.01"}), content_type="application/json")
        self.assertEqual(res.status_code, 400)

    def test_dated_logs_30_day_retention_and_access_payment_error_logging(self):
        from datetime import datetime, timedelta
        import logging
        import os
        import tempfile
        from home.logging_utils import DailyNamedFileHandler, log_payment_event

        today = datetime.now().date()
        old_35_days = (today - timedelta(days=35)).strftime("%Y-%m-%d")
        keep_20_days = (today - timedelta(days=20)).strftime("%Y-%m-%d")
        today_str = today.strftime("%Y-%m-%d")

        with tempfile.TemporaryDirectory() as tmpdir:
            old_file = os.path.join(tmpdir, f"{old_35_days}_payment.log")
            keep_file = os.path.join(tmpdir, f"{keep_20_days}_payment.log")
            with open(old_file, "w") as f:
                f.write("old log\n")
            with open(keep_file, "w") as f:
                f.write("recent log\n")

            handler = DailyNamedFileHandler(log_dir=tmpdir, log_name="payment", retention_days=30)
            try:
                expected_today_file = os.path.join(tmpdir, f"{today_str}_payment.log")
                self.assertTrue(os.path.exists(expected_today_file))
                self.assertFalse(os.path.exists(old_file))
                self.assertTrue(os.path.exists(keep_file))
            finally:
                handler.close()

        # Verify Django's configured logs/ directory files receive access, payment, and error entries
        self.client.force_login(self.student_user)
        self.client.get(reverse("student_inactive"))
        log_payment_event("TEST_PAYMENT_AUDIT", student_id=self.student.id, amount="10.00")
        log_payment_event("TEST_PAYMENT_ERR_AUDIT", level="ERROR", student_id=self.student.id, reason="test error")

        for handler in logging.getLogger("access").handlers + logging.getLogger("payment").handlers + logging.getLogger("error").handlers:
            handler.flush()

        logs_dir = settings.LOG_DIR
        access_log = os.path.join(logs_dir, f"{today_str}_access.log")
        payment_log = os.path.join(logs_dir, f"{today_str}_payment.log")
        error_log = os.path.join(logs_dir, f"{today_str}_error.log")

        self.assertTrue(os.path.exists(access_log))
        self.assertTrue(os.path.exists(payment_log))
        self.assertTrue(os.path.exists(error_log))

        with open(access_log, "r", encoding="utf-8") as f:
            self.assertIn("/student/inactive/", f.read())
        with open(payment_log, "r", encoding="utf-8") as f:
            pay_contents = f.read()
            self.assertIn("TEST_PAYMENT_AUDIT", pay_contents)
            self.assertIn("TEST_PAYMENT_ERR_AUDIT", pay_contents)
        with open(error_log, "r", encoding="utf-8") as f:
            self.assertIn("TEST_PAYMENT_ERR_AUDIT", f.read())


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class ChatbotOfflineAndGroundingTests(TestCase):
    def setUp(self):
        self.user = Users.objects.create_user(
            username="chat_admin_creator",
            email="creator@example.com",
            password="Password123!",
        )
        self.qual = Qualifications.objects.create(
            qualification_name="High School",
            display_order=1,
            created_by=self.user,
            updated_by=self.user,
        )
        self.course_bth = Courses.objects.create(
            course_name="Bachelor of Theology (B.Th.)",
            course_code="BTH",
            highest_qualification=self.qual,
            credit_hours=Decimal("60.00"),
            fees=None,
            description="<p>Four year biblical foundation program.</p>",
            status=1,
            created_by=self.user,
            updated_by=self.user,
        )
        self.course_mdiv = Courses.objects.create(
            course_name="Master of Divinity (M.Div.)",
            course_code="MDIV",
            highest_qualification=self.qual,
            credit_hours=Decimal("90.00"),
            fees=None,
            description="<p>Premier graduate ministry degree.</p>",
            status=1,
            created_by=self.user,
            updated_by=self.user,
        )
        from home.models import Pages
        Pages.objects.create(
            code="Fees-Structure",
            title="Fees Structure",
            description="<p>Undergraduate Level Tuition is $100.00 per credit hour. Master's Level is $150.00.</p>",
            status=1,
            created_by=self.user,
            updated_by=self.user,
        )
        Pages.objects.create(
            code="Admission-Process",
            title="Admission Process",
            description="<p>Complete the online form at www.mytts.org and upload supporting documents.</p>",
            status=1,
            created_by=self.user,
            updated_by=self.user,
        )
        self.branch = Branches.objects.create(
            branch_name="HERMENEUTICS",
            branch_code="HM100",
            created_by=self.user,
            updated_by=self.user,
        )
        Subjects.objects.create(
            branches=self.branch,
            subject_name="FOUNDATION OF HERMENEUTICS",
            subject_code="FH001",
            no_of_exams=2,
            class_hours=Decimal("4.00"),
            status=True,
            created_by=self.user,
            updated_by=self.user,
        )
        Languages.objects.create(
            language_name="English",
            status=True,
            created_by=self.user,
            updated_by=self.user,
        )

    def test_build_context_includes_live_db_courses_pages_and_subjects(self):
        from home.ai_service import build_seminary_context

        ctx = build_seminary_context()
        self.assertIn("Bachelor of Theology (B.Th.)", ctx)
        self.assertIn("60 Credit Hours", ctx)
        self.assertIn("90 Credit Hours", ctx)
        self.assertIn("$100.00 per credit hour", ctx)
        self.assertIn("FOUNDATION OF HERMENEUTICS", ctx)
        self.assertNotIn("110 Credit Hours", ctx)
        self.assertNotIn("$1,010.00", ctx)

    @patch("home.ai_service.requests.post")
    def test_chatbot_falls_back_to_database_when_ai_is_offline(self, mock_post):
        import requests

        mock_post.side_effect = requests.exceptions.ConnectionError("AI offline")

        res_courses = self.client.post(
            reverse("chatbot_api"),
            data=json.dumps({"message": "List all active courses", "history": []}),
            content_type="application/json",
        )
        self.assertEqual(res_courses.status_code, 200)
        body = res_courses.json()
        self.assertEqual(body["status"], "success")
        self.assertEqual(body["source"], "database")
        self.assertIn("Bachelor of Theology (B.Th.)", body["reply"])
        self.assertIn("60 Credit Hours", body["reply"])
        self.assertIn("Master of Divinity (M.Div.)", body["reply"])

        res_fees = self.client.post(
            reverse("chatbot_api"),
            data=json.dumps({"message": "What are the tuition fees?", "history": []}),
            content_type="application/json",
        )
        self.assertEqual(res_fees.status_code, 200)
        fees_body = res_fees.json()
        self.assertEqual(fees_body["source"], "database")
        self.assertIn("$100.00 per credit hour", fees_body["reply"])

        res_sub = self.client.post(
            reverse("chatbot_api"),
            data=json.dumps({"message": "Do you teach Hermeneutics?", "history": []}),
            content_type="application/json",
        )
        self.assertEqual(res_sub.status_code, 200)
        self.assertIn("FOUNDATION OF HERMENEUTICS", res_sub.json()["reply"])

        res_unmatched = self.client.post(
            reverse("chatbot_api"),
            data=json.dumps({"message": "What is the weather in Tokyo?", "history": []}),
            content_type="application/json",
        )
        self.assertEqual(res_unmatched.status_code, 200)
        self.assertIn("did not find an exact topic match", res_unmatched.json()["reply"])

    @patch("home.ai_service.get_api_key", return_value=None)
    def test_chatbot_works_from_db_without_api_key(self, _mock_key):
        res = self.client.post(
            reverse("chatbot_api"),
            data=json.dumps({"message": "How does the admission process work?", "history": []}),
            content_type="application/json",
        )
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertEqual(data["source"], "database")
        self.assertIn("upload supporting documents", data["reply"])
        self.assertNotIn("having trouble", data["reply"].lower())

    @patch("home.ai_service.get_api_key", return_value="test-key")
    @patch("home.ai_service.requests.post")
    def test_chatbot_uses_ai_when_online_with_db_context(self, mock_post, _mock_key):
        ok_resp = Mock(status_code=200)
        ok_resp.json.return_value = {
            "candidates": [{
                "content": {
                    "parts": [{"text": "B.Th. requires 60 credit hours. [View](/courses/BTH/)"}]
                }
            }]
        }
        mock_post.return_value = ok_resp

        res = self.client.post(
            reverse("chatbot_api"),
            data=json.dumps({"message": "Tell me about B.Th", "history": []}),
            content_type="application/json",
        )
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertEqual(data["status"], "success")
        self.assertEqual(data["source"], "ai")
        self.assertEqual(data["model"], "gemini-3.5-flash")
        self.assertIn("60 credit hours", data["reply"])
        sent_system_text = mock_post.call_args.kwargs["json"]["system_instruction"]["parts"][0]["text"]
        self.assertIn("Bachelor of Theology (B.Th.)", sent_system_text)
        self.assertIn("$100.00 per credit hour", sent_system_text)


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class PendingCertificateUploadTests(TestCase):
    def setUp(self):
        import tempfile
        self._tmp_media = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp_media.cleanup)
        self._media_override = override_settings(MEDIA_ROOT=self._tmp_media.name)
        self._media_override.enable()
        self.addCleanup(self._media_override.disable)

        self.role_student = Roles.objects.create(name="Student", guard_name="web")
        self.role_admin = Roles.objects.create(name="Admin", guard_name="web")

        self.admin_user = Users.objects.create(
            name="Super Admin",
            email="admin@mytts.org",
            username="admin@mytts.org",
            is_active=True,
            is_staff=True,
            is_superuser=True,
        )
        self.admin_user.set_password("secret123")
        self.admin_user.save()
        RoleUsers.objects.create(user=self.admin_user, role=self.role_admin)

        self.language = Languages.objects.create(
            language_name="English",
            status=True,
            created_by=self.admin_user,
            updated_by=self.admin_user,
        )
        self.qualification = Qualifications.objects.create(
            qualification_name="Master",
            display_order=1,
            status=True,
            created_by=self.admin_user,
            updated_by=self.admin_user,
        )
        self.course = Courses.objects.create(
            course_code="MDIV",
            course_name="Master of Divinity (M.Div.)",
            highest_qualification=self.qualification,
            credit_hours=90,
            fees=150.0,
            status=1,
            created_by=self.admin_user,
            updated_by=self.admin_user,
        )

        self.student_user = Users.objects.create(
            name="Cert Student",
            email="certstudent@example.com",
            username="certstudent@example.com",
            is_active=True,
        )
        self.student_user.set_password("secret123")
        self.student_user.save()
        RoleUsers.objects.create(user=self.student_user, role=self.role_student)

        from django.core.files.uploadedfile import SimpleUploadedFile
        self.student = Students.objects.create(
            student_id="TTSMDIV999",
            user=self.student_user,
            first_name="Cert",
            last_name="Student",
            email="certstudent@example.com",
            timezone="UTC",
            language=self.language,
            course_applied=self.course,
            certificate1=SimpleUploadedFile("initial_cert1.pdf", b"%PDF-1.4 initial", content_type="application/pdf"),
            status=False,
            active=False,
            is_paid=False,
        )

    def test_inactive_screen_shows_pending_certificates_and_allows_uploading_remaining(self):
        from django.core.files.uploadedfile import SimpleUploadedFile

        self.client.force_login(self.student_user)
        res = self.client.get(reverse("student_inactive"))
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, "Pending Payment Details")
        self.assertContains(res, "Upload Remaining Certificates (4 Pending)")
        self.assertContains(res, 'name="certificate2"')
        self.assertContains(res, 'name="certificate5"')
        # Certificate 1 is already uploaded so it should not appear as a pending upload input
        self.assertNotContains(res, 'name="certificate1"')

        # Invalid extension should be rejected safely
        bad_res = self.client.post(
            reverse("inactive_upload_certificates"),
            {"certificate2": SimpleUploadedFile("bad.exe", b"MZ", content_type="application/octet-stream")},
            follow=True,
        )
        self.assertEqual(bad_res.status_code, 200)
        self.student.refresh_from_db()
        self.assertFalse(bool(self.student.certificate2))

        # Valid upload saves pending slots only and preserves certificate1
        orig_cert1 = self.student.certificate1.name
        ok_res = self.client.post(
            reverse("inactive_upload_certificates"),
            {
                "certificate1": SimpleUploadedFile("overwrite.pdf", b"%PDF-1.4 hack", content_type="application/pdf"),
                "certificate2": SimpleUploadedFile("rec.pdf", b"%PDF-1.4 rec", content_type="application/pdf"),
                "certificate3": SimpleUploadedFile("id.png", b"\x89PNG\r\n\x1a\n", content_type="image/png"),
            },
            follow=True,
        )
        self.assertEqual(ok_res.status_code, 200)
        self.student.refresh_from_db()
        self.assertEqual(self.student.certificate1.name, orig_cert1)
        self.assertTrue(bool(self.student.certificate2))
        self.assertTrue(bool(self.student.certificate3))
        self.assertContains(ok_res, "Upload Remaining Certificates (2 Pending)")

    def test_student_profile_allows_uploading_remaining_certificates(self):
        from django.core.files.uploadedfile import SimpleUploadedFile

        self.student.active = True
        self.student.is_paid = True
        self.student.status = True
        self.student.save()

        self.client.force_login(self.student_user)
        profile_res = self.client.get(reverse("student_profile_view"))
        self.assertEqual(profile_res.status_code, 200)
        self.assertContains(profile_res, "Upload Remaining Certificates (4 Pending)")
        self.assertContains(profile_res, self.student.get_certificate1_url)
        self.assertNotContains(profile_res, "Opening Photo...")

        up_res = self.client.post(
            reverse("student_profile_view"),
            {
                "action": "upload_certificates",
                "certificate4": SimpleUploadedFile("doc4.pdf", b"%PDF-1.4 doc4", content_type="application/pdf"),
            },
            follow=True,
        )
        self.assertEqual(up_res.status_code, 200)
        self.student.refresh_from_db()
        self.assertTrue(bool(self.student.certificate4))
        self.assertContains(up_res, "Upload Remaining Certificates (3 Pending)")

    def test_admin_student_detail_allows_uploading_remaining_certificates(self):
        from django.core.files.uploadedfile import SimpleUploadedFile

        # Students cannot post to the admin upload endpoint
        self.client.force_login(self.student_user)
        stu_res = self.client.post(
            reverse("admin_upload_student_certificates", args=[self.student.id]),
            {"certificate2": SimpleUploadedFile("rec.pdf", b"%PDF-1.4 rec", content_type="application/pdf")},
        )
        self.assertEqual(stu_res.status_code, 302)
        self.student.refresh_from_db()
        self.assertFalse(bool(self.student.certificate2))

        # Admin can view pending certificate inputs and upload all remaining certificates
        self.client.force_login(self.admin_user)
        detail_res = self.client.get(reverse("student_detail", args=[self.student.id]))
        self.assertEqual(detail_res.status_code, 200)
        self.assertContains(detail_res, "Upload Remaining Certificates (4 Pending)")

        admin_up_res = self.client.post(
            reverse("admin_upload_student_certificates", args=[self.student.id]),
            {
                "certificate2": SimpleUploadedFile("c2.pdf", b"%PDF-1.4 c2", content_type="application/pdf"),
                "certificate3": SimpleUploadedFile("c3.pdf", b"%PDF-1.4 c3", content_type="application/pdf"),
                "certificate4": SimpleUploadedFile("c4.pdf", b"%PDF-1.4 c4", content_type="application/pdf"),
                "certificate5": SimpleUploadedFile("c5.pdf", b"%PDF-1.4 c5", content_type="application/pdf"),
            },
            follow=True,
        )
        self.assertEqual(admin_up_res.status_code, 200)
        self.student.refresh_from_db()
        cert_status = self.student.get_certificate_status()
        self.assertTrue(cert_status["all_uploaded"])
        self.assertEqual(cert_status["pending_count"], 0)
        self.assertNotContains(admin_up_res, "id=\"adminUploadCertificatesForm\"")
        self.assertContains(admin_up_res, "5 / 5 Uploaded")


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class ZellePaymentTests(TestCase):
    def setUp(self):
        import tempfile
        self._tmp_media = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp_media.cleanup)
        self._media_override = override_settings(MEDIA_ROOT=self._tmp_media.name)
        self._media_override.enable()
        self.addCleanup(self._media_override.disable)

        self.role_student = Roles.objects.create(name="Student", guard_name="web")
        self.role_admin = Roles.objects.create(name="Admin", guard_name="web")

        self.admin_user = Users.objects.create(
            name="Super Admin",
            email="admin@mytts.org",
            username="admin@mytts.org",
            is_active=True,
            is_staff=True,
            is_superuser=True,
        )
        self.admin_user.set_password("secret123")
        self.admin_user.save()
        RoleUsers.objects.create(user=self.admin_user, role=self.role_admin)

        self.language = Languages.objects.create(
            language_name="English",
            status=True,
            created_by=self.admin_user,
            updated_by=self.admin_user,
        )
        self.qualification = Qualifications.objects.create(
            qualification_name="Master",
            display_order=1,
            status=True,
            created_by=self.admin_user,
            updated_by=self.admin_user,
        )
        self.course = Courses.objects.create(
            course_code="MDIV",
            course_name="Master of Divinity (M.Div.)",
            highest_qualification=self.qualification,
            credit_hours=90,
            fees=250.0,
            status=1,
            created_by=self.admin_user,
            updated_by=self.admin_user,
        )

        self.student_user = Users.objects.create(
            name="Zelle Student",
            email="zellestudent@example.com",
            username="zellestudent@example.com",
            is_active=True,
        )
        self.student_user.set_password("secret123")
        self.student_user.save()
        RoleUsers.objects.create(user=self.student_user, role=self.role_student)

        self.student = Students.objects.create(
            student_id="TTSMDIV777",
            user=self.student_user,
            first_name="Zelle",
            last_name="Student",
            email="zellestudent@example.com",
            timezone="UTC",
            language=self.language,
            course_applied=self.course,
            status=False,
            active=False,
            is_paid=False,
        )
        self.reg_payment = Payments.objects.create(
            student=self.student,
            name="Zelle Student",
            email="zellestudent@example.com",
            person_group="student",
            amount=Decimal("250.00"),
            message="Program registration",
            is_paid=False,
        )

    def test_inactive_zelle_upload_notifies_admin_and_displays_in_ledgers(self):
        from django.core.files.uploadedfile import SimpleUploadedFile

        self.client.force_login(self.student_user)
        inactive_res = self.client.get(reverse("student_inactive"))
        self.assertEqual(inactive_res.status_code, 200)
        self.assertContains(inactive_res, "Option 2 &middot; QR Code / Pay Link")
        self.assertContains(inactive_res, "Option 1 &middot; Instant")
        self.assertContains(inactive_res, "No screenshot upload is needed.")
        self.assertContains(inactive_res, "must upload a screenshot")
        self.assertContains(inactive_res, "img/zelle/allpayment.jpeg")
        self.assertContains(inactive_res, "https://www.paypal.com/ncp/payment/Z7R9L2LC4DWKS")
        self.assertContains(inactive_res, 'name="proof_method"')
        self.assertContains(inactive_res, "trinitytheologicalseminary@gmail.com")
        self.assertContains(inactive_res, "img/zelle/zelle.jpeg")

        # Reject invalid screenshot file type
        bad_res = self.client.post(
            reverse("inactive_submit_zelle"),
            {
                "item_keys": [f"payment:{self.reg_payment.id}"],
                "zelle_screenshot": SimpleUploadedFile("bad.exe", b"MZ", content_type="application/octet-stream"),
            },
            follow=True,
        )
        self.assertEqual(bad_res.status_code, 200)
        self.reg_payment.refresh_from_db()
        self.assertFalse(bool(self.reg_payment.zelle_screenshot))

        # Valid screenshot upload
        mail.outbox = []
        ok_res = self.client.post(
            reverse("inactive_submit_zelle"),
            {
                "item_keys": [f"payment:{self.reg_payment.id}"],
                "zelle_reference": "ZELLE-CONF-9988",
                "zelle_screenshot": SimpleUploadedFile("zelle_receipt.png", b"\x89PNG\r\n\x1a\n", content_type="image/png"),
            },
            follow=True,
        )
        self.assertEqual(ok_res.status_code, 200)
        self.reg_payment.refresh_from_db()
        self.assertFalse(self.reg_payment.is_paid)
        self.assertEqual(self.reg_payment.payment_method, "zelle")
        self.assertEqual(self.reg_payment.zelle_reference, "ZELLE-CONF-9988")
        self.assertTrue(bool(self.reg_payment.zelle_screenshot))
        self.assertIsNotNone(self.reg_payment.zelle_submitted_at)
        self.assertContains(ok_res, "Payment Verification Pending")
        self.assertContains(ok_res, self.reg_payment.get_zelle_screenshot_url)

        # Admin email notification sent
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("Zelle Payment Screenshot Submitted", mail.outbox[0].subject)
        self.assertIn("250.00", mail.outbox[0].body)
        self.assertIn("ZELLE-CONF-9988", mail.outbox[0].body)
        self.assertIn(self.reg_payment.get_zelle_screenshot_url, mail.outbox[0].body)

        # Admin student detail ledger shows Zelle badge, reference & screenshot link
        self.client.force_login(self.admin_user)
        admin_res = self.client.get(reverse("student_ledger", args=[self.student.id]))
        self.assertEqual(admin_res.status_code, 200)
        self.assertContains(admin_res, "Zelle Verification Pending")
        self.assertContains(admin_res, "View Zelle Screenshot")
        self.assertContains(admin_res, "ZELLE-CONF-9988")
        self.assertContains(admin_res, self.reg_payment.get_zelle_screenshot_url)

        # Admin payment detail page also displays Zelle proof
        pay_view_res = self.client.get(reverse("payments_view", args=[self.reg_payment.id]))
        self.assertEqual(pay_view_res.status_code, 200)
        self.assertContains(pay_view_res, "ZELLE-CONF-9988")
        self.assertContains(pay_view_res, self.reg_payment.get_zelle_screenshot_url)

        # Student my_payments ledger displays Zelle proof when active
        self.student.active = True
        self.student.is_paid = True
        self.student.save()
        self.client.force_login(self.student_user)
        stu_ledger = self.client.get(reverse("student_my_payments"))
        self.assertEqual(stu_ledger.status_code, 200)
        self.assertContains(stu_ledger, "ZELLE-CONF-9988")
        self.assertContains(stu_ledger, self.reg_payment.get_zelle_screenshot_url)

    def test_registration_and_confirm_payment_zelle_uploads(self):
        from django.core.files.uploadedfile import SimpleUploadedFile

        # 1. Registration checkout Zelle upload
        session = self.client.session
        session["registration_payment_id"] = self.reg_payment.id
        session.save()

        reg_get = self.client.get(reverse("registration_payment"))
        self.assertEqual(reg_get.status_code, 200)
        self.assertContains(reg_get, "Option 2 &middot; QR Code / Pay Link")
        self.assertContains(reg_get, "trinitytheologicalseminary@gmail.com")
        self.assertContains(reg_get, "img/zelle/zelle.jpeg")

        mail.outbox = []
        reg_post = self.client.post(
            reverse("submit_registration_zelle"),
            {
                "zelle_reference": "REG-ZELLE-101",
                "zelle_screenshot": SimpleUploadedFile("reg_zelle.jpg", b"\xff\xd8\xff\xe0", content_type="image/jpeg"),
            },
            follow=True,
        )
        self.assertEqual(reg_post.status_code, 200)
        self.reg_payment.refresh_from_db()
        self.assertEqual(self.reg_payment.payment_method, "zelle")
        self.assertEqual(self.reg_payment.zelle_reference, "REG-ZELLE-101")
        self.assertEqual(len(mail.outbox), 1)

        # 2. Confirm-payment Zelle upload for an active student repaying an invoice
        self.student.active = True
        self.student.is_paid = True
        self.student.save()
        inv = Payments.objects.create(
            student=self.student,
            code="ADMIN_FEE",
            name="Zelle Student",
            email="zellestudent@example.com",
            person_group="student",
            amount=Decimal("85.00"),
            message="Transcript fee",
            is_paid=False,
        )
        self.client.force_login(self.student_user)
        repay_res = self.client.get(reverse("student_repay_invoice", args=[inv.id]), follow=True)
        self.assertEqual(repay_res.status_code, 200)
        self.assertContains(repay_res, "Option 2 &middot; QR Code / Pay Link")
        self.assertContains(repay_res, "img/zelle/zelle.jpeg")

        mail.outbox = []
        confirm_post = self.client.post(
            reverse("confirm_payment_zelle"),
            {
                "zelle_reference": "INV-ZELLE-202",
                "zelle_screenshot": SimpleUploadedFile("inv_zelle.png", b"\x89PNG\r\n\x1a\n", content_type="image/png"),
            },
            follow=True,
        )
        self.assertEqual(confirm_post.status_code, 200)
        inv.refresh_from_db()
        self.assertEqual(inv.payment_method, "zelle")
        self.assertEqual(inv.zelle_reference, "INV-ZELLE-202")
        self.assertFalse(inv.is_paid)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("INV-ZELLE-202", mail.outbox[0].body)

    def test_apple_pay_proof_upload_and_admin_offline_method(self):
        from django.core.files.uploadedfile import SimpleUploadedFile

        self.client.force_login(self.student_user)

        # Invalid method is rejected and nothing is attached
        bad = self.client.post(
            reverse("inactive_submit_zelle"),
            {
                "item_keys": [f"payment:{self.reg_payment.id}"],
                "proof_method": "bitcoin",
                "zelle_screenshot": SimpleUploadedFile("r.png", b"\x89PNG\r\n\x1a\n", content_type="image/png"),
            },
            follow=True,
        )
        self.assertEqual(bad.status_code, 200)
        self.reg_payment.refresh_from_db()
        self.assertFalse(bool(self.reg_payment.zelle_screenshot))

        mail.outbox = []
        ok = self.client.post(
            reverse("inactive_submit_zelle"),
            {
                "item_keys": [f"payment:{self.reg_payment.id}"],
                "proof_method": "apple_pay",
                "zelle_reference": "APPLE-777",
                "zelle_screenshot": SimpleUploadedFile("apple.png", b"\x89PNG\r\n\x1a\n", content_type="image/png"),
            },
            follow=True,
        )
        self.assertEqual(ok.status_code, 200)
        self.reg_payment.refresh_from_db()
        self.assertEqual(self.reg_payment.payment_method, "apple_pay")
        self.assertEqual(self.reg_payment.payment_method_label, "Apple Pay")
        self.assertTrue(self.reg_payment.is_proof_pending)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("Apple Pay Payment Screenshot Submitted", mail.outbox[0].subject)
        self.assertNotIn("Zelle Recipient ID", mail.outbox[0].body)

        self.client.force_login(self.admin_user)
        admin_res = self.client.get(reverse("student_ledger", args=[self.student.id]))
        self.assertContains(admin_res, "Apple Pay Verification Pending")
        self.assertContains(admin_res, "View Apple Pay Screenshot")
        self.assertContains(admin_res, 'name="payment_method"')

        # Admin logs the payment offline, recording the method
        self.client.post(
            reverse("manual_mark_paid", args=[self.student.id]),
            {
                "payment_items": [f"payment:{self.reg_payment.id}"],
                "payment_method": "venmo",
                "payment_note": "Venmo verified",
            },
        )
        self.reg_payment.refresh_from_db()
        self.assertTrue(self.reg_payment.is_paid)
        self.assertEqual(self.reg_payment.payment_method, "venmo")


@override_settings(
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    PAYPAL_CLIENT_ID="test-client-id",
    PAYPAL_CLIENT_SECRET="test-client-secret",
)
class GuestMakePaymentTests(TestCase):
    def setUp(self):
        import tempfile
        self._tmp_media = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp_media.cleanup)
        self._media_override = override_settings(MEDIA_ROOT=self._tmp_media.name)
        self._media_override.enable()
        self.addCleanup(self._media_override.disable)

        self.role_admin = Roles.objects.create(name="Admin", guard_name="web")
        self.admin_user = Users.objects.create(
            name="Super Admin",
            email="admin@mytts.org",
            username="admin@mytts.org",
            is_active=True,
            is_staff=True,
            is_superuser=True,
        )
        self.admin_user.set_password("secret123")
        self.admin_user.save()
        RoleUsers.objects.create(user=self.admin_user, role=self.role_admin)

    @patch("home.views.requests.post")
    def test_guest_paypal_and_zelle_payments_notify_admin_email_and_dashboard(self, mock_recaptcha):
        from django.core.files.uploadedfile import SimpleUploadedFile

        mock_recaptcha.return_value = Mock(status_code=200, json=lambda: {"success": True})

        # 1. Guest submits /make-payment/ without logging in (PayPal flow)
        res_post = self.client.post(
            reverse("payment_options"),
            {
                "full_name": "Guest Donor",
                "email": "guest.donor@example.com",
                "phone_code": "1",
                "phone_number": "4045550199",
                "person_group": "guest",
                "amount": "120.00",
                "message": "Guest donation",
                "g-recaptcha-response": "ok",
            },
            follow=True,
        )
        self.assertEqual(res_post.status_code, 200)
        # Must NOT redirect to signin; must show guest checkout with PayPal and Zelle
        self.assertContains(res_post, "Complete Your Payment")
        self.assertContains(res_post, "paypal-button-container")
        self.assertContains(res_post, "Option 2 &middot; QR Code / Pay Link")
        self.assertContains(res_post, "trinitytheologicalseminary@gmail.com")
        self.assertContains(res_post, "img/zelle/zelle.jpeg")

        pp_payment = Payments.objects.filter(email="guest.donor@example.com").first()
        self.assertIsNotNone(pp_payment)
        self.assertEqual(pp_payment.code, "GUEST_PAY")
        self.assertEqual(pp_payment.person_group, "guest")
        self.assertEqual(pp_payment.phone, "14045550199")

        # Guest completes PayPal checkout without login
        mail.outbox = []
        fake = FakePayPal()
        with fake.patch():
            create_res = self.client.post(
                reverse("create_paypal_order"),
                data=json.dumps({"purpose": "invoice"}),
                content_type="application/json",
            )
            self.assertEqual(create_res.status_code, 200)
            order_id = create_res.json()["orderID"]

            cap_res = self.client.post(
                reverse("capture_paypal_order"),
                data=json.dumps({"orderID": order_id}),
                content_type="application/json",
            )
        self.assertEqual(cap_res.status_code, 200)
        self.assertEqual(cap_res.json()["status"], "success")
        pp_payment.refresh_from_db()
        self.assertTrue(pp_payment.is_paid)
        self.assertEqual(pp_payment.payment_method, "paypal")

        # Both admin notification and guest receipt email sent
        subjects = [m.subject for m in mail.outbox]
        self.assertTrue(any("Fee Payment Paid" in s and "Guest Donor" in s for s in subjects))
        self.assertTrue(any("Payment Receipt" in s for s in subjects))

        # Payment success page works for unauthenticated guest
        success_res = self.client.get(reverse("payment_success"))
        self.assertEqual(success_res.status_code, 200)
        self.assertContains(success_res, "Payment Successful")

        # 2. Guest submits a second payment via /make-payment/ using Zelle screenshot upload
        res_post2 = self.client.post(
            reverse("payment_options"),
            {
                "full_name": "Zelle Guest",
                "email": "zelle.guest@example.com",
                "phone_code": "1",
                "phone_number": "4045550122",
                "person_group": "guest",
                "amount": "95.00",
                "message": "Guest Zelle offering",
                "g-recaptcha-response": "ok",
            },
            follow=True,
        )
        self.assertEqual(res_post2.status_code, 200)

        mail.outbox = []
        zelle_res = self.client.post(
            reverse("confirm_payment_zelle"),
            {
                "zelle_reference": "GUEST-ZELLE-555",
                "zelle_screenshot": SimpleUploadedFile("guest_zelle.png", b"\x89PNG\r\n\x1a\n", content_type="image/png"),
            },
            follow=True,
        )
        self.assertEqual(zelle_res.status_code, 200)
        zelle_payment = Payments.objects.filter(email="zelle.guest@example.com").first()
        self.assertIsNotNone(zelle_payment)
        self.assertFalse(zelle_payment.is_paid)
        self.assertEqual(zelle_payment.payment_method, "zelle")
        self.assertEqual(zelle_payment.zelle_reference, "GUEST-ZELLE-555")
        self.assertTrue(bool(zelle_payment.zelle_screenshot))
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("Zelle Payment Screenshot Submitted", mail.outbox[0].subject)
        self.assertIn("Zelle Guest", mail.outbox[0].subject)

        # 3. Admin dashboard bell notifications and Recent Payments reflect both guest payments
        self.client.force_login(self.admin_user)
        dash_res = self.client.get(reverse("admin_index"))
        self.assertEqual(dash_res.status_code, 200)
        self.assertContains(dash_res, "Zelle Proof Pending")
        self.assertContains(dash_res, "Zelle Guest")
        self.assertContains(dash_res, "Payment Received")
        self.assertContains(dash_res, "Guest Donor")

        # 4. Admin can view guest Zelle payment and mark it Paid from payments_view
        view_res = self.client.get(reverse("payments_view", args=[zelle_payment.id]))
        self.assertEqual(view_res.status_code, 200)
        self.assertContains(view_res, "GUEST-ZELLE-555")
        self.assertContains(view_res, "Mark Payment as Paid")

        mark_res = self.client.post(reverse("manual_mark_payment_paid", args=[zelle_payment.id]), follow=True)
        self.assertEqual(mark_res.status_code, 200)
        zelle_payment.refresh_from_db()
        self.assertTrue(zelle_payment.is_paid)


class PayPalLiveConfigAndLoggingTests(TestCase):
    def setUp(self):
        cache.clear()

    def test_live_base_url_and_api_request_logging_never_leaks_secrets(self):
        from home.paypal_utils import (
            capture_and_verify_paypal_order,
            create_paypal_order_api,
            get_paypal_api_config,
        )

        secret_val = "super-secret-live-paypal-credential"
        with override_settings(
            PAYPAL_CLIENT_ID="live-client-id-123",
            PAYPAL_CLIENT_SECRET=secret_val,
            PAYPAL_MODE="live",
            PAYPAL_BASE_URL="https://api-m.paypal.com",
            PAYPAL_API_BASE="https://api-m.paypal.com",
        ):
            api_base, client_id, client_secret = get_paypal_api_config()
            self.assertEqual(api_base, "https://api-m.paypal.com")
            self.assertEqual(client_id, "live-client-id-123")
            self.assertEqual(client_secret, secret_val)

            fake = FakePayPal()
            with fake.patch(), self.assertLogs("payment", level="INFO") as cm:
                ok, order_id, _ = create_paypal_order_api(
                    Decimal("25.00"),
                    reference_id="REF-LIVE-1",
                    custom_id="payment:999",
                    description="Live Test Order",
                )
                self.assertTrue(ok)
                cap_ok, cap_id, _, _ = capture_and_verify_paypal_order(
                    order_id=order_id,
                    expected_amount_decimal=Decimal("25.00"),
                    expected_currency="USD",
                    expected_custom_id="payment:999",
                )
                self.assertTrue(cap_ok)
                self.assertEqual(cap_id, f"CAP-{order_id}")

            # Verify OAuth token, create order, get order, and capture all hit live PayPal host
            self.assertTrue(any(c[1] == "https://api-m.paypal.com/v1/oauth2/token" for c in fake.calls))
            self.assertTrue(all(c[1].startswith("https://api-m.paypal.com/") for c in fake.calls))

            joined_logs = "\n".join(cm.output)
            self.assertIn("[PAYPAL_API_REQUEST]", joined_logs)
            self.assertIn("[PAYPAL_API_RESPONSE]", joined_logs)
            self.assertIn("hostname=api-m.paypal.com", joined_logs)
            self.assertIn("endpoint=https://api-m.paypal.com/v1/oauth2/token", joined_logs)
            self.assertIn("endpoint=https://api-m.paypal.com/v2/checkout/orders", joined_logs)
            self.assertIn(f"order_id={order_id}", joined_logs)
            self.assertNotIn(secret_val, joined_logs)
            self.assertNotIn("tok_test", joined_logs)

    def test_paypal_base_url_fallback_supports_sandbox_when_explicitly_set(self):
        from home.paypal_utils import get_paypal_api_config

        with override_settings(
            PAYPAL_CLIENT_ID="sb-id",
            PAYPAL_CLIENT_SECRET="sb-secret",
            PAYPAL_MODE="sandbox",
            PAYPAL_API_BASE="",
            PAYPAL_BASE_URL="",
        ):
            api_base, _, _ = get_paypal_api_config()
            self.assertEqual(api_base, "https://api-m.sandbox.paypal.com")

        with override_settings(
            PAYPAL_CLIENT_ID="live-id",
            PAYPAL_CLIENT_SECRET="live-secret",
            PAYPAL_MODE="live",
            PAYPAL_API_BASE="",
            PAYPAL_BASE_URL="https://api-m.paypal.com",
        ):
            api_base, _, _ = get_paypal_api_config()
            self.assertEqual(api_base, "https://api-m.paypal.com")
