"""Admin: set, finalize and adjust student fees for 0% installment plans."""
from functools import wraps

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from home import installments as inst
from home.models import (
    FeeAdjustment,
    Installment,
    InstallmentPlan,
    Payments,
    StudentFeeAccount,
    Students,
)


def fee_admin_required(view_func):
    """Only Super Admins (role 'Admin') may set or change fees."""
    @wraps(view_func)
    @login_required(login_url="signin")
    def wrapper(request, *args, **kwargs):
        user = request.user
        role_user = user.user_roles.select_related("role").first() if hasattr(user, "user_roles") else None
        role_name = role_user.role.name if role_user and role_user.role else None
        if not (user.is_superuser or role_name == "Admin"):
            messages.error(request, "Only Super Admins can manage student fee plans.")
            return redirect("admin_index")
        return view_func(request, *args, **kwargs)
    return wrapper


def _account_summary(account, today):
    plan = inst.get_plan(account)
    row = {"account": account, "plan": plan, "paid": inst.ZERO, "remaining": account.net_amount,
           "due_now": inst.ZERO, "next_due": None, "restricted": False}
    if plan and plan.status in (InstallmentPlan.STATUS_ACTIVE, InstallmentPlan.STATUS_COMPLETED):
        installments = list(plan.installments.all())
        row["paid"] = sum((i.amount_paid for i in installments), inst.ZERO)
        row["remaining"] = max(inst.ZERO, account.net_amount - row["paid"])
        if plan.status == InstallmentPlan.STATUS_ACTIVE:
            row["due_now"] = sum((i.remaining for i in installments if i.due_date <= today), inst.ZERO)
            row["restricted"] = row["due_now"] > 0
            row["next_due"] = next((i for i in sorted(installments, key=lambda i: (i.due_date, i.sequence))
                                    if not i.is_paid and i.due_date > today), None)
    return row


@fee_admin_required
def admin_fee_plan_list(request):
    today = timezone.localdate()
    status = request.GET.get("status", "")
    accounts = StudentFeeAccount.objects.select_related("student").prefetch_related("adjustments", "plan__installments")
    if status in dict(StudentFeeAccount.STATUS_CHOICES):
        accounts = accounts.filter(status=status)
    rows = [_account_summary(a, today) for a in accounts[:500]]
    if request.GET.get("overdue") == "1":
        rows = [r for r in rows if r["restricted"]]
    pending_proofs = (
        Payments.objects.filter(code=inst.PLAN_PAYMENT_CODE, is_paid=False, deleted_at__isnull=True)
        .exclude(zelle_screenshot__in=("", None))
        .select_related("student")
        .order_by("-zelle_submitted_at")
    )
    return render(request, "admin/fee_plans/list.html", {
        "rows": rows,
        "status": status,
        "overdue_only": request.GET.get("overdue") == "1",
        "status_choices": StudentFeeAccount.STATUS_CHOICES,
        "pending_proofs": pending_proofs,
        "overdue_count": sum(1 for r in rows if r["restricted"]),
    })


