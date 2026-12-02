from decimal import Decimal, InvalidOperation
import logging
import requests
from django.conf import settings
from home.logging_utils import log_payment_event

logger = logging.getLogger("payment")


def get_paypal_api_config():
    """Return (api_base, client_id, client_secret) for sandbox or live PayPal."""
    client_id = getattr(settings, "PAYPAL_CLIENT_ID", "") or ""
    client_secret = getattr(settings, "PAYPAL_CLIENT_SECRET", "") or ""
    api_base = (getattr(settings, "PAYPAL_API_BASE", "") or "").strip().rstrip("/")
    if not api_base:
        mode = (getattr(settings, "PAYPAL_MODE", "sandbox") or "sandbox").strip().lower()
        api_base = "https://api-m.paypal.com" if mode == "live" else "https://api-m.sandbox.paypal.com"
    return api_base, client_id, client_secret


def get_paypal_access_token(api_base, client_id, client_secret):
    """Fetch an OAuth2 bearer token from PayPal REST API."""
    token_response = requests.post(
        f"{api_base}/v1/oauth2/token",
        headers={"Accept": "application/json", "Accept-Language": "en_US"},
        data={"grant_type": "client_credentials"},
        auth=(client_id, client_secret),
        timeout=15,
    )
    token_json = token_response.json()
    return token_json.get("access_token"), token_json


def create_paypal_order_api(amount_decimal, reference_id, custom_id, description):
    """Create a PayPal v2 order for exact USD amount_decimal. Returns (ok, order_id, raw_or_err)."""
    api_base, client_id, client_secret = get_paypal_api_config()
    if not client_id or not client_secret:
        log_payment_event("PAYPAL_ORDER_CONFIG_MISSING", level="ERROR", reference_id=reference_id, custom_id=custom_id)
        return False, None, "PayPal credentials are not configured on the server."

    access_token, token_json = get_paypal_access_token(api_base, client_id, client_secret)
    if not access_token:
        log_payment_event("PAYPAL_AUTH_FAILED", level="ERROR", context="create_order", api_base=api_base, details=str(token_json))
        return False, None, "PayPal API authentication failed."

    body = {
        "intent": "CAPTURE",
        "purchase_units": [
            {
                "reference_id": str(reference_id)[:256],
                "custom_id": str(custom_id)[:127],
                "description": str(description)[:127],
                "amount": {
                    "currency_code": "USD",
                    "value": f"{amount_decimal:.2f}",
                },
            }
        ],
    }

    order_response = requests.post(
        f"{api_base}/v2/checkout/orders",
        json=body,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {access_token}",
        },
        timeout=15,
    )
    order_json = order_response.json()
    order_id = order_json.get("id")
    if not order_id:
        log_payment_event("PAYPAL_ORDER_CREATE_FAILED", level="ERROR", reference_id=reference_id, custom_id=custom_id, amount=f"{amount_decimal:.2f}", response=str(order_json))
        return False, None, order_json
    log_payment_event("PAYPAL_ORDER_CREATED", order_id=order_id, amount=f"{amount_decimal:.2f}", reference_id=reference_id, custom_id=custom_id)
    return True, order_id, order_json


