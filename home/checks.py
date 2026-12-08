from django.conf import settings
from django.core.checks import Tags, Warning, register


@register(Tags.security, deploy=True)
def paypal_production_check(app_configs, **kwargs):
    """`manage.py check --deploy`: catch PayPal settings that are wrong for production."""
    issues = []
    mode = (getattr(settings, "PAYPAL_MODE", "") or "").strip().lower()
    api_base = (
        getattr(settings, "PAYPAL_API_BASE", "")
        or getattr(settings, "PAYPAL_BASE_URL", "")
        or ""
    ).strip()

    if mode != "live":
        issues.append(Warning(
            f"PAYPAL_MODE is '{mode or 'unset'}'; real payments require PAYPAL_MODE=live.",
            hint="Set PAYPAL_MODE=live with LIVE client id/secret from developer.paypal.com (Live tab).",
            id="home.W101",
        ))
    if api_base and "sandbox" in api_base.lower() and mode == "live":
        issues.append(Warning(
            "PAYPAL_API_BASE points at the sandbox while PAYPAL_MODE=live.",
            hint="Unset PAYPAL_API_BASE (it is derived from PAYPAL_MODE) or set https://api-m.paypal.com.",
            id="home.W102",
        ))
    for name in ("PAYPAL_CLIENT_ID", "PAYPAL_CLIENT_SECRET", "PAYPAL_WEBHOOK_ID"):
        if not (getattr(settings, name, "") or "").strip():
            issues.append(Warning(f"{name} is not set.", id="home.W103"))
    return issues
