"""Student portal: 0% installment plan pages."""
import logging

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from home import installments as inst
from home.models import InstallmentPlan, Payments, StudentFeeAccount, Students
from home.permissions import student_or_church_user

logger = logging.getLogger(__name__)


def _student(request):
    return Students.objects.filter(user=request.user).first()


def _start_checkout(request, student, payment):
    """Hand the payment to the existing checkout page (PayPal, Zelle, Venmo, Apple Pay, card link)."""
    request.session["payment_temp"] = {
        "id": payment.id,
        "name": payment.name,
        "email": payment.email,
        "phone": payment.phone or "",
        "group": "student",
        "student_name": student.get_full_name(),
        "amount": f"{payment.amount:.2f}",
        "message": payment.message or "Installment plan payment",
    }
    request.session.modified = True
    from home.logging_utils import log_payment_event
    log_payment_event("FEE_PLAN_CHECKOUT_STARTED", student_id=student.id, payment_id=payment.id, amount=f"{payment.amount:.2f}")
    return redirect("student_confirm_payment")


def _pending_proof(account):
    return (
        Payments.objects.filter(
            fee_account=account, code=inst.PLAN_PAYMENT_CODE, is_paid=False, deleted_at__isnull=True,
        )
        .exclude(zelle_screenshot__in=("", None))
        .order_by("-id")
        .first()
    )


def _requested_amount(request, student, plan):
    """The amount picked on a "Make a payment" form."""
    choice = request.POST.get("pay_option")
    status = inst.student_billing_status(student)
    if choice == "due_now":
        return status["amount_due_now"]
    if choice == "next":
        nxt = status["next_installment"]
        return status["amount_due_now"] + (nxt.remaining if nxt else inst.ZERO)
    if choice == "payoff":
        return inst.plan_remaining(plan)
    return request.POST.get("custom_amount")


@login_required(login_url="signin")
@student_or_church_user
def student_fee_plan(request):
    student = _student(request)
    if not student:
        messages.error(request, "Student profile not found.")
        return redirect("signin")

    account = inst.billable_account(student)
    context = {"student": student, "account": account}
    if not account:
        return render(request, "student/fee_plan.html", context)

    plan = inst.get_plan(account)
    adjustments = [a for a in account.adjustments.all() if a.voided_at is None]
    context.update({
        "plan": plan,
        "fee_lines": [a for a in adjustments if a.kind in ("fee", "charge")],
        "reduction_lines": [a for a in adjustments if a.kind in ("discount", "credit")],
        "pending_proof": _pending_proof(account),
        "plan_self_created": inst.is_student_created(account),
        "gross_fee": account.original_fee + account.charges_total,
        "today": timezone.localdate(),
    })

    if account.status == StudentFeeAccount.STATUS_FINALIZED:
        net = account.net_amount
        min_first = inst.minimum_first_payment(net)
        context.update({
            "net_amount": net,
            "minimum_first_payment": min_first,
            "plan_choice": plan,
        })
    elif plan and plan.status in (InstallmentPlan.STATUS_ACTIVE, InstallmentPlan.STATUS_COMPLETED):
        installments = list(plan.installments.order_by("due_date", "sequence"))
        paid_total = inst.plan_paid_total(plan)
        remaining = inst.plan_remaining(plan)
        status = inst.student_billing_status(student)
        next_due = status["next_installment"]
        context.update({
            "installments": installments,
            "schedule": inst.schedule_rows(plan),
            "next_option_amount": status["amount_due_now"] + (next_due.remaining if next_due else inst.ZERO),
            "paid_total": paid_total,
            "remaining": remaining,
            "billing": status,
            "next_due": next_due,
            "suggested_amount": status["amount_due_now"] if status["amount_due_now"] > 0 else (next_due.remaining if next_due else remaining),
        })
    return render(request, "student/fee_plan.html", context)


