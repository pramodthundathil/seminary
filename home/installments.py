"""
Student fee installment plans (0% interest).

Rules (from the seminary's requirement):
- First payment: at least 20% of the finalized net fee, rounded UP to the cent.
- The student picks how often to pay: monthly, quarterly, every 6 months or yearly.
  An installment interval can never be longer than the plan (no yearly on a 6-month plan).
- 6 / 12-month plans: equal installments; the last one absorbs rounding.
- 24-month plan: the student picks the amount of each installment; the monthly minimum is
  balance / 24 rounded UP to the cent. A higher amount clears it sooner.
- The first installment is due one interval after the confirmed first payment.
  A plan that starts on the 31st is due on the last day of shorter months.
- No installment is ever due more than 24 months after the first payment.
- Confirmed payments go to the oldest unpaid amount first.
- Any amount due on or before today and still unpaid restricts portal access.

All money math uses Decimal so cents never drift.
"""
import calendar
import logging
from datetime import date
from decimal import Decimal, ROUND_CEILING, ROUND_DOWN, ROUND_HALF_UP

from django.conf import settings
from django.db import transaction
from django.utils import timezone

logger = logging.getLogger(__name__)

CENT = Decimal("0.01")
ZERO = Decimal("0.00")
FIRST_PAYMENT_RATE = Decimal("0.20")
PLAN_MONTHS = (6, 12, 24)
FREQUENCY_LABELS = {1: "monthly", 3: "quarterly", 6: "6-monthly", 12: "yearly"}  # months between installments
MAX_TERM_MONTHS = 24
PLAN_PAYMENT_CODE = "FEE_PLAN"


class PlanError(ValueError):
    """A plan request that breaks one of the rules; the message is shown to the user."""


# ------------------------------------------------------------------------------
# Pure calculations (no database)
# ------------------------------------------------------------------------------

def to_money(value):
    if value is None or value == "":
        return ZERO
    try:
        return Decimal(str(value).replace(",", "").replace("$", "").strip()).quantize(CENT, rounding=ROUND_HALF_UP)
    except Exception:
        raise PlanError("Please enter a valid amount.")


def ceil_cents(value):
    return Decimal(value).quantize(CENT, rounding=ROUND_CEILING)


def minimum_first_payment(net_amount):
    return ceil_cents(to_money(net_amount) * FIRST_PAYMENT_RATE)


