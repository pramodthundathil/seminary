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


# KPI filters on the plans list: key -> (label, queryset filter)
PLAN_FILTERS = (
    ("all", "All plans"),
    ("active", "Active"),
    ("overdue", "Overdue"),
    ("finalized", "Awaiting payment"),
    ("completed", "Paid in full"),
    ("draft", "Draft"),
    ("cancelled", "Cancelled"),
)


def _overdue_q(today):
    """Active accounts with an installment due on or before today that is not fully paid."""
    from django.db.models import Exists, F, OuterRef, Q
    late = Installment.objects.filter(plan__account=OuterRef("pk"), due_date__lte=today, amount_paid__lt=F("amount_due"))
    return Q(status=StudentFeeAccount.STATUS_ACTIVE) & Q(Exists(late))


def _filtered_accounts(key, today):
    qs = StudentFeeAccount.objects.all()
    if key == "overdue":
        return qs.filter(_overdue_q(today))
    if key in dict(StudentFeeAccount.STATUS_CHOICES):
        return qs.filter(status=key)
    return qs


@fee_admin_required
def admin_fee_plan_list(request):
    from django.db.models import Count
    today = timezone.localdate()
    by_status = dict(StudentFeeAccount.objects.values_list("status").annotate(n=Count("id")))
    counts = {k: by_status.get(k, 0) for k, _ in PLAN_FILTERS}
    counts["all"] = sum(by_status.values())
    counts["overdue"] = StudentFeeAccount.objects.filter(_overdue_q(today)).count()
    # Old links used ?status=... / ?overdue=1
    current = "overdue" if request.GET.get("overdue") == "1" else (request.GET.get("filter") or request.GET.get("status") or "all")
    if current not in counts:
        current = "all"
    pending_proofs = (
        Payments.objects.filter(code=inst.PLAN_PAYMENT_CODE, is_paid=False, deleted_at__isnull=True)
        .exclude(zelle_screenshot__in=("", None))
        .select_related("student")
        .order_by("-zelle_submitted_at")
    )
    return render(request, "admin/fee_plans/list.html", {
        "kpis": [{"key": k, "label": label, "count": counts[k]} for k, label in PLAN_FILTERS],
        "current_filter": current,
        "pending_proofs": pending_proofs,
    })


def _money(value):
    return f"${value:,.2f}"


def _datatable_row(r):
    """One table row as escaped HTML cells, in column order."""
    from django.urls import reverse
    from django.utils.html import format_html
    account, plan, student = r["account"], r["plan"], r["account"].student
    plan_cell = "—"
    if plan:
        plan_cell = format_html("{} mo, {}", plan.plan_months, plan.get_payment_frequency_display().lower())
        if plan.final_due_date:
            plan_cell = format_html('{}<div class="small text-muted">ends {}</div>', plan_cell, plan.final_due_date.strftime("%b %d, %Y"))
    next_cell = "—"
    if r["next_due"]:
        next_cell = format_html('{}<div class="small text-muted">{}</div>', r["next_due"].due_date.strftime("%b %d, %Y"), _money(r["next_due"].remaining))
    url = reverse("admin_student_fee_plan", args=[student.id]) + f"?account={account.id}"
    return {
        "DT_RowClass": "fpl-restricted" if r["restricted"] else "",
        "student": format_html('<a href="{}" class="fw-semibold text-decoration-none">{}</a><div class="small text-muted">{}</div>',
                               url, student.get_full_name(), student.student_id or ""),
        "title": format_html("{}", account.title),
        "status": format_html('<span class="badge-s s-{}">{}</span>', account.status, account.get_status_display()),
        "plan": plan_cell,
        "net": _money(account.net_amount),
        "paid": _money(r["paid"]),
        "remaining": _money(r["remaining"]),
        "due_now": format_html('<span class="{}">{}</span>', "text-danger fw-bold" if r["restricted"] else "", _money(r["due_now"])),
        "next_due": next_cell,
        "action": format_html('<a href="{}" class="btn-action btn-view" title="View plan" aria-label="View plan for {}"><i class="fas fa-eye"></i></a>', url, student.get_full_name()),
    }


@fee_admin_required
def admin_fee_plan_datatable(request):
    """Server-side data for the plans table (DataTables protocol): one page of rows at a time."""
    from django.db.models import Q
    from django.http import JsonResponse

    def num(name, default, low, high):
        try:
            return min(max(int(request.GET.get(name, default)), low), high)
        except (TypeError, ValueError):
            return default

    today = timezone.localdate()
    draw, start, length = num("draw", 1, 0, 10**9), num("start", 0, 0, 10**9), num("length", 25, 1, 100)
    key = request.GET.get("filter", "all")
    qs = _filtered_accounts(key, today)
    total = qs.count()

    search = (request.GET.get("search[value]") or "").strip()
    if search:
        for word in search.split()[:5]:
            qs = qs.filter(
                Q(student__first_name__icontains=word) | Q(student__last_name__icontains=word)
                | Q(student__student_id__icontains=word) | Q(student__email__icontains=word)
                | Q(title__icontains=word)
            )
    filtered = qs.count()

    # Sortable columns (index -> field); amounts are computed per row and are not sortable.
    order_fields = {0: ("student__first_name", "student__last_name"), 1: ("title",), 2: ("status",),
                    3: ("plan__final_due_date",)}
    col = num("order[0][column]", -1, -1, 50)
    desc = request.GET.get("order[0][dir]") == "desc"
    if col in order_fields:
        qs = qs.order_by(*[("-" if desc else "") + f for f in order_fields[col]], "-id")
    else:
        qs = qs.order_by("-created_at", "-id")

    page = qs.select_related("student", "plan").prefetch_related("adjustments", "plan__installments")[start:start + length]
    data = [_datatable_row(_account_summary(account, today)) for account in page]
    return JsonResponse({"draw": draw, "recordsTotal": total, "recordsFiltered": filtered, "data": data})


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
