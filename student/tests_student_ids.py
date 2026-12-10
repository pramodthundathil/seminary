from unittest.mock import patch

from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from home.models import Countries, Courses, Languages, Qualifications, Students, Users
from student import views
from student.student_ids import next_student_id


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class StudentIdTests(TestCase):
    def setUp(self):
        self.admin = Users.objects.create(name="Admin", email="admin@example.com", username="admin")
        by = {"created_by": self.admin, "updated_by": self.admin}
        self.lang = Languages.objects.create(language_name="English", status=True, **by)
        self.country = Countries.objects.create(sortname="US", name="United States", phonecode=1, created_at=timezone.now())
        qual = Qualifications.objects.create(qualification_name="BA", display_order=1, status=True, **by)
        self.mdiv, self.ath = (
            Courses.objects.create(course_code=code, course_name=code, highest_qualification=qual,
                                   credit_hours=90, fees=fees, status=1, **by)
            for code, fees in (("MDIV", 100.0), ("ATH", 0.0))
        )

    def user(self, username):
        return Users.objects.create(name=username, email=f"{username}@example.com", username=username)

    def register(self, email, course):
        return self.client.post(reverse("signup_student"), {
            "first_name": "New", "last_name": "Student", "email": email,
            "course_applied": course.id, "language": self.lang.id, "timezone": "UTC",
            "country": self.country.id, "citizenship": self.country.id,
        })

    def id_of(self, email):
        student = Students.objects.get(email=email)
        self.assertEqual(student.user.username, student.student_id)
        return student.student_id

    def test_registration_continues_past_old_random_ids(self):
        for username in ("TTSMDIV0001", "TTSMDIV058", "TTSMDIVFEA44", "TTSMDIV99297", "TTSMDIV053_dup1"):
            self.user(username)
        for email in ("a@example.com", "b@example.com"):
            self.assertEqual(self.register(email, self.mdiv).status_code, 302)
        self.assertEqual(self.id_of("a@example.com"), "TTSMDIV0059")
        self.assertEqual(self.id_of("b@example.com"), "TTSMDIV0060")

    def test_each_course_has_its_own_sequence(self):
        self.user("TTSMDIV0058")
        self.assertEqual(self.register("a@example.com", self.ath).status_code, 302)
        self.assertEqual(self.id_of("a@example.com"), "TTSATH0001")

    def test_sequence_passes_9999(self):
        self.user("TTSMDIV9999")
        self.user("TTSMDIV10000")
        self.assertEqual(next_student_id(self.mdiv), "TTSMDIV10001")

    def test_retries_when_another_registration_takes_the_number(self):
        self.user("TTSMDIV0001")
        with patch.object(views, "next_student_id", side_effect=["TTSMDIV0001", "TTSMDIV0002"]):
            self.assertEqual(self.register("a@example.com", self.mdiv).status_code, 302)
        self.assertEqual(self.id_of("a@example.com"), "TTSMDIV0002")
