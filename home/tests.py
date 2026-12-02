from datetime import timedelta
from decimal import Decimal
import json
from unittest.mock import Mock, patch

from django.conf import settings
from django.core import mail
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


@override_settings(
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    ADMIN_EMAIL="admin@mytts.org",
    DEFAULT_FROM_EMAIL="mytrinitytheologicalseminary@gmail.com",
    SITE_URL="https://mytts.org/",
)
class AdminEmailNotificationSystemTests(TestCase):
    def setUp(self):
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
        token_resp = Mock()
        token_resp.json.return_value = {"access_token": "tok"}
        cap_resp = Mock()
        cap_resp.json.return_value = {"status": "COMPLETED"}
        with patch("home.views.requests.post", side_effect=[token_resp, cap_resp]):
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
        with patch("home.views.requests.post", side_effect=[token_resp, cap_resp]):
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
        with patch("student.views.requests.post", side_effect=[token_resp, cap_resp]):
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
        with patch("student.views.requests.post", side_effect=[token_resp, cap_resp]):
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

        admin_res = self.client.get(reverse("student_detail", args=[self.student.id]))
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
        token_resp = Mock()
        token_resp.json.return_value = {"access_token": "tok_test"}
        order_resp = Mock()
        order_resp.json.return_value = {"id": "PP-ORDER-999"}

        with patch("student.views.requests.post", side_effect=[token_resp, order_resp]) as mock_post:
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
        self.assertEqual(create_data["orderID"], "PP-ORDER-999")
        self.assertEqual(create_data["amount"], "4650.00")
        # Verify exact server-side amount sent to PayPal
        sent_payload = mock_post.call_args_list[1].kwargs["json"]
        self.assertEqual(sent_payload["purchase_units"][0]["amount"]["value"], "4650.00")

        # 1. Reject mismatched orderID
        bad_order_res = self.client.post(
            reverse("inactive_capture_paypal_order"),
            data=json.dumps({"orderID": "SPOOFED-ORDER"}),
            content_type="application/json",
        )
        self.assertEqual(bad_order_res.status_code, 400)

        # 2. Reject underpaid capture amount from PayPal
        underpaid_cap_resp = Mock()
        underpaid_cap_resp.json.return_value = {
            "id": "PP-ORDER-999",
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
        }
        with patch("student.views.requests.post", side_effect=[token_resp, underpaid_cap_resp]):
            tamper_res = self.client.post(
                reverse("inactive_capture_paypal_order"),
                data=json.dumps({"orderID": "PP-ORDER-999"}),
                content_type="application/json",
            )
        self.assertEqual(tamper_res.status_code, 400)
        fee1.refresh_from_db()
        fee2.refresh_from_db()
        self.assertFalse(fee1.is_paid)
        self.assertFalse(fee2.is_paid)

        # 3. Valid capture marks both items paid and sends emails
        mail.outbox = []
        valid_cap_resp = Mock()
        valid_cap_resp.json.return_value = {
            "id": "PP-ORDER-999",
            "status": "COMPLETED",
            "purchase_units": [{
                "payments": {
                    "captures": [{
                        "id": "CAP-VALID-123",
                        "status": "COMPLETED",
                        "amount": {"currency_code": "USD", "value": "4650.00"},
                    }]
                }
            }],
        }
        with patch("student.views.requests.post", side_effect=[token_resp, valid_cap_resp]):
            cap_res = self.client.post(
                reverse("inactive_capture_paypal_order"),
                data=json.dumps({"orderID": "PP-ORDER-999"}),
                content_type="application/json",
            )
        self.assertEqual(cap_res.status_code, 200)
        self.assertEqual(cap_res.json()["status"], "success")
        self.assertEqual(cap_res.json()["transaction_id"], "CAP-VALID-123")

        fee1.refresh_from_db()
        fee2.refresh_from_db()
        self.assertTrue(fee1.is_paid)
        self.assertTrue(fee2.is_paid)
        self.assertIn("CAP-VALID-123", fee1.message)
        self.assertEqual(self.student.get_balance_due(), 0.0)
        self.assertTrue(len(mail.outbox) >= 2)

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

        token_resp = Mock()
        token_resp.json.return_value = {"access_token": "tok_live"}
        bad_reg_cap = Mock()
        bad_reg_cap.json.return_value = {
            "id": "ORD-REG-1",
            "status": "COMPLETED",
            "purchase_units": [{"payments": {"captures": [{"id": "CAP-BAD", "status": "COMPLETED", "amount": {"currency_code": "USD", "value": "1.00"}}]}}],
        }
        with patch("home.paypal_utils.requests.post", side_effect=[token_resp, bad_reg_cap]) as mock_post:
            bad_res = self.client.post(
                reverse("capture_registration_payment"),
                data=json.dumps({"orderID": "ORD-REG-1"}),
                content_type="application/json",
            )
        self.assertEqual(bad_res.status_code, 400)
        self.assertTrue(mock_post.call_args_list[0].args[0].startswith("https://api-m.paypal.com/"))

        good_reg_cap = Mock()
        good_reg_cap.json.return_value = {
            "id": "ORD-REG-1",
            "status": "COMPLETED",
            "purchase_units": [{"payments": {"captures": [{"id": "CAP-REG-99", "status": "COMPLETED", "amount": {"currency_code": "USD", "value": "200.00"}}]}}],
        }
        with patch("home.paypal_utils.requests.post", side_effect=[token_resp, good_reg_cap]):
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

        good_inv_cap = Mock()
        good_inv_cap.json.return_value = {
            "id": "ORD-INV-1",
            "status": "COMPLETED",
            "purchase_units": [{"payments": {"captures": [{"id": "CAP-INV-77", "status": "COMPLETED", "amount": {"currency_code": "USD", "value": "75.00"}}]}}],
        }
        with patch("home.paypal_utils.requests.post", side_effect=[token_resp, good_inv_cap]):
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
        good_ret_cap = Mock()
        good_ret_cap.json.return_value = {
            "id": "ORD-RET-1",
            "status": "COMPLETED",
            "purchase_units": [{"payments": {"captures": [{"id": "CAP-RET-35", "status": "COMPLETED", "amount": {"currency_code": "USD", "value": "35.00"}}]}}],
        }
        with patch("home.paypal_utils.requests.post", side_effect=[token_resp, good_ret_cap]):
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
        fail_sig = Mock(status_code=200)
        fail_sig.json.return_value = {"verification_status": "FAILURE"}
        with patch("home.paypal_utils.requests.post", side_effect=[token_resp, fail_sig]):
            bad_wh = self.client.post(reverse("paypal_webhook"), data=json.dumps(wh_event), content_type="application/json")
        self.assertEqual(bad_wh.status_code, 400)
        wh_pay.refresh_from_db()
        self.assertFalse(wh_pay.is_paid)

        ok_sig = Mock(status_code=200)
        ok_sig.json.return_value = {"verification_status": "SUCCESS"}
        with patch("home.paypal_utils.requests.post", side_effect=[token_resp, ok_sig]):
            good_wh = self.client.post(reverse("paypal_webhook"), data=json.dumps(wh_event), content_type="application/json")
        self.assertEqual(good_wh.status_code, 200)
        wh_pay.refresh_from_db()
        self.assertTrue(wh_pay.is_paid)
        self.assertIn("Txn: CAP-WH-120", wh_pay.message)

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
