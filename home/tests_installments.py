"""Tests for 0% installment plans, built around the seminary's acceptance checks."""
from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import patch

from django.core import mail
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from home import installments as inst
from home.models import (
    Countries,
    Courses,
    FeeAdjustment,
    Installment,
    InstallmentPlan,
    InstallmentReminder,
    Languages,
    Payments,
    Qualifications,
    Roles,
    RoleUsers,
    StudentFeeAccount,
    Students,
    Users,
)

D = Decimal


class CalculationTests(TestCase):
    def test_minimum_first_payment_rounds_up(self):
        self.assertEqual(inst.minimum_first_payment(D("2400")), D("480.00"))
        self.assertEqual(inst.minimum_first_payment(D("1000.01")), D("200.01"))  # 200.002 -> 200.01

    def test_requirement_example_24_month(self):
        first, months, monthly = inst.validate_plan_request(D("2400"), D("480"), 24, None)
        self.assertEqual(inst.minimum_monthly_for_24(D("2400") - first), D("80.00"))
        schedule = inst.build_schedule(D("1920"), 24, date(2027, 1, 15), D("80"))
        self.assertEqual(len(schedule), 24)
        self.assertTrue(all(a == D("80.00") for _, _, a in schedule))
        schedule = inst.build_schedule(D("1920"), 24, date(2027, 1, 15), D("120"))
        self.assertEqual(len(schedule), 16)  # $120 clears it in 16 months
        self.assertEqual(sum(a for _, _, a in schedule), D("1920.00"))

    def test_rejects_first_payment_below_minimum(self):
        with self.assertRaises(inst.PlanError):
            inst.validate_plan_request(D("2400"), D("479.99"), 12)

    def test_rejects_monthly_below_minimum(self):
        with self.assertRaises(inst.PlanError):
            inst.validate_plan_request(D("2400"), D("480"), 24, D("79.99"))

    def test_equal_plans_absorb_rounding_on_last(self):
        schedule = inst.build_schedule(D("1000.00"), 6, date(2027, 1, 1))
        amounts = [a for _, _, a in schedule]
        self.assertEqual(len(amounts), 6)
        self.assertEqual(amounts[:5], [D("166.67")] * 5)
        self.assertEqual(amounts[5], D("166.65"))
        self.assertEqual(sum(amounts), D("1000.00"))
        schedule = inst.build_schedule(D("1920"), 12, date(2027, 1, 1))
        self.assertEqual([a for _, _, a in schedule], [D("160.00")] * 12)

    def test_due_dates_in_short_months(self):
        schedule = inst.build_schedule(D("600"), 6, date(2027, 1, 31))
        self.assertEqual([d for _, d, _ in schedule], [
            date(2027, 2, 28), date(2027, 3, 31), date(2027, 4, 30),
            date(2027, 5, 31), date(2027, 6, 30), date(2027, 7, 31),
        ])
        self.assertEqual(inst.add_months(date(2027, 12, 31), 2), date(2028, 2, 29))

    def test_no_installment_later_than_24_months(self):
        start = date(2027, 3, 10)
        schedule = inst.build_schedule(D("1920.01"), 24, start)
        self.assertLessEqual(schedule[-1][1], inst.add_months(start, 24))
        self.assertEqual(sum(a for _, _, a in schedule), D("1920.01"))

    def test_full_payment_upfront(self):
        first, months, monthly = inst.validate_plan_request(D("2400"), D("2400"), None)
        self.assertEqual(first, D("2400.00"))


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend", INSTALLMENT_REMINDER_DAYS=5)
class InstallmentFlowTests(TestCase):
    def setUp(self):
        self.admin_role = Roles.objects.create(name="Admin", guard_name="web")
        self.student_role = Roles.objects.create(name="Student", guard_name="web")
        self.admin = Users.objects.create(name="Admin", email="admin@example.com", username="admin", is_active=True, is_superuser=True, is_staff=True)
        self.admin.set_password("pw12345!")
        self.admin.save()
        RoleUsers.objects.create(user=self.admin, role=self.admin_role)
        lang = Languages.objects.create(language_name="English", status=True, created_by=self.admin, updated_by=self.admin)
        country = Countries.objects.create(sortname="US", name="United States", phonecode=1, created_at=timezone.now())
        qual = Qualifications.objects.create(qualification_name="BA", display_order=1, status=True, created_by=self.admin, updated_by=self.admin)
        course = Courses.objects.create(course_code="BTH", course_name="Bachelor of Theology", highest_qualification=qual,
                                        credit_hours=110, fees=0.0, status=1, created_by=self.admin, updated_by=self.admin)
        self.user = Users.objects.create(name="Jane Student", email="jane@example.com", username="jane@example.com", is_active=True)
        self.user.set_password("pw12345!")
        self.user.save()
        RoleUsers.objects.create(user=self.user, role=self.student_role)
        self.student = Students.objects.create(
            student_id="TTS001", user=self.user, first_name="Jane", last_name="Student", email="jane@example.com",
            timezone="UTC", language=lang, course_applied=course, country=country, citizenship=country,
            status=True, active=True, is_paid=True,
        )
        mail.outbox = []

    # helpers ---------------------------------------------------------------
    def make_account(self, fee="2600", discount="200"):
        account = StudentFeeAccount.objects.create(student=self.student, created_by=self.admin)
        inst.add_adjustment(account, "fee", fee, "Tuition", self.admin)
        if discount:
            inst.add_adjustment(account, "discount", discount, "Scholarship", self.admin)
        inst.finalize_account(account, self.admin)
        return StudentFeeAccount.objects.get(id=account.id)

    def confirm(self, payment):
        payment.is_paid = True
        payment.payment_method = "paypal"
        payment.save()  # the post_save signal applies it, as in every real confirmation flow

    def start_24(self, account, first="480", monthly="80"):
        plan, payment = inst.start_plan(account, D(first), 24, D(monthly))
        self.confirm(payment)
        plan.refresh_from_db()
        return plan

    # acceptance 1: admin finalizes a discounted fee --------------------------
    def test_finalized_discounted_fee_shows_net_and_plans(self):
        account = self.make_account()
        self.assertEqual(account.original_fee, D("2600.00"))
        self.assertEqual(account.discounts_total, D("200.00"))
        self.assertEqual(account.net_amount, D("2400.00"))
        self.client.force_login(self.user)
        resp = self.client.get(reverse("student_fee_plan"))
        self.assertEqual(resp.status_code, 200)
        for text in ("2400.00", "480.00", "6 months", "12 months", "Up to 24 months"):
            self.assertContains(resp, text)

    # acceptance 2: $480 minimum, then $1,920 balance with $80 minimum ---------
    def test_checkout_rejects_below_minimum_and_enforces_80_monthly(self):
        account = self.make_account()
        self.client.force_login(self.user)
        resp = self.client.post(reverse("student_fee_plan_start"), {"first_payment": "479.99", "plan_months": "24", "monthly_amount": "80"})
        self.assertRedirects(resp, reverse("student_fee_plan"), fetch_redirect_response=False)
        self.assertFalse(Payments.objects.filter(code=inst.PLAN_PAYMENT_CODE, deleted_at__isnull=True).exists())

        resp = self.client.post(reverse("student_fee_plan_start"), {"first_payment": "480", "plan_months": "24", "monthly_amount": "79"})
        self.assertFalse(Payments.objects.filter(code=inst.PLAN_PAYMENT_CODE, deleted_at__isnull=True).exists())

        resp = self.client.post(reverse("student_fee_plan_start"), {"first_payment": "480", "plan_months": "24", "monthly_amount": "80"})
        self.assertRedirects(resp, reverse("student_confirm_payment"), fetch_redirect_response=False)
        payment = Payments.objects.get(code=inst.PLAN_PAYMENT_CODE, deleted_at__isnull=True)
        self.assertEqual(payment.amount, D("480.00"))
        self.assertEqual(self.client.session["payment_temp"]["id"], payment.id)

        plan = InstallmentPlan.objects.get(account=account)
        self.assertEqual(plan.status, InstallmentPlan.STATUS_PENDING)
        self.assertFalse(plan.installments.exists())  # schedule only after confirmation

        self.confirm(payment)
        plan.refresh_from_db()
        self.assertEqual(plan.status, InstallmentPlan.STATUS_ACTIVE)
        monthly = list(plan.installments.filter(sequence__gt=0))
        self.assertEqual(len(monthly), 24)
        self.assertTrue(all(i.amount_due == D("80.00") for i in monthly))
        today = timezone.localdate()
        self.assertEqual(monthly[0].due_date, inst.add_months(today, 1))
        self.assertEqual(plan.final_due_date, inst.add_months(today, 24))
        self.assertEqual(inst.plan_remaining(plan), D("1920.00"))

    def test_confirming_twice_applies_once(self):
        plan = self.start_24(self.make_account())
        payment = plan.first_payment
        payment.save()
        inst.apply_confirmed_payment(payment)
        self.assertEqual(inst.plan_paid_total(plan), D("480.00"))

    # acceptance 3: reminders, Payment Pending, restricted content -------------
    def test_reminder_then_due_notice_then_restriction(self):
        plan = self.start_24(self.make_account())
        first_due = plan.installments.get(sequence=1).due_date
        mail.outbox = []

        result = inst.run_daily(today=first_due - timedelta(days=6))
        self.assertEqual(result["upcoming"], 0)
        result = inst.run_daily(today=first_due - timedelta(days=5))
        self.assertEqual(result["upcoming"], 1)
        self.assertIn("/student/fee-plan/", mail.outbox[-1].body)
        self.assertIn("80.00", mail.outbox[-1].subject)
        self.assertEqual(inst.run_daily(today=first_due - timedelta(days=4))["upcoming"], 0)  # never twice

        self.assertFalse(inst.is_access_restricted(self.student, today=first_due - timedelta(days=1)))
        self.assertTrue(inst.is_access_restricted(self.student, today=first_due))
        result = inst.run_daily(today=first_due)
        self.assertEqual(result["due"], 1)
        self.assertIn("Payment Pending", mail.outbox[-1].subject)

    def test_guard_blocks_content_but_keeps_billing_open(self):
        plan = self.start_24(self.make_account())
        Installment.objects.filter(plan=plan, sequence=1).update(due_date=timezone.localdate())
        self.client.force_login(self.user)
        for name in ("student_subjects", "student_exam_hall", "student_home"):
            resp = self.client.get(reverse(name))
            self.assertRedirects(resp, reverse("student_payment_pending"), fetch_redirect_response=False)
        resp = self.client.get(reverse("student_subject_detail", args=[1]))  # direct link
        self.assertRedirects(resp, reverse("student_payment_pending"), fetch_redirect_response=False)
        resp = self.client.get(reverse("student_payment_pending"))
        self.assertContains(resp, "Payment Pending")
        self.assertContains(resp, "80.00")
        self.assertEqual(self.client.get(reverse("student_fee_plan")).status_code, 200)
        self.assertEqual(self.client.get(reverse("student_my_payments")).status_code, 200)

    # acceptance 4: partial payment, restore, full payoff -------------------------
    def test_partial_payment_keeps_restriction_full_due_restores(self):
        account = self.make_account()
        plan = self.start_24(account)
        due = timezone.localdate()
        Installment.objects.filter(plan=plan, sequence=1).update(due_date=due)
        self.assertTrue(inst.is_access_restricted(self.student))

        self.confirm(inst.create_plan_payment(account, D("50")))
        self.assertTrue(inst.is_access_restricted(self.student))
        self.assertEqual(inst.amount_due_now(self.student), D("30.00"))

        mail.outbox = []
        self.confirm(inst.create_plan_payment(account, D("30")))
        self.assertFalse(inst.is_access_restricted(self.student))
        self.assertTrue(any("access restored" in m.subject.lower() for m in mail.outbox))

    def test_oldest_amount_first_and_full_payoff_ends_reminders(self):
        account = self.make_account()
        plan = self.start_24(account)
        self.confirm(inst.create_plan_payment(account, D("200")))  # covers #1, #2 and $40 of #3
        inst1, inst2, inst3 = plan.installments.filter(sequence__in=(1, 2, 3)).order_by("sequence")
        self.assertTrue(inst1.is_paid and inst2.is_paid)
        self.assertEqual(inst3.amount_paid, D("40.00"))

        self.confirm(inst.create_plan_payment(account, inst.plan_remaining(plan)))
        plan.refresh_from_db()
        account.refresh_from_db()
        self.assertEqual(plan.status, InstallmentPlan.STATUS_COMPLETED)
        self.assertEqual(account.status, StudentFeeAccount.STATUS_COMPLETED)
        last_due = plan.installments.order_by("-due_date").first().due_date
        self.assertEqual(inst.run_daily(today=last_due), {"upcoming": 0, "due": 0, "failed": 0})
        self.assertFalse(inst.is_access_restricted(self.student, today=last_due + timedelta(days=1)))

    # acceptance 5: everything due by the end of the plan --------------------------
    def test_missed_amounts_all_due_by_final_date(self):
        plan = self.start_24(self.make_account(), monthly="120")
        final = plan.final_due_date
        self.assertLessEqual(final, inst.add_months(plan.start_date, 24))
        self.assertEqual(inst.amount_due_now(self.student, today=final), D("1920.00"))

    # fee change on an active plan ---------------------------------------------
    def test_adjustment_keeps_history_and_deadline(self):
        account = self.make_account()
        plan = self.start_24(account, monthly="120")
        final_before = plan.final_due_date
        self.confirm(inst.create_plan_payment(account, D("120")))
        inst.add_adjustment(account, "discount", "300", "Extra scholarship", self.admin)
        plan.refresh_from_db()
        account.refresh_from_db()
        self.assertEqual(account.net_amount, D("2100.00"))
        self.assertLessEqual(plan.final_due_date, final_before)
        self.assertEqual(inst.plan_paid_total(plan), D("600.00"))
        total_due = sum(i.amount_due for i in plan.installments.all())
        self.assertEqual(total_due, D("2100.00"))
        self.assertEqual(plan.installments.get(sequence=1).amount_paid, D("120.00"))
        self.assertTrue(account.logs.filter(action="schedule_revised").exists())

    def test_lines_cannot_be_removed_after_finalizing(self):
        account = self.make_account()
        with self.assertRaises(inst.PlanError):
            inst.void_adjustment(account.adjustments.first(), self.admin)

    # existing balances --------------------------------------------------------
    def test_existing_invoice_folded_into_plan_is_not_double_counted(self):
        invoice = Payments.objects.create(
            code="ADMIN_FEE", name="Jane", email="jane@example.com", person_group="student",
            amount=D("1000.00"), message="Library fee", is_paid=False, student=self.student,
        )
        before = self.student.get_financial_summary()["balance_due"]
        account = StudentFeeAccount.objects.create(student=self.student)
        inst.include_invoice(account, invoice, self.admin)
        inst.add_adjustment(account, "fee", "1400", "Tuition", self.admin)
        inst.finalize_account(account, self.admin)
        summary = self.student.get_financial_summary()
        self.assertAlmostEqual(summary["balance_due"], before + 1400.0, places=2)
        self.assertNotIn(invoice.id, [i["payment_id"] for i in summary["outstanding_items"]])

        account = StudentFeeAccount.objects.get(id=account.id)
        plan, payment = inst.start_plan(account, account.net_amount, 6)  # pay in full
        self.confirm(payment)
        invoice.refresh_from_db()
        self.assertTrue(invoice.is_paid)
        self.assertAlmostEqual(self.student.get_financial_summary()["balance_due"], before - 1000.0, places=2)

    def test_admin_page_and_list_render(self):
        self.make_account()
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(reverse("admin_student_fee_plan", args=[self.student.id])).status_code, 200)
        self.assertEqual(self.client.get(reverse("admin_fee_plan_list")).status_code, 200)

    def test_admin_finalize_flow_via_page(self):
        self.client.force_login(self.admin)
        url = reverse("admin_student_fee_plan", args=[self.student.id])
        self.client.post(url, {"action": "create", "title": "Program Fees"})
        account = StudentFeeAccount.objects.get(student=self.student)
        self.client.post(url, {"action": "add_line", "account_id": account.id, "kind": "fee", "amount": "2600", "reason": "Tuition"})
        self.client.post(url, {"action": "add_line", "account_id": account.id, "kind": "discount", "amount": "200", "reason": "Merit"})
        self.client.post(url, {"action": "finalize", "account_id": account.id})
        account.refresh_from_db()
        self.assertEqual(account.status, StudentFeeAccount.STATUS_FINALIZED)
        self.assertEqual(account.net_amount, D("2400.00"))

    def test_student_cannot_open_admin_fee_page(self):
        self.client.force_login(self.user)
        resp = self.client.get(reverse("admin_student_fee_plan", args=[self.student.id]))
        self.assertNotEqual(resp.status_code, 200)