def capture_and_verify_paypal_order(order_id, expected_amount_decimal=None, expected_currency="USD", idempotency_key=None):
    """
    Capture a PayPal v2 order and strictly verify completion, currency, and captured amount.
    Returns (ok, capture_id, capture_json, error_message).
    """
    api_base, client_id, client_secret = get_paypal_api_config()
    if not client_id or not client_secret:
        log_payment_event("PAYPAL_CAPTURE_CONFIG_MISSING", level="ERROR", order_id=order_id)
        return False, None, {}, "PayPal credentials are not configured on the server."

    access_token, token_json = get_paypal_access_token(api_base, client_id, client_secret)
    if not access_token:
        log_payment_event("PAYPAL_AUTH_FAILED", level="ERROR", context="capture_order", order_id=order_id, details=str(token_json))
        return False, None, token_json, "PayPal authentication failed."

    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {access_token}",
    }
    if idempotency_key:
        headers["PayPal-Request-Id"] = str(idempotency_key)[:108]

    capture_response = requests.post(
        f"{api_base}/v2/checkout/orders/{order_id}/capture",
        headers=headers,
        timeout=15,
    )
    capture_json = capture_response.json()

    if capture_json.get("status") != "COMPLETED":
        log_payment_event("PAYPAL_CAPTURE_NOT_COMPLETED", level="ERROR", order_id=order_id, status=capture_json.get("status"), response=str(capture_json))
        return False, None, capture_json, "PayPal payment was not completed."

    if capture_json.get("id") and capture_json.get("id") != order_id:
        log_payment_event("PAYPAL_ORDER_ID_MISMATCH", level="ERROR", expected_order_id=order_id, returned_order_id=capture_json.get("id"))
        return False, None, capture_json, "PayPal order ID mismatch."

    try:
        purchase_units = capture_json.get("purchase_units") or []
        captures = (purchase_units[0].get("payments") or {}).get("captures") or []
        capture_unit = captures[0]
        capture_id = capture_unit.get("id") or order_id
        capture_status = capture_unit.get("status")
        amount_obj = capture_unit.get("amount") or {}
        capture_currency = amount_obj.get("currency_code")
        captured_value = Decimal(str(amount_obj.get("value"))).quantize(Decimal("0.01"))
    except (IndexError, KeyError, TypeError, InvalidOperation):
        log_payment_event("PAYPAL_CAPTURE_MALFORMED", level="ERROR", order_id=order_id, response=str(capture_json))
        return False, None, capture_json, "Invalid PayPal capture verification response."

    if capture_status != "COMPLETED":
        log_payment_event("PAYPAL_CAPTURE_UNIT_NOT_COMPLETED", level="ERROR", order_id=order_id, capture_id=capture_id, capture_status=capture_status)
        return False, None, capture_json, "PayPal capture status is not completed."

    if expected_currency and capture_currency != expected_currency:
        log_payment_event("PAYPAL_CURRENCY_MISMATCH", level="ERROR", order_id=order_id, capture_id=capture_id, expected=expected_currency, actual=capture_currency)
        return False, None, capture_json, f"Unexpected currency {capture_currency}."

    if expected_amount_decimal is not None:
        expected_val = Decimal(str(expected_amount_decimal)).quantize(Decimal("0.01"))
        if captured_value != expected_val:
            log_payment_event(
                "PAYPAL_AMOUNT_MISMATCH",
                level="ERROR",
                order_id=order_id,
                capture_id=capture_id,
                expected=f"{expected_val:.2f}",
                captured=f"{captured_value:.2f}",
            )
            return False, None, capture_json, "Payment amount verification failed."

    log_payment_event(
        "PAYPAL_CAPTURE_VERIFIED",
        order_id=order_id,
        capture_id=capture_id,
        amount=f"{captured_value:.2f}",
        currency=capture_currency,
    )
    return True, capture_id, capture_json, None


def verify_paypal_webhook_signature(headers, body_dict):
    """Verify an incoming PayPal webhook event via PayPal verify-webhook-signature API."""
    webhook_id = (getattr(settings, "PAYPAL_WEBHOOK_ID", "") or "").strip()
    if not webhook_id:
        log_payment_event("PAYPAL_WEBHOOK_ID_MISSING", level="ERROR")
        return False

    api_base, client_id, client_secret = get_paypal_api_config()
    if not client_id or not client_secret:
        log_payment_event("PAYPAL_WEBHOOK_CREDENTIALS_MISSING", level="ERROR")
        return False

    access_token, _ = get_paypal_access_token(api_base, client_id, client_secret)
    if not access_token:
        log_payment_event("PAYPAL_WEBHOOK_AUTH_FAILED", level="ERROR")
        return False

    verify_payload = {
        "auth_algo": headers.get("PAYPAL-AUTH-ALGO", ""),
        "cert_url": headers.get("PAYPAL-CERT-URL", ""),
        "transmission_id": headers.get("PAYPAL-TRANSMISSION-ID", ""),
        "transmission_sig": headers.get("PAYPAL-TRANSMISSION-SIG", ""),
        "transmission_time": headers.get("PAYPAL-TRANSMISSION-TIME", ""),
        "webhook_id": webhook_id,
        "webhook_event": body_dict,
    }
    resp = requests.post(
        f"{api_base}/v1/notifications/verify-webhook-signature",
        json=verify_payload,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {access_token}",
        },
        timeout=15,
    )
    verified = resp.status_code == 200 and resp.json().get("verification_status") == "SUCCESS"
    if not verified:
        log_payment_event("PAYPAL_WEBHOOK_SIGNATURE_INVALID", level="ERROR", status_code=resp.status_code, event_type=body_dict.get("event_type"))
    return verified


def record_paypal_reference_on_payment(payment_obj, order_id=None, capture_id=None):
    """Persist PayPal transaction & order reference on Payments.code (if blank) and Payments.message."""
    ref_parts = []
    if order_id:
        ref_parts.append(f"Order: {order_id}")
    if capture_id and capture_id != order_id:
        ref_parts.append(f"Txn: {capture_id}")
    elif capture_id:
        ref_parts.append(f"Txn: {capture_id}")

    if not payment_obj.code and (capture_id or order_id):
        payment_obj.code = (capture_id or order_id)[:250]

    if ref_parts:
        note = f"Paid via PayPal ({', '.join(ref_parts)})"
        existing_msg = (payment_obj.message or "").strip()
        if note not in existing_msg:
            payment_obj.message = f"{existing_msg} | {note}".strip(" | ")