@fee_admin_required
def admin_student_fee_plan(request, student_id):
    student = get_object_or_404(Students, id=student_id)
    accounts = list(student.fee_accounts.prefetch_related("adjustments", "logs__actor").order_by("-created_at", "-id"))
    account_id = request.GET.get("account") or request.POST.get("account_id")
    account = None
    if account_id and str(account_id).isdigit():
        account = next((a for a in accounts if a.id == int(account_id)), None)
    if account is None:
        account = next((a for a in accounts if a.status in StudentFeeAccount.OPEN_STATUSES), None) or (accounts[0] if accounts else None)

    if request.method == "POST":
        action = request.POST.get("action")
        actor = request.user
        try:
            if action == "create":
                if any(a.status in StudentFeeAccount.OPEN_STATUSES for a in accounts):
                    raise inst.PlanError("This student already has an open fee account.")
                account = StudentFeeAccount.objects.create(
                    student=student, title=(request.POST.get("title") or "Program Fees").strip()[:250], created_by=actor,
                )
                inst.log_event(account, "created", f"Draft fee account '{account.title}' created.", actor)
                messages.success(request, "Draft fee account created. Add fees and discounts, then finalize.")
            elif account is None:
                raise inst.PlanError("Create a fee account first.")
            elif action == "include_invoices":
                ids = [int(i) for i in request.POST.getlist("payment_ids") if i.isdigit()]
                items = request.POST.getlist("outstanding_keys")
                count = 0
                for key in items:
                    p = student.resolve_or_create_outstanding_payment(key)
                    if p and p.id not in ids:
                        ids.append(p.id)
                for p in Payments.objects.filter(id__in=ids, student=student):
                    inst.include_invoice(account, p, actor)
                    count += 1
                messages.success(request, f"Added {count} invoice(s) to the fee account.")
            elif action == "add_line":
                inst.add_adjustment(account, request.POST.get("kind"), request.POST.get("amount"), request.POST.get("reason"), actor)
                messages.success(request, "Line added." + (" The student's schedule has been revised." if account.status == StudentFeeAccount.STATUS_ACTIVE else ""))
            elif action == "void_line":
                adj = get_object_or_404(FeeAdjustment, id=request.POST.get("adjustment_id"), account=account)
                inst.void_adjustment(adj, actor)
                messages.success(request, "Line removed.")
            elif action == "finalize":
                inst.finalize_account(account, actor)
                messages.success(request, f"Fee finalized at ${account.net_amount:,.2f}. The student can now choose a plan.")
            elif action == "cancel":
                inst.cancel_account(account, actor, request.POST.get("reason", ""))
                messages.success(request, "Fee account cancelled.")
            elif action == "rename":
                if account.status != StudentFeeAccount.STATUS_DRAFT:
                    raise inst.PlanError("The title can only be changed on a draft.")
                account.title = (request.POST.get("title") or account.title).strip()[:250]
                account.save(update_fields=["title", "updated_at"])
            else:
                raise inst.PlanError("Unknown action.")
        except inst.PlanError as exc:
            messages.error(request, str(exc))
        target = redirect("admin_student_fee_plan", student_id=student.id)
        if account:
            target["Location"] += f"?account={account.id}"
        return target

    today = timezone.localdate()
    context = {"student": student, "accounts": accounts, "account": account, "today": today,
               "kind_choices": FeeAdjustment.KIND_CHOICES}
    if account:
        plan = inst.get_plan(account)
        adjustments = list(account.adjustments.select_related("created_by", "voided_by", "source_payment"))
        summary = student.get_financial_summary()
        covered = summary["covered_payment_ids"]
        context.update({
            "plan": plan,
            "adjustments": adjustments,
            "row": _account_summary(account, today),
            "installments": list(plan.installments.order_by("due_date", "sequence")) if plan else [],
            "schedule": _admin_schedule(plan, account),
            "schedule_projected": bool(plan and plan.status == InstallmentPlan.STATUS_PENDING),
            "plan_payments": Payments.objects.filter(fee_account=account, code=inst.PLAN_PAYMENT_CODE, deleted_at__isnull=True).order_by("-id"),
            "outstanding_items": [
                it for it in summary["outstanding_items"]
                if it["code"] != inst.PLAN_PAYMENT_CODE and it.get("payment_id") not in covered
            ],
            "logs": account.logs.select_related("actor")[:100],
            "min_first": inst.minimum_first_payment(account.net_amount) if account.net_amount > 0 else None,
        })
    return render(request, "admin/fee_plans/student.html", context)


def _admin_schedule(plan, account):
    if not plan or plan.status == InstallmentPlan.STATUS_CANCELLED:
        return []
    if plan.status == InstallmentPlan.STATUS_PENDING:
        return inst.projected_rows(plan, account.net_amount)
    return inst.schedule_rows(plan)