@login_required(login_url="signin")
@student_or_church_user
@require_POST
def student_fee_plan_start(request):
    student = _student(request)
    account = inst.billable_account(student) if student else None
    if not account or account.status != StudentFeeAccount.STATUS_FINALIZED:
        messages.error(request, "There is no fee waiting for a plan.")
        return redirect("student_fee_plan")
    try:
        _, payment = inst.start_plan(
            account,
            first_payment=request.POST.get("first_payment"),
            plan_months=request.POST.get("plan_months"),
            monthly_amount=request.POST.get("monthly_amount") or None,
            frequency=request.POST.get("payment_frequency"),
        )
    except inst.PlanError as exc:
        messages.error(request, str(exc))
        return redirect("student_fee_plan")
    return _start_checkout(request, student, payment)


@login_required(login_url="signin")
@student_or_church_user
@require_POST
def student_fee_plan_pay(request):
    student = _student(request)
    account = inst.billable_account(student) if student else None
    plan = inst.get_plan(account) if account else None
    if not plan or plan.status != InstallmentPlan.STATUS_ACTIVE:
        messages.error(request, "There is no active plan to pay.")
        return redirect("student_fee_plan")

    try:
        payment = inst.create_plan_payment(account, _requested_amount(request, student, plan))
    except inst.PlanError as exc:
        messages.error(request, str(exc))
        return redirect("student_fee_plan")
    return _start_checkout(request, student, payment)


@login_required(login_url="signin")
def student_payment_pending(request):
    student = _student(request)
    if not student:
        return redirect("signin")
    if not student.active:
        return redirect("student_inactive")  # that screen has its own plan and payment panel
    status = inst.student_billing_status(student)
    if not status["restricted"]:
        return redirect("student_fee_plan")
    return render(request, "student/payment_pending.html", {
        "student": student,
        "billing": status,
        "account": inst.billable_account(student),
    })


@login_required(login_url="signin")
@student_or_church_user
@require_POST
def student_fee_plan_create(request):
    """Student turns selected unpaid items from My Payments into a plan account."""
    student = _student(request)
    if not student:
        messages.error(request, "Student profile not found.")
        return redirect("signin")
    try:
        account = inst.student_create_account(student, request.POST.getlist("item_keys"), actor=request.user)
    except inst.PlanError as exc:
        messages.error(request, str(exc))
        return redirect("student_my_payments")
    except Exception:
        logger.exception("Student %s could not create an installment account", student.id)
        messages.error(request, "We couldn't set up your plan just now. Please try again or contact the office.")
        return redirect("student_my_payments")
    messages.success(
        request,
        f"${account.net_amount:,.2f} is ready to pay in installments. Choose your first payment and plan length below.",
    )
    return redirect("student_fee_plan")


@login_required(login_url="signin")
@student_or_church_user
@require_POST
def student_fee_plan_undo(request):
    """Student drops a plan they set up, before the first payment, to pick different items."""
    student = _student(request)
    account = inst.student_open_account(student) if student else None
    if not account:
        return redirect("student_my_payments")
    try:
        inst.student_undo_account(account, actor=request.user)
    except inst.PlanError as exc:
        messages.error(request, str(exc))
        return redirect("student_fee_plan")
    messages.success(request, "Your plan setup was cancelled. The items are back on your balance.")
    return redirect("student_my_payments")


# ------------------------------------------------------------------------------
# Account status screen (/student/inactive/): same plan rules for students whose
# account is not active yet, who cannot open the portal pages above.
# ------------------------------------------------------------------------------