def minimum_monthly_for_24(balance, frequency=1):
    """Smallest installment, paid every `frequency` months, that clears `balance` within 24 months."""
    balance = to_money(balance)
    if balance <= ZERO:
        return ZERO
    return ceil_cents(balance / (MAX_TERM_MONTHS // frequency))


def clean_frequency(value, plan_months):
    """Months between installments, checked against the plan length. Blank means monthly."""
    try:
        frequency = int(value) if value not in (None, "") else 1
    except (TypeError, ValueError):
        frequency = 0
    if frequency not in FREQUENCY_LABELS:
        raise PlanError("Please choose monthly, quarterly, 6-monthly or yearly payments.")
    if frequency > plan_months:
        raise PlanError(f"{FREQUENCY_LABELS[frequency].capitalize()} payments need a longer plan. Please choose 12 or 24 months.")
    return frequency


def add_months(start, months):
    """Same day of the month `months` later; the last day of the month when that day does not exist."""
    month_index = start.month - 1 + months
    year = start.year + month_index // 12
    month = month_index % 12 + 1
    day = min(start.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


def _equal_split(total, count):
    """`count` equal amounts summing exactly to `total`; the last one absorbs rounding."""
    if count <= 0 or total <= ZERO:
        return []
    base = (total / count).quantize(CENT, rounding=ROUND_HALF_UP)
    last = total - base * (count - 1)
    if last <= ZERO:
        base = (total / count).quantize(CENT, rounding=ROUND_DOWN)
        last = total - base * (count - 1)
    return [base] * (count - 1) + [last]


def build_schedule(balance, plan_months, start_date, monthly_amount=None, frequency=1):
    """
    Installments for `balance` after the first payment, one every `frequency` months.
    Returns a list of (sequence, due_date, amount); sequence 1 is due one interval after `start_date`.
    """
    balance = to_money(balance)
    if balance <= ZERO:
        return []
    if plan_months not in PLAN_MONTHS:
        raise PlanError("Please choose a 6, 12 or 24-month plan.")
    frequency = clean_frequency(frequency, plan_months)

    if plan_months in (6, 12):
        amounts = _equal_split(balance, plan_months // frequency)
        # A balance of a few cents can leave zero-value months; skip them.
        schedule = [(i, amt) for i, amt in enumerate(amounts, start=1) if amt > ZERO]
    else:
        minimum = minimum_monthly_for_24(balance, frequency)
        monthly = to_money(monthly_amount) if monthly_amount not in (None, "") else minimum
        if monthly < minimum:
            raise PlanError(f"Each installment must be at least ${minimum:,.2f} to clear the balance within 24 months.")
        monthly = min(monthly, balance)
        months = int((balance / monthly).to_integral_value(rounding=ROUND_CEILING))
        amounts = [monthly] * (months - 1) + [balance - monthly * (months - 1)]
        schedule = list(enumerate(amounts, start=1))

    result = [(seq, add_months(start_date, seq * frequency), amt) for seq, amt in schedule]
    if result and result[-1][1] > add_months(start_date, MAX_TERM_MONTHS):
        raise PlanError("A plan cannot run longer than 24 months.")
    return result


def validate_plan_request(net_amount, first_payment, plan_months, monthly_amount=None, frequency=1):
    """Check a student's choice. Returns (first_payment, plan_months, monthly_amount) normalized."""
    net = to_money(net_amount)
    first = to_money(first_payment)
    if net <= ZERO:
        raise PlanError("There is no balance to pay on this account.")
    minimum = minimum_first_payment(net)
    if first < minimum:
        raise PlanError(f"The first payment must be at least ${minimum:,.2f} (20% of ${net:,.2f}).")
    if first > net:
        raise PlanError(f"The first payment cannot be more than the net fee of ${net:,.2f}.")

    balance = net - first
    if balance == ZERO:
        return first, 6, None  # paid in full upfront; the plan length does not matter

    try:
        plan_months = int(plan_months)
    except (TypeError, ValueError):
        raise PlanError("Please choose a 6, 12 or 24-month plan.")
    if plan_months not in PLAN_MONTHS:
        raise PlanError("Please choose a 6, 12 or 24-month plan.")

    frequency = clean_frequency(frequency, plan_months)
    monthly = None
    if plan_months == 24:
        minimum_monthly = minimum_monthly_for_24(balance, frequency)
        monthly = to_money(monthly_amount) if monthly_amount not in (None, "") else minimum_monthly
        if monthly < minimum_monthly:
            raise PlanError(f"Each {FREQUENCY_LABELS[frequency]} installment must be at least ${minimum_monthly:,.2f} to clear ${balance:,.2f} within 24 months.")
        monthly = min(monthly, balance)
    return first, plan_months, monthly


def preview_plan(net_amount, first_payment, plan_months, monthly_amount=None, start_date=None, frequency=1):
    """Everything the student sees before checkout."""
    first, months, monthly = validate_plan_request(net_amount, first_payment, plan_months, monthly_amount, frequency)
    start = start_date or timezone.localdate()
    balance = to_money(net_amount) - first
    schedule = build_schedule(balance, months, start, monthly, frequency)
    rows = []
    running = balance
    for seq, due, amount in schedule:
        running -= amount
        rows.append({"sequence": seq, "due_date": due, "amount": amount, "balance_after": running})
    return {
        "net_amount": to_money(net_amount),
        "first_payment": first,
        "balance_after_first": balance,
        "plan_months": months,
        "monthly_amount": monthly,
        "minimum_first_payment": minimum_first_payment(net_amount),
        "minimum_monthly_24": minimum_monthly_for_24(balance, clean_frequency(frequency, months)) if balance else ZERO,
        "schedule": rows,
        "final_due_date": rows[-1]["due_date"] if rows else start,
    }


def schedule_rows(plan, today=None):
    """Rows for the schedule table: each installment with its balance after it is paid.

    `balance_after` is the plan balance left once that installment is paid in full.
    Status is one of paid / overdue / partial / next / upcoming; `next` marks the
    first unpaid installment that is not yet due.
    """
    today = today or timezone.localdate()
    installments = list(plan.installments.order_by("due_date", "sequence"))
    running = sum((i.amount_due for i in installments), ZERO)
    rows, next_marked = [], False
    for i in installments:
        running -= i.amount_due
        if i.is_paid:
            status = "paid"
        elif i.due_date <= today:
            status = "overdue"
        elif i.amount_paid > ZERO:
            status = "partial"
        elif not next_marked:
            status = "next"
        else:
            status = "upcoming"
        if status in ("partial", "next"):
            next_marked = True
        rows.append({
            "sequence": i.sequence, "due_date": i.due_date, "amount_due": i.amount_due,
            "amount_paid": i.amount_paid, "remaining": i.remaining, "balance_after": max(running, ZERO),
            "status": status,
        })
    return rows


def projected_rows(plan, net_amount, start_date=None):
    """The schedule a pending plan will get once its first payment is confirmed (dates from today)."""
    try:
        preview = preview_plan(net_amount, plan.first_payment_amount, plan.plan_months, plan.monthly_amount, start_date, plan.payment_frequency)
    except PlanError:
        return []
    start = start_date or timezone.localdate()
    rows = [{
        "sequence": 0, "due_date": start, "amount_due": preview["first_payment"], "amount_paid": ZERO,
        "remaining": preview["first_payment"], "balance_after": preview["balance_after_first"], "status": "projected",
    }]
    for r in preview["schedule"]:
        rows.append({
            "sequence": r["sequence"], "due_date": r["due_date"], "amount_due": r["amount"], "amount_paid": ZERO,
            "remaining": r["amount"], "balance_after": r["balance_after"], "status": "projected",
        })
    return rows


# ------------------------------------------------------------------------------
# Account helpers
# ------------------------------------------------------------------------------

def _models():
    from home import models as m
    return m


def log_event(account, action, details="", actor=None):
    m = _models()
    m.FeeAccountLog.objects.create(account=account, action=action, details=details or "", actor=actor)


def billable_account(student):
    """The finalized / active / completed account a student sees, newest first."""
    m = _models()
    return (
        m.StudentFeeAccount.objects.filter(student=student, status__in=m.StudentFeeAccount.BILLABLE_STATUSES)
        .prefetch_related("adjustments")
        .order_by("-created_at", "-id")
        .first()
    )


def get_plan(account):
    m = _models()
    try:
        return account.plan
    except m.InstallmentPlan.DoesNotExist:
        return None


def plan_paid_total(plan):
    from django.db.models import Sum
    m = _models()
    total = m.PaymentAllocation.objects.filter(installment__plan=plan).aggregate(s=Sum("amount"))["s"]
    return to_money(total or ZERO)


def plan_remaining(plan):
    return max(ZERO, plan.account.net_amount - plan_paid_total(plan))


def amount_due_now(student, today=None):
    """Unpaid money from installments due on or before today, across the student's active plans."""
    m = _models()
    today = today or timezone.localdate()
    total = ZERO
    for inst in m.Installment.objects.filter(
        plan__account__student=student,
        plan__status=m.InstallmentPlan.STATUS_ACTIVE,
        due_date__lte=today,
    ):
        total += inst.remaining
    return total


def is_access_restricted(student, today=None):
    return amount_due_now(student, today) > ZERO


def student_billing_status(student, today=None):
    """Small summary used by the banner, the guard and the Payment Pending page."""
    m = _models()
    today = today or timezone.localdate()
    unpaid = [
        i for i in m.Installment.objects.filter(
            plan__account__student=student, plan__status=m.InstallmentPlan.STATUS_ACTIVE
        ).order_by("due_date", "sequence")
        if not i.is_paid
    ]
    overdue = [i for i in unpaid if i.due_date <= today]
    due_now = sum((i.remaining for i in overdue), ZERO)
    return {
        "restricted": due_now > ZERO,
        "amount_due_now": due_now,
        "overdue_since": overdue[0].due_date if overdue else None,
        "next_installment": next((i for i in unpaid if i.due_date > today), None),
    }


# ------------------------------------------------------------------------------
# Administrator actions
# ------------------------------------------------------------------------------

def add_adjustment(account, kind, amount, reason, actor=None, source_payment=None):
    m = _models()
    amount = to_money(amount)
    if amount <= ZERO:
        raise PlanError("The amount must be greater than zero.")
    reason = (reason or "").strip()
    if not reason:
        raise PlanError("Please enter a reason for this line.")
    if kind not in dict(m.FeeAdjustment.KIND_CHOICES):
        raise PlanError("Unknown line type.")
    if account.status in (m.StudentFeeAccount.STATUS_COMPLETED, m.StudentFeeAccount.STATUS_CANCELLED):
        raise PlanError("This account is closed and cannot be changed.")
    if account.status != m.StudentFeeAccount.STATUS_DRAFT and kind == m.FeeAdjustment.KIND_FEE:
        kind = m.FeeAdjustment.KIND_CHARGE  # after finalizing, extra fees are recorded as charges

    with transaction.atomic():
        adj = m.FeeAdjustment.objects.create(
            account=account, kind=kind, amount=amount, reason=reason[:500],
            created_by=actor, source_payment=source_payment,
        )
        log_event(account, "adjustment_added", f"{adj.get_kind_display()} ${amount:,.2f}: {reason}", actor)
        if account.status != m.StudentFeeAccount.STATUS_DRAFT:
            _after_fee_change(account, actor)
    return adj


def void_adjustment(adjustment, actor=None):
    m = _models()
    account = adjustment.account
    if adjustment.voided_at:
        return adjustment
    if account.status != m.StudentFeeAccount.STATUS_DRAFT:
        raise PlanError("Lines cannot be removed after the fee is finalized. Add a discount, credit or charge instead.")
    with transaction.atomic():
        adjustment.voided_at = timezone.now()
        adjustment.voided_by = actor
        adjustment.save(update_fields=["voided_at", "voided_by"])
        if adjustment.source_payment_id:
            m.Payments.objects.filter(id=adjustment.source_payment_id, fee_account=account).update(fee_account=None)
        log_event(account, "adjustment_removed", f"Removed {adjustment.get_kind_display()} ${adjustment.amount:,.2f}: {adjustment.reason}", actor)
    return adjustment


def include_invoice(account, payment, actor=None):
    """Fold an existing unpaid invoice into a draft account (brings existing balances into the plan)."""
    m = _models()
    if account.status != m.StudentFeeAccount.STATUS_DRAFT:
        raise PlanError("Invoices can only be added while the fee account is a draft.")
    if payment.is_paid or payment.deleted_at or payment.student_id != account.student_id:
        raise PlanError("That invoice is not an unpaid invoice of this student.")
    if payment.code == PLAN_PAYMENT_CODE or payment.fee_account_id:
        raise PlanError("That invoice is already part of a fee account.")
    amount = to_money(payment.amount)
    if amount <= ZERO:
        raise PlanError("That invoice has nothing left to pay.")
    if payment.zelle_screenshot:
        raise PlanError("That invoice has a payment proof awaiting verification. Verify or reject it first.")
    label = payment.message.split(" | ")[0][:200] if payment.message else (payment.code or "Invoice")
    with transaction.atomic():
        payment.fee_account = account
        payment.save(update_fields=["fee_account"])
        return add_adjustment(account, m.FeeAdjustment.KIND_FEE, amount, f"Invoice #{payment.id}: {label}", actor, source_payment=payment)


def finalize_account(account, actor=None):
    m = _models()
    if account.status != m.StudentFeeAccount.STATUS_DRAFT:
        raise PlanError("Only a draft can be finalized.")
    if account.net_amount <= ZERO:
        raise PlanError("The net amount must be greater than zero before finalizing.")
    if m.StudentFeeAccount.objects.filter(
        student=account.student, status__in=(m.StudentFeeAccount.STATUS_FINALIZED, m.StudentFeeAccount.STATUS_ACTIVE)
    ).exclude(id=account.id).exists():
        raise PlanError("This student already has an open fee plan. Close it before finalizing another.")
    account.status = m.StudentFeeAccount.STATUS_FINALIZED
    account.finalized_by = actor
    account.finalized_at = timezone.now()
    account.save(update_fields=["status", "finalized_by", "finalized_at", "updated_at"])
    log_event(
        account, "finalized",
        f"Original ${account.original_fee:,.2f}, discounts ${account.discounts_total:,.2f}, credits ${account.credits_total:,.2f}, "
        f"net ${account.net_amount:,.2f}",
        actor,
    )
    return account


def cancel_account(account, actor=None, reason=""):
    m = _models()
    plan = get_plan(account)
    if plan and m.PaymentAllocation.objects.filter(installment__plan=plan).exists():
        raise PlanError("Payments have already been made on this plan, so it cannot be cancelled. Use a credit to close the balance instead.")
    with transaction.atomic():
        account.status = m.StudentFeeAccount.STATUS_CANCELLED
        account.save(update_fields=["status", "updated_at"])
        if plan:
            plan.status = m.InstallmentPlan.STATUS_CANCELLED
            plan.save(update_fields=["status", "updated_at"])
        m.Payments.objects.filter(fee_account=account, is_paid=False).exclude(code=PLAN_PAYMENT_CODE).update(fee_account=None)
        m.Payments.objects.filter(
            fee_account=account, code=PLAN_PAYMENT_CODE, is_paid=False, zelle_screenshot__in=("", None)
        ).update(deleted_at=timezone.now())
        log_event(account, "cancelled", reason or "", actor)


# ---------------------------------------------------------------------------
# Student self-service: convert unpaid invoices into a plan
# ---------------------------------------------------------------------------
STUDENT_ACCOUNT_TITLE = "Outstanding Balance"


def student_convertible_items(student, summary=None):
    """Unpaid items a student may move into an installment plan themselves.

    Same list the admin ledger offers, minus plan payments and invoices with a
    payment proof still awaiting verification.
    """
    m = _models()
    summary = summary or student.get_financial_summary()
    items = [i for i in summary.get("outstanding_items", []) if i.get("code") != PLAN_PAYMENT_CODE]
    pids = [i["payment_id"] for i in items if i.get("payment_id")]
    proof_pending = set(
        m.Payments.objects.filter(id__in=pids).exclude(zelle_screenshot__in=("", None)).values_list("id", flat=True)
    )
    return [i for i in items if i.get("payment_id") not in proof_pending and to_money(i["amount"]) > ZERO]


def student_open_account(student):
    m = _models()
    return (
        m.StudentFeeAccount.objects.filter(student=student, status__in=m.StudentFeeAccount.OPEN_STATUSES)
        .order_by("-created_at", "-id")
        .first()
    )


def is_student_created(account):
    return bool(account and account.created_by_id and account.created_by_id == account.student.user_id)


def student_create_account(student, item_keys, actor=None, source="My Payments"):
    """Build and finalize a fee account from the items the student picked.

    The plan itself is chosen afterwards on the plan page, under the same rules
    as an admin-built account (20% first payment, 6/12/24 months, 0%).
    """
    m = _models()
    keys = [k for k in dict.fromkeys(str(k).strip() for k in item_keys or []) if k]
    if not keys:
        raise PlanError("Select at least one unpaid item to pay in installments.")
    allowed = {i["key"] for i in student_convertible_items(student)}
    if any(k not in allowed for k in keys):
        raise PlanError("One of the selected items can no longer be added to a plan. Refresh the page and try again.")
    if student_open_account(student):
        raise PlanError("You already have an installment plan open. Finish or change it before starting another.")

    with transaction.atomic():
        account = m.StudentFeeAccount.objects.create(
            student=student, title=STUDENT_ACCOUNT_TITLE, created_by=actor,
            notes=f"Created by the student from {source}.",
        )
        log_event(account, "created", f"Created by the student from {source}.", actor)
        for key in keys:
            payment = student.resolve_or_create_outstanding_payment(key)
            if not payment:
                raise PlanError("One of the selected items could not be found. Refresh the page and try again.")
            include_invoice(account, payment, actor)
        finalize_account(account, actor)
    return account


def is_covered_invoice(payment):
    """True for an invoice folded into a fee account: it is paid through the plan, never on its own."""
    return bool(payment.fee_account_id) and payment.code != PLAN_PAYMENT_CODE


def registration_plan_status(student):
    """
    Status of the open plan that carries this student's registration fee, or None.

    "finalized" = plan being set up (first payment not confirmed), "active" = plan running.
    The sign-in / portal gates use it so a student on a plan is not asked for the full fee again.
    """
    m = _models()
    in_plan = (m.StudentFeeAccount.STATUS_FINALIZED, m.StudentFeeAccount.STATUS_ACTIVE)
    unpaid = (
        m.Payments.objects.filter(student=student, is_paid=False, subjects_id__isnull=True, deleted_at__isnull=True)
        .exclude(code__in=["ADMIN_FEE", "STUDENT_PAY", PLAN_PAYMENT_CODE])
        .exclude(code__startswith="RETEST-")
    )
    statuses = list(unpaid.values_list("fee_account__status", flat=True))
    if not statuses or any(s not in in_plan for s in statuses):
        return None  # nothing in a plan, or a registration invoice still has to be paid directly
    if m.StudentFeeAccount.STATUS_FINALIZED in statuses:
        return m.StudentFeeAccount.STATUS_FINALIZED
    return m.StudentFeeAccount.STATUS_ACTIVE


def registration_paid_q():
    """
    Students filter: the registration fee is settled for admissions purposes, i.e. paid in full,
    or moved into an installment plan whose first payment (at least 20%) is confirmed.
    A plan that is only chosen (first payment not yet confirmed) still counts as unpaid.
    """
    from django.db.models import Q
    m = _models()
    on_plan = (
        m.Payments.objects.filter(
            fee_account__status__in=(m.StudentFeeAccount.STATUS_ACTIVE, m.StudentFeeAccount.STATUS_COMPLETED),
            subjects_id__isnull=True, deleted_at__isnull=True, student__isnull=False,
        )
        .exclude(code__in=["ADMIN_FEE", "STUDENT_PAY", PLAN_PAYMENT_CODE])
        .exclude(code__startswith="RETEST-")
        .values("student_id")
    )
    return Q(is_paid=True) | Q(id__in=on_plan)


def with_registration_paid(queryset):
    """Annotate Students with `registration_settled`: paid in full, or on a plan whose first payment is confirmed."""
    from django.db.models import BooleanField, ExpressionWrapper
    return queryset.annotate(registration_settled=ExpressionWrapper(registration_paid_q(), output_field=BooleanField()))


def registration_on_active_plan(student):
    """True when the registration fee is not paid in full but runs on a plan whose first payment is confirmed."""
    return not student.is_paid and registration_plan_status(student) == _models().StudentFeeAccount.STATUS_ACTIVE


def student_undo_account(account, actor=None):
    """Let a student drop a plan they set up themselves, before any payment is made."""
    m = _models()
    if not is_student_created(account) or account.status != m.StudentFeeAccount.STATUS_FINALIZED:
        raise PlanError("This plan was set up by the seminary office. Contact the office to change it.")
    if m.Payments.objects.filter(fee_account=account, code=PLAN_PAYMENT_CODE, deleted_at__isnull=True).filter(_paid_or_proof_q()).exists():
        raise PlanError("A first payment has already been made or submitted for this plan, so it can't be changed.")
    cancel_account(account, actor, "Cancelled by the student before the first payment.")


def _paid_or_proof_q():
    from django.db.models import Q
    return Q(is_paid=True) | ~Q(zelle_screenshot__in=("", None))


def _after_fee_change(account, actor=None):
    """Re-spread the remaining balance over the unpaid installments; the final deadline never moves later."""
    m = _models()
    plan = get_plan(account)
    if not plan or plan.status != m.InstallmentPlan.STATUS_ACTIVE:
        return
    plan = m.InstallmentPlan.objects.select_for_update().get(id=plan.id)
    today = timezone.localdate()
    remaining = plan_remaining(plan)
    unpaid = [i for i in plan.installments.select_for_update().order_by("due_date", "sequence") if not i.is_paid]

    if remaining <= ZERO:
        for inst in unpaid:
            inst.amount_due = inst.amount_paid
            inst.save(update_fields=["amount_due", "updated_at"])
        _complete_plan(plan, actor, "Balance cleared by a fee adjustment.")
        return

    if not unpaid:
        due = add_months(today, plan.payment_frequency)
        if plan.final_due_date and due > plan.final_due_date:
            due = max(today, plan.final_due_date)
        next_seq = (plan.installments.order_by("-sequence").values_list("sequence", flat=True).first() or 0) + 1
        m.Installment.objects.create(plan=plan, sequence=next_seq, due_date=due, amount_due=remaining)
    else:
        outstanding_on_unpaid = sum((i.remaining for i in unpaid), ZERO)
        if outstanding_on_unpaid != remaining:
            # Partially paid installments keep what was paid; the new balance is shared equally.
            shares = _equal_split(remaining, len(unpaid))
            if len(shares) < len(unpaid):  # remaining is tiny
                shares = shares + [ZERO] * (len(unpaid) - len(shares))
            for inst, share in zip(unpaid, shares):
                inst.amount_due = inst.amount_paid + share
                inst.save(update_fields=["amount_due", "updated_at"])

    last_due = plan.installments.order_by("-due_date").values_list("due_date", flat=True).first()
    if last_due and (plan.final_due_date is None or last_due < plan.final_due_date):
        plan.final_due_date = last_due
        plan.save(update_fields=["final_due_date", "updated_at"])
    log_event(account, "schedule_revised", f"Remaining balance ${remaining:,.2f} re-spread over {max(1, len(unpaid))} installment(s).", actor)


# ------------------------------------------------------------------------------
# Student actions
# ------------------------------------------------------------------------------

def _payer_fields(student):
    return {
        "name": student.get_full_name()[:250],
        "email": (student.email or (student.user.email if student.user else "") or "")[:250],
        "phone": (student.phone_number or "")[:15],
        "person_group": "student",
        "student": student,
    }


def start_plan(account, first_payment, plan_months, monthly_amount=None, frequency=1):
    """Save the student's choice and create the first-payment invoice. The schedule starts only once it is confirmed."""
    m = _models()
    if account.status != m.StudentFeeAccount.STATUS_FINALIZED:
        raise PlanError("This fee is not open for a new plan.")
    first, months, monthly = validate_plan_request(account.net_amount, first_payment, plan_months, monthly_amount, frequency)
    # Paid in full upfront: there is nothing to schedule, so the frequency does not matter
    frequency = clean_frequency(frequency, months) if first < account.net_amount else 1

    with transaction.atomic():
        stale = m.Payments.objects.select_for_update().filter(
            fee_account=account, code=PLAN_PAYMENT_CODE, is_paid=False, deleted_at__isnull=True
        )
        if any(p.zelle_screenshot for p in stale):
            raise PlanError("Your first payment is already awaiting verification by the seminary. Please wait for it to be confirmed.")
        stale.update(deleted_at=timezone.now())

        plan = get_plan(account)
        if plan is None:
            plan = m.InstallmentPlan(account=account)
        plan.plan_months = months
        plan.payment_frequency = frequency
        plan.first_payment_amount = first
        plan.monthly_amount = monthly
        plan.status = m.InstallmentPlan.STATUS_PENDING
        plan.save()

        payment = m.Payments.objects.create(
            code=PLAN_PAYMENT_CODE,
            amount=first,
            message=f"Installment plan first payment ({months}-month plan) - {account.title}",
            is_paid=False,
            fee_account=account,
            **_payer_fields(account.student),
        )
        plan.first_payment = payment
        plan.save(update_fields=["first_payment", "updated_at"])
        log_event(account, "plan_selected", f"{months}-month plan, {FREQUENCY_LABELS[frequency]} payments, first payment ${first:,.2f}" + (f", installments of ${monthly:,.2f}" if monthly else ""))
    return plan, payment


def create_plan_payment(account, amount):
    """An installment, extra or payoff payment on an active plan."""
    m = _models()
    plan = get_plan(account)
    if not plan or plan.status != m.InstallmentPlan.STATUS_ACTIVE:
        raise PlanError("There is no active plan to pay.")
    amount = to_money(amount)
    remaining = plan_remaining(plan)
    if amount <= ZERO:
        raise PlanError("Please enter an amount greater than zero.")
    if amount > remaining:
        raise PlanError(f"The amount cannot be more than your remaining balance of ${remaining:,.2f}.")
    with transaction.atomic():
        m.Payments.objects.filter(
            fee_account=account, code=PLAN_PAYMENT_CODE, is_paid=False,
            deleted_at__isnull=True, zelle_screenshot__in=("", None),
        ).update(deleted_at=timezone.now())
        label = "Full payoff" if amount == remaining else "Installment payment"
        payment = m.Payments.objects.create(
            code=PLAN_PAYMENT_CODE,
            amount=amount,
            message=f"{label} - {account.title}",
            is_paid=False,
            fee_account=account,
            **_payer_fields(account.student),
        )
    return payment


# ------------------------------------------------------------------------------
# Confirmed payments
# ------------------------------------------------------------------------------

def apply_confirmed_payment(payment):
    """
    Called whenever a FEE_PLAN payment is marked paid (PayPal capture, webhook, or admin verification).
    Safe to call more than once for the same payment.
    """
    m = _models()
    if not payment.is_paid or payment.code != PLAN_PAYMENT_CODE or not payment.fee_account_id:
        return
    with transaction.atomic():
        account = m.StudentFeeAccount.objects.select_for_update().get(id=payment.fee_account_id)
        if m.PaymentAllocation.objects.filter(payment=payment).exists():
            return
        plan = get_plan(account)
        if plan is None:
            log_event(account, "payment_unmatched", f"Payment #{payment.id} ${payment.amount} received with no plan.")
            return
        plan = m.InstallmentPlan.objects.select_for_update().get(id=plan.id)
        student = account.student
        was_restricted = is_access_restricted(student)

        if plan.status == m.InstallmentPlan.STATUS_PENDING:
            _activate_plan(account, plan, payment)
        elif plan.status == m.InstallmentPlan.STATUS_ACTIVE:
            _allocate(plan, payment)
        else:
            log_event(account, "payment_unmatched", f"Payment #{payment.id} ${payment.amount} received on a {plan.status} plan; review for refund.")
            return

        plan.refresh_from_db()
        if plan.status == m.InstallmentPlan.STATUS_ACTIVE and plan_remaining(plan) <= ZERO:
            _complete_plan(plan, None, "Paid in full.")

        restored = was_restricted and not is_access_restricted(student)

    if restored:
        log_event(account, "access_restored", f"All amounts due are paid (payment #{payment.id}).")
        try:
            from home.emails import send_access_restored_email
            send_access_restored_email(student)
        except Exception as exc:
            logger.error("Access restored email failed for student %s: %s", student.id, exc)


def _activate_plan(account, plan, payment):
    m = _models()
    first = to_money(payment.amount)
    net = account.net_amount
    start = timezone.localdate()
    balance = max(ZERO, net - first)

    monthly = plan.monthly_amount
    if plan.plan_months == 24 and balance > ZERO:
        minimum = minimum_monthly_for_24(balance, plan.payment_frequency)
        if monthly is None or monthly < minimum:
            monthly = minimum  # the fee changed between choosing and paying

    first_inst = m.Installment.objects.create(plan=plan, sequence=0, due_date=start, amount_due=first)
    schedule = build_schedule(balance, plan.plan_months, start, monthly, plan.payment_frequency) if balance > ZERO else []
    for seq, due, amount in schedule:
        m.Installment.objects.create(plan=plan, sequence=seq, due_date=due, amount_due=amount)

    plan.status = m.InstallmentPlan.STATUS_ACTIVE
    plan.first_payment = payment
    plan.first_payment_amount = first
    plan.monthly_amount = monthly
    plan.start_date = start
    plan.final_due_date = schedule[-1][1] if schedule else start
    plan.activated_at = timezone.now()
    plan.save()

    account.status = m.StudentFeeAccount.STATUS_ACTIVE
    account.save(update_fields=["status", "updated_at"])

    _record_allocation(payment, first_inst, first)
    log_event(
        account, "plan_activated",
        f"First payment ${first:,.2f} confirmed (payment #{payment.id}). {len(schedule)} {FREQUENCY_LABELS[plan.payment_frequency]} installment(s), final due date {plan.final_due_date:%b %d, %Y}.",
    )
    try:
        from home.emails import send_plan_activated_email
        send_plan_activated_email(plan)
    except Exception as exc:
        logger.error("Plan activated email failed for plan %s: %s", plan.id, exc)


def _record_allocation(payment, inst, amount):
    m = _models()
    m.PaymentAllocation.objects.create(payment=payment, installment=inst, amount=amount)
    inst.amount_paid = to_money(inst.amount_paid) + amount
    if inst.is_paid and not inst.paid_at:
        inst.paid_at = timezone.now()
    inst.save(update_fields=["amount_paid", "paid_at", "updated_at"])


def _allocate(plan, payment):
    """Oldest unpaid amount first; anything beyond the plan total is logged for refund."""
    left = to_money(payment.amount)
    for inst in plan.installments.select_for_update().order_by("due_date", "sequence"):
        if left <= ZERO:
            break
        take = min(inst.remaining, left)
        if take > ZERO:
            _record_allocation(payment, inst, take)
            left -= take
    log_event(plan.account, "payment_applied", f"Payment #{payment.id} ${to_money(payment.amount):,.2f} applied to installments.")
    if left > ZERO:
        log_event(plan.account, "overpayment", f"Payment #{payment.id} exceeded the balance by ${left:,.2f}; review for refund.")


def _complete_plan(plan, actor, note):
    m = _models()
    account = plan.account
    now = timezone.now()
    plan.status = m.InstallmentPlan.STATUS_COMPLETED
    plan.completed_at = now
    plan.save(update_fields=["status", "completed_at", "updated_at"])
    account.status = m.StudentFeeAccount.STATUS_COMPLETED
    account.completed_at = now
    account.save(update_fields=["status", "completed_at", "updated_at"])

    # Older invoices folded into the plan are now settled.
    covered = m.Payments.objects.filter(fee_account=account, is_paid=False, deleted_at__isnull=True).exclude(code=PLAN_PAYMENT_CODE)
    covered_reg = covered.filter(subjects_id__isnull=True).exclude(code__in=("ADMIN_FEE", "STUDENT_PAY")).exclude(code__startswith="RETEST-").exists()
    for p in covered:
        p.message = f"{p.message or ''} | Settled through installment plan #{plan.id}".strip(" |")
        p.is_paid = True
        p.save(update_fields=["is_paid", "message", "updated_at"])
        if p.code and p.code.startswith("RETEST-") and p.code.split("-", 1)[1].isdigit():
            m.StudentsExams.objects.filter(id=int(p.code.split("-", 1)[1])).update(retest_paid=True)
    if covered_reg and not account.student.is_paid:
        account.student.is_paid = True
        account.student.save(update_fields=["is_paid", "updated_at"])
    log_event(account, "completed", note, actor)


# ------------------------------------------------------------------------------
# Daily job
# ------------------------------------------------------------------------------

def reminder_lead_days():
    return int(getattr(settings, "INSTALLMENT_REMINDER_DAYS", 5))


def run_daily(today=None, dry_run=False, stdout=None):
    """Send upcoming reminders and due-date notices. Repeat runs never send the same email twice."""
    from datetime import timedelta
    m = _models()
    from home.emails import send_installment_reminder_email

    today = today or timezone.localdate()
    lead = reminder_lead_days()
    sent = {"upcoming": 0, "due": 0, "failed": 0}

    candidates = (
        m.Installment.objects.filter(
            plan__status=m.InstallmentPlan.STATUS_ACTIVE,
            sequence__gt=0,
            due_date__lte=today + timedelta(days=lead),
        )
        .select_related("plan__account__student")
        .order_by("due_date", "sequence")
    )
    for inst in candidates:
        if inst.is_paid:
            continue
        kind = m.InstallmentReminder.KIND_DUE if inst.due_date <= today else m.InstallmentReminder.KIND_UPCOMING
        if inst.reminders.filter(kind=kind).exists():
            continue
        if kind == m.InstallmentReminder.KIND_UPCOMING and inst.due_date > today + timedelta(days=lead):
            continue
        student = inst.plan.account.student
        if stdout:
            stdout.write(f"{'[dry run] ' if dry_run else ''}{kind} reminder: {student} installment #{inst.sequence} due {inst.due_date} ${inst.remaining}")
        if dry_run:
            sent[kind] += 1
            continue
        ok = False
        try:
            ok = send_installment_reminder_email(inst, kind, today=today)
        except Exception as exc:
            logger.error("Installment reminder failed for installment %s: %s", inst.id, exc)
        if ok:
            m.InstallmentReminder.objects.get_or_create(installment=inst, kind=kind)
            sent[kind] += 1
        else:
            sent["failed"] += 1
    return sent


def reconcile_unapplied_payments():
    """Safety net: apply confirmed plan payments that were not applied (e.g. an error during confirmation)."""
    m = _models()
    count = 0
    pending = m.Payments.objects.filter(
        code=PLAN_PAYMENT_CODE, is_paid=True, fee_account__isnull=False, deleted_at__isnull=True,
        installment_allocations__isnull=True,
        fee_account__plan__status__in=(m.InstallmentPlan.STATUS_PENDING, m.InstallmentPlan.STATUS_ACTIVE),
    )
    for payment in pending:
        try:
            apply_confirmed_payment(payment)
            count += 1
        except Exception as exc:
            logger.error("Reconcile failed for payment %s: %s", payment.id, exc)
    return count