class StudentSelfServicePlanTests(TestCase):
    """Students convert unpaid items into a plan themselves; the plan rules stay the same."""

    setUp = InstallmentFlowTests.setUp
    make_account = InstallmentFlowTests.make_account
    confirm = InstallmentFlowTests.confirm

    def make_invoice(self, amount, student=None, **extra):
        student = student or self.student
        return Payments.objects.create(
            name="Jane Student", email="jane@example.com", phone="", student=student, amount=float(amount),
            code=extra.pop("code", "ADMIN_FEE"), message=extra.pop("message", "Tuition fee"), is_paid=False, **extra,
        )

    def test_my_payments_offers_conversion_of_unpaid_items(self):
        inv = self.make_invoice("1500")
        self.client.force_login(self.user)
        resp = self.client.get(reverse("student_my_payments"))
        self.assertContains(resp, "Pay in monthly installments")
        self.assertContains(resp, f'value="payment:{inv.id}"')

    def test_student_creates_finalized_account_and_same_rules_apply(self):
        inv = self.make_invoice("1500")
        self.client.force_login(self.user)
        resp = self.client.post(reverse("student_fee_plan_create"), {"item_keys": [f"payment:{inv.id}"]})
        self.assertRedirects(resp, reverse("student_fee_plan"), fetch_redirect_response=False)
        account = StudentFeeAccount.objects.get(student=self.student)
        self.assertEqual(account.status, StudentFeeAccount.STATUS_FINALIZED)
        self.assertEqual(account.net_amount, D("1500.00"))
        self.assertEqual(account.created_by, self.user)
        inv.refresh_from_db()
        self.assertEqual(inv.fee_account_id, account.id)

        # 20% minimum still enforced: 299.99 rejected, 300 accepted
        self.client.post(reverse("student_fee_plan_start"), {"first_payment": "299.99", "plan_months": "6"})
        self.assertFalse(Payments.objects.filter(code=inst.PLAN_PAYMENT_CODE, deleted_at__isnull=True).exists())
        self.client.post(reverse("student_fee_plan_start"), {"first_payment": "300", "plan_months": "9"})
        self.assertFalse(Payments.objects.filter(code=inst.PLAN_PAYMENT_CODE, deleted_at__isnull=True).exists())
        resp = self.client.post(reverse("student_fee_plan_start"), {"first_payment": "300", "plan_months": "12"})
        self.assertRedirects(resp, reverse("student_confirm_payment"), fetch_redirect_response=False)

    def test_cannot_include_other_students_or_plan_items_or_open_second_plan(self):
        other_user = Users.objects.create(name="Other", email="o@example.com", username="o@example.com", is_active=True)
        other = Students.objects.create(
            student_id="TTS002", user=other_user, first_name="O", last_name="X", email="o@example.com",
            timezone="UTC", language=self.student.language, course_applied=self.student.course_applied,
            country=self.student.country, citizenship=self.student.country, status=True, active=True, is_paid=True,
        )
        foreign = self.make_invoice("900", student=other)
        with self.assertRaises(inst.PlanError):
            inst.student_create_account(self.student, [f"payment:{foreign.id}"], self.user)
        with self.assertRaises(inst.PlanError):
            inst.student_create_account(self.student, [], self.user)
        self.assertFalse(StudentFeeAccount.objects.filter(student=self.student).exists())

        inv = self.make_invoice("500")
        inst.student_create_account(self.student, [f"payment:{inv.id}"], self.user)
        inv2 = self.make_invoice("200")
        with self.assertRaises(inst.PlanError):
            inst.student_create_account(self.student, [f"payment:{inv2.id}"], self.user)

    def test_student_can_undo_before_paying_but_not_after(self):
        inv = self.make_invoice("1000")
        account = inst.student_create_account(self.student, [f"payment:{inv.id}"], self.user)
        self.client.force_login(self.user)
        resp = self.client.post(reverse("student_fee_plan_undo"))
        self.assertRedirects(resp, reverse("student_my_payments"), fetch_redirect_response=False)
        account.refresh_from_db()
        inv.refresh_from_db()
        self.assertEqual(account.status, StudentFeeAccount.STATUS_CANCELLED)
        self.assertIsNone(inv.fee_account_id)

        account = inst.student_create_account(self.student, [f"payment:{inv.id}"], self.user)
        _, payment = inst.start_plan(account, D("200"), 6)
        self.confirm(payment)
        with self.assertRaises(inst.PlanError):
            inst.student_undo_account(StudentFeeAccount.objects.get(id=account.id), self.user)

    def test_admin_built_plan_cannot_be_undone_by_student(self):
        account = self.make_account()
        with self.assertRaises(inst.PlanError):
            inst.student_undo_account(account, self.user)
        self.client.force_login(self.user)
        resp = self.client.get(reverse("student_my_payments"))
        self.assertContains(resp, "Continue setup")
        self.assertNotContains(resp, "Change items")

    def test_schedule_rows_show_balance_after_each_payment(self):
        inv = self.make_invoice("850")
        account = inst.student_create_account(self.student, [f"payment:{inv.id}"], self.user)
        plan, payment = inst.start_plan(account, D("170"), 12)
        projected = inst.projected_rows(plan, account.net_amount)
        self.assertEqual(projected[0]["balance_after"], D("680.00"))
        self.assertEqual(projected[-1]["balance_after"], D("0.00"))
        self.confirm(payment)
        plan.refresh_from_db()
        rows = inst.schedule_rows(plan)
        self.assertEqual([r["status"] for r in rows[:3]], ["paid", "next", "upcoming"])
        self.assertEqual(rows[0]["balance_after"], D("680.00"))
        self.assertEqual(rows[1]["balance_after"], D("623.33"))
        self.assertEqual(rows[-1]["balance_after"], D("0.00"))

        self.client.force_login(self.user)
        resp = self.client.get(reverse("student_fee_plan"))
        self.assertContains(resp, "Balance after")
        self.assertContains(resp, "$623.33")
        self.assertContains(resp, "Next installment (due")
        self.assertContains(resp, "$56.67")  # cents kept (previously truncated by the |add filter)