def inactive_plan_context(student, summary):
    """
    What the status screen shows about installments. `state` is one of:
    offer (pick items and a plan), draft (office preparing it), choose (fee ready, no plan picked),
    chosen (first payment to make), verifying (first payment proof sent), active.
    """
    try:
        account = inst.student_open_account(student)
        if account is None:
            items = inst.student_convertible_items(student, summary)
            return {"state": "offer", "keys": [i["key"] for i in items]} if items else None
        if account.status == StudentFeeAccount.STATUS_DRAFT:
            return {"state": "draft"}

        plan = inst.get_plan(account)
        proof = _pending_proof(account)
        ctx = {"account": account, "plan": plan, "proof": proof, "net": account.net_amount}
        if account.status == StudentFeeAccount.STATUS_FINALIZED:
            chosen = bool(plan and plan.status == InstallmentPlan.STATUS_PENDING)
            ctx["state"] = "verifying" if proof else ("chosen" if chosen else "choose")
            ctx["can_undo"] = inst.is_student_created(account) and not proof
            if chosen:
                ctx["schedule"] = inst.projected_rows(plan, account.net_amount)
            return ctx

        billing = inst.student_billing_status(student)
        nxt = billing["next_installment"]
        ctx.update({
            "state": "active",
            "schedule": inst.schedule_rows(plan),
            "paid_total": inst.plan_paid_total(plan),
            "remaining": inst.plan_remaining(plan),
            "billing": billing,
            "next_due": nxt,
            "next_option_amount": billing["amount_due_now"] + (nxt.remaining if nxt else inst.ZERO),
        })
        return ctx
    except Exception:
        logger.exception("Installment panel failed for inactive student %s", student.id)
        return None


def _back_to_inactive():
    return redirect(reverse("student_inactive") + "#inactivePayment")


@login_required(login_url="signin")
@require_POST
def inactive_plan_start(request):
    """Save the plan picked on the status screen; its first payment then shows there, ready to pay."""
    student = _student(request)
    if not student:
        messages.error(request, "Student profile not found.")
        return redirect("signin")
    try:
        with transaction.atomic():
            Students.objects.select_for_update().get(id=student.id)  # a double click must not open two plans
            account = inst.student_open_account(student)
            if account is None:
                account = inst.student_create_account(
                    student, request.POST.getlist("item_keys"), actor=request.user, source="the account status screen",
                )
            elif account.status != StudentFeeAccount.STATUS_FINALIZED:
                raise inst.PlanError("You already have an installment plan open.")
            _, payment = inst.start_plan(
                account,
                first_payment=request.POST.get("first_payment"),
                plan_months=request.POST.get("plan_months"),
                monthly_amount=request.POST.get("monthly_amount") or None,
                frequency=request.POST.get("payment_frequency"),
            )
    except inst.PlanError as exc:
        messages.error(request, str(exc))
        return _back_to_inactive()
    except Exception:
        logger.exception("Inactive student %s could not start an installment plan", student.id)
        messages.error(request, "We couldn't set up your plan just now. Please try again or contact the office.")
        return _back_to_inactive()
    # A PayPal window opened before this (for the full amount) must not be captured any more.
    request.session.pop("inactive_paypal_checkout", None)
    messages.success(request, f"Your plan is saved. Make your first payment of ${payment.amount:,.2f} below to start it.")
    return _back_to_inactive()


@login_required(login_url="signin")
@require_POST
def inactive_plan_pay(request):
    student = _student(request)
    account = inst.billable_account(student) if student else None
    plan = inst.get_plan(account) if account else None
    if not plan or plan.status != InstallmentPlan.STATUS_ACTIVE:
        messages.error(request, "There is no active plan to pay.")
        return _back_to_inactive()
    if _pending_proof(account):
        messages.error(request, "Your last payment is awaiting verification. You can make another once it is confirmed.")
        return _back_to_inactive()
    try:
        payment = inst.create_plan_payment(account, _requested_amount(request, student, plan))
    except inst.PlanError as exc:
        messages.error(request, str(exc))
        return _back_to_inactive()
    request.session.pop("inactive_paypal_checkout", None)
    messages.success(request, f"Your ${payment.amount:,.2f} installment payment is ready to pay below.")
    return _back_to_inactive()


@login_required(login_url="signin")
@require_POST
def inactive_plan_undo(request):
    student = _student(request)
    account = inst.student_open_account(student) if student else None
    if account:
        try:
            inst.student_undo_account(account, actor=request.user)
            request.session.pop("inactive_paypal_checkout", None)
            messages.success(request, "Your plan setup was cancelled. You can pay in full or choose another plan.")
        except inst.PlanError as exc:
            messages.error(request, str(exc))
    return _back_to_inactive()
