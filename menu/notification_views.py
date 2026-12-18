"""Admin notifications page, read/unread actions, and dashboard quick-access redirects."""
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from home import admin_notifications as notif
from home.decorators import role_redirection


def _back(request, fallback="admin_notifications"):
    nxt = request.POST.get("next") or request.GET.get("next")
    if nxt and url_has_allowed_host_and_scheme(nxt, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
        return redirect(nxt)
    return redirect(fallback)


@login_required
@role_redirection
def notifications_page(request):
    show = request.GET.get("show", "all")
    kind = request.GET.get("type", "")
    items = notif.build_feed(request.user, kinds=[kind] if kind in notif.KINDS else None)
    unread = notif.mark_unread(request.user, items)
    if show == "unread":
        items = [i for i in items if i["unread"]]
    page = Paginator(items, 20).get_page(request.GET.get("page"))
    all_kinds = notif.build_feed(request.user)  # for the type filter counts
    notif.mark_unread(request.user, all_kinds)
    type_counts = {}
    for i in all_kinds:
        c = type_counts.setdefault(i["kind"], {"total": 0, "unread": 0})
        c["total"] += 1
        c["unread"] += i["unread"]
    return render(request, "admin/notifications/list.html", {
        "page": page,
        "show": show,
        "kind": kind if kind in notif.KINDS else "",
        "unread_count": unread,
        "types": [{"key": k, "label": v[0], **type_counts[k]} for k, v in notif.KINDS.items() if k in type_counts],
        "window_days": notif.WINDOW_DAYS,
    })


@login_required
@role_redirection
def notification_open(request, key):
    """Mark one notification read and go to what it is about."""
    item = next((i for i in notif.build_feed(request.user) if i["key"] == key), None)
    notif.set_read(request.user, [key])
    return redirect(item["url"]) if item else redirect("admin_notifications")


@login_required
@role_redirection
@require_POST
def notification_mark(request):
    """Mark one notification read or unread (the read/unread toggle)."""
    notif.set_read(request.user, [request.POST.get("key", "")], read=request.POST.get("read", "1") == "1")
    return _back(request)


@login_required
@role_redirection
@require_POST
def notifications_mark_all(request):
    notif.set_read(request.user, [i["key"] for i in notif.build_feed(request.user)])
    return _back(request)


@login_required
@role_redirection
def quick_access(request, section):
    """Dashboard quick-access button: remember the visit (resets its "new" count), then open the section."""
    entry = notif.SECTIONS.get(section)
    if not entry or not notif.can_open_section(request.user, section):
        messages.error(request, "You don't have access to that section.")
        return redirect("admin_index")
    notif.mark_section_seen(request.user, section)
    return redirect(reverse(entry[2]))