class InactiveScreenPlanTests(TestCase):
    """Students whose account is not active choose and pay a plan on /student/inactive/, under the same rules."""

    setUp = InstallmentFlowTests.setUp
    confirm = InstallmentFlowTests.confirm
    make_invoice = StudentSelfServicePlanTests.make_invoice

    def go_inactive(self, **fields):
        for k, v in {"active": False, **fields}.items():
            setattr(self.student, k, v)
        self.student.save()
        self.client.force_login(self.user)
        self.url = reverse("student_inactive")

    def start(self, keys=(), first="300", months="12", **extra):
        return self.client.post(reverse("inactive_plan_start"), {"item_keys": list(keys), "first_payment": first, "plan_months": months, **extra})

    def test_full_flow_on_status_screen(self):
        inv = self.make_invoice("1500")
        self.go_inactive()
        self.assertContains(self.client.get(self.url), "Pay in installments")

        # below 20%: rejected and nothing is left behind
        self.start([f"payment:{inv.id}"], first="299.99")
        self.start([f"payment:{inv.id}"], months="9")
        self.start([f"payment:{inv.id}"], first="300", months="24", monthly_amount="49.99")
        self.start([f"payment:{inv.id}"], first="NaN")
        self.assertFalse(StudentFeeAccount.objects.exists())

        self.start([f"payment:{inv.id}"])
        payment = Payments.objects.get(code=inst.PLAN_PAYMENT_CODE)
        resp = self.client.get(self.url)
        self.assertContains(resp, f'value="payment:{payment.id}"')
        self.assertNotContains(resp, f'value="payment:{inv.id}"')
        self.assertContains(resp, "paypal-button-container")

        # the original invoice cannot be paid on the side (e.g. from an old tab)
        resp = self.client.post(reverse("inactive_create_paypal_order"), {"item_keys": [f"payment:{inv.id}"]}, content_type="application/json")
        self.assertEqual(resp.status_code, 400)

        self.confirm(payment)
        resp = self.client.get(self.url)
        self.assertContains(resp, "Your installment plan is active")
        self.assertEqual(resp.context["iplan"]["remaining"], D("1200.00"))

        self.client.post(reverse("inactive_plan_pay"), {"pay_option": "next"})
        nxt = Payments.objects.get(code=inst.PLAN_PAYMENT_CODE, is_paid=False, deleted_at__isnull=True)
        self.assertEqual(nxt.amount, D("100.00"))
        self.assertContains(self.client.get(self.url), f'value="payment:{nxt.id}"')

    def test_change_then_undo(self):
        inv = self.make_invoice("1500")
        self.go_inactive()
        self.start([f"payment:{inv.id}"])
        self.start(first="500", months="6")
        self.assertEqual(InstallmentPlan.objects.get().plan_months, 6)
        self.assertContains(self.client.get(self.url), "Change plan")
        self.client.post(reverse("inactive_plan_undo"))
        self.assertContains(self.client.get(self.url), f'value="payment:{inv.id}"')

    def test_admin_built_fee_can_be_chosen_here(self):
        InstallmentFlowTests.make_account(self)
        self.go_inactive()
        self.assertContains(self.client.get(self.url), "2400.00")
        self.start(first="480")
        self.assertEqual(Payments.objects.get(code=inst.PLAN_PAYMENT_CODE).amount, D("480.00"))
        self.assertNotContains(self.client.get(self.url), "Cancel plan and pay")

    def test_other_students_items_rejected(self):
        inv = self.make_invoice("900")
        Payments.objects.filter(id=inv.id).update(student=None)
        self.go_inactive()
        self.start([f"payment:{inv.id}"])
        self.assertFalse(StudentFeeAccount.objects.exists())

    def test_registration_fee_on_plan_is_not_demanded_in_full(self):
        inv = self.make_invoice("1000", code=None, message="Registration")
        self.student.course_applied.fees = 1000
        self.student.course_applied.save()
        self.go_inactive(is_paid=False)
        self.start([f"payment:{inv.id}"], first="200")
        count = Payments.objects.count()

        def login():
            return self.client.post(reverse("signin"), {"email": "jane@example.com", "password": "pw12345!"})
        home = reverse("student_home")
        self.assertRedirects(self.client.get(home), self.url, fetch_redirect_response=False)
        self.assertRedirects(self.client.get(reverse("registration_payment")), self.url, fetch_redirect_response=False)

        self.assertRedirects(login(), self.url, fetch_redirect_response=False)

        self.confirm(Payments.objects.get(code=inst.PLAN_PAYMENT_CODE))
        self.assertRedirects(login(), self.url, fetch_redirect_response=False)
        self.assertRedirects(self.client.get(home), self.url, fetch_redirect_response=False)
        self.student.active = True
        self.student.save()
        self.assertEqual(self.client.get(home).status_code, 200)
        self.assertRedirects(self.client.get(self.url), home, fetch_redirect_response=False)
        self.assertEqual(Payments.objects.count(), count)  # no duplicate full-fee invoice
        self.student.refresh_from_db()
        self.assertFalse(self.student.is_paid)
