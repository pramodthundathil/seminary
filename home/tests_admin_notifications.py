"""Admin bell, notifications page (read/unread) and dashboard quick access."""
from django.test import TestCase
from django.urls import reverse

from home import admin_notifications as notif
from home.models import AdminNotificationRead, AdminSectionSeen, Payments, Permissions, RoleHasPermissions, Roles, RoleUsers, Students, Users
from home import tests_installments


class AdminNotificationTests(TestCase):
    setUp = tests_installments.InstallmentFlowTests.setUp

    def applicant(self, n):
        return Students.objects.create(
            student_id=f"APP{n:03d}", first_name=f"Applicant{n}", last_name="New", email=f"app{n}@example.com",
            timezone="UTC", language=self.student.language, course_applied=self.student.course_applied,
            country=self.student.country, citizenship=self.student.country, status=False, active=False, is_paid=True,
        )

    def test_bell_read_unread_and_page(self):
        apps = [self.applicant(n) for n in range(25)]
        self.client.force_login(self.admin)

        dash = self.client.get(reverse("admin_index"))
        self.assertEqual(dash.context["admin_notif_unread"], 25)
        self.assertEqual(len(dash.context["admin_notif_items"]), notif.DROPDOWN_SIZE)  # bell shows only the newest few
        self.assertContains(dash, reverse("admin_notifications"))

        # opening one marks it read and goes to the student
        key = f"student:{apps[0].id}"
        resp = self.client.get(reverse("admin_notification_open", args=[key]))
        self.assertRedirects(resp, reverse("student_detail", args=[apps[0].id]), fetch_redirect_response=False)
        self.assertTrue(AdminNotificationRead.objects.filter(user=self.admin, key=key).exists())
        self.assertEqual(self.client.get(reverse("admin_index")).context["admin_notif_unread"], 24)

        # page: 20 per page, unread tab, type filter
        page = self.client.get(reverse("admin_notifications"))
        self.assertEqual(len(page.context["page"].object_list), 20)
        self.assertEqual(len(self.client.get(reverse("admin_notifications") + "?page=2").context["page"].object_list), 5)
        self.assertEqual(self.client.get(reverse("admin_notifications") + "?show=unread").context["page"].paginator.count, 24)
        self.assertEqual(self.client.get(reverse("admin_notifications") + "?type=payment").context["page"].paginator.count, 0)

        # read / unread toggle
        self.client.post(reverse("admin_notification_mark"), {"key": key, "read": "0"})
        self.assertEqual(self.client.get(reverse("admin_index")).context["admin_notif_unread"], 25)
        self.client.post(reverse("admin_notification_mark"), {"key": key, "read": "1"})

        # mark all read; read state is per admin
        resp = self.client.post(reverse("admin_notifications_mark_all"), {"next": reverse("admin_notifications")})
        self.assertRedirects(resp, reverse("admin_notifications"), fetch_redirect_response=False)
        self.assertEqual(self.client.get(reverse("admin_index")).context["admin_notif_unread"], 0)
        self.assertContains(self.client.get(reverse("admin_index")), 'aria-label="Notifications"')  # no unread count on the bell

        # a new event after that shows up as unread again
        self.applicant(99)
        self.assertEqual(self.client.get(reverse("admin_index")).context["admin_notif_unread"], 1)

        # unsafe "next" is ignored
        resp = self.client.post(reverse("admin_notifications_mark_all"), {"next": "https://evil.example.com/"})
        self.assertRedirects(resp, reverse("admin_notifications"), fetch_redirect_response=False)

    def test_quick_access_counts_reset_after_visit(self):
        for n in range(3):
            self.applicant(n)
        self.client.force_login(self.admin)
        buttons = {b["key"]: b for b in self.client.get(reverse("admin_index")).context["quick_access"]}
        self.assertEqual(set(buttons), {"students", "exams", "assignments", "payments"})
        self.assertGreaterEqual(buttons["students"]["new"], 3)

        resp = self.client.get(buttons["students"]["url"])
        self.assertRedirects(resp, reverse("student_list"), fetch_redirect_response=False)
        buttons = {b["key"]: b for b in self.client.get(reverse("admin_index")).context["quick_access"]}
        self.assertEqual(buttons["students"]["new"], 0)
        self.applicant(50)
        buttons = {b["key"]: b for b in self.client.get(reverse("admin_index")).context["quick_access"]}
        self.assertEqual(buttons["students"]["new"], 1)

    def test_students_cannot_use_admin_notifications(self):
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(reverse("admin_notifications")).status_code, 302)
        self.assertEqual(self.client.post(reverse("admin_notifications_mark_all")).status_code, 302)

    def test_quick_access_and_bell_follow_role_permissions_like_the_sidebar(self):
        """A role without manage-payments gets no Payments button or payment notifications, even as a superuser."""
        role = Roles.objects.create(name="Assistant Admin", guard_name="web")
        perm = Permissions.objects.create(name="list-students", group_name="students", guard_name="web")
        RoleHasPermissions.objects.create(role=role, permission=perm)
        staff = Users.objects.create(name="Asst", email="asst@example.com", username="asst", is_active=True, is_superuser=True, is_staff=True)
        RoleUsers.objects.create(user=staff, role=role)
        self.applicant(1)
        Payments.objects.create(name="Payer", email="p@example.com", amount=50, is_paid=True, person_group="guest")
        self.client.force_login(staff)

        dash = self.client.get(reverse("admin_index"))
        self.assertEqual([b["key"] for b in dash.context["quick_access"]], ["students"])
        self.assertNotContains(dash, reverse("admin_quick_access", args=["payments"]))
        kinds = {n["kind"] for n in notif.build_feed(staff)}
        self.assertEqual(kinds, {"application"})

        resp = self.client.get(reverse("admin_quick_access", args=["payments"]))   # typed URL
        self.assertRedirects(resp, reverse("admin_index"), fetch_redirect_response=False)
        self.assertFalse(AdminSectionSeen.objects.filter(user=staff, section="payments").exists())
        self.assertRedirects(self.client.get(reverse("admin_quick_access", args=["students"])), reverse("student_list"), fetch_redirect_response=False)
