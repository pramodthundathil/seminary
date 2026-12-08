from decimal import Decimal, InvalidOperation
import hashlib
import logging
from urllib.parse import urlparse
import requests
from django.conf import settings
from django.core.cache import cache
from home.logging_utils import log_payment_event

logger = logging.getLogger("payment")

# (connect timeout, read timeout) in seconds for PayPal REST calls.
PAYPAL_HTTP_TIMEOUT = (10, 30)

# PayPal error issues where the buyer should be sent back to pick another funding source.
# See https://developer.paypal.com/docs/checkout/standard/customize/handle-funding-failures/
PAYPAL_RESTARTABLE_ISSUES = {"INSTRUMENT_DECLINED"}

PAYPAL_ISSUE_MESSAGES = {
    "INSTRUMENT_DECLINED": "Your card or bank declined this payment. Please choose a different card or payment method.",
    "PAYER_CANNOT_PAY": "PayPal could not process this payment with the selected account. Please try a different payment method.",
    "TRANSACTION_REFUSED": "PayPal refused this transaction. Please try a different payment method or contact your bank.",
    "PAYER_ACTION_REQUIRED": "PayPal needs additional action from you to complete this payment. Please try again.",
    "ORDER_NOT_APPROVED": "The payment was not approved in PayPal. Please try again.",
    "ORDER_EXPIRED": "This PayPal checkout session has expired. Please start the payment again.",
    "MAX_NUMBER_OF_PAYMENT_ATTEMPTS_EXCEEDED": "Too many payment attempts for this checkout. Please start the payment again.",
    "CAPTURE_PENDING": "Your payment was received by PayPal and is pending review. We will confirm by email once PayPal completes it — please do not pay again.",
    "CAPTURE_DECLINED": "PayPal declined this payment. No money was taken. Please try a different payment method.",
    "ORDER_MISMATCH": "This PayPal checkout does not match the payment you are trying to make. Please reload the page and try again.",
    "PAYPAL_UNAVAILABLE": "We could not reach PayPal to confirm your payment. Please wait a minute and check your payment status before trying again.",
}


class PayPalVerificationError(Exception):
    """Internal: carries an issue code + log context for a failed verification."""

    def __init__(self, issue, message, **log_fields):
        super().__init__(message)
        self.issue = issue
        self.message = message
        self.log_fields = log_fields


def get_paypal_api_config():
    """Return (api_base, client_id, client_secret) for live or sandbox PayPal."""
    client_id = (getattr(settings, "PAYPAL_CLIENT_ID", "") or "").strip()
    client_secret = (getattr(settings, "PAYPAL_CLIENT_SECRET", "") or "").strip()
    api_base = (
        getattr(settings, "PAYPAL_API_BASE", "")
        or getattr(settings, "PAYPAL_BASE_URL", "")
        or ""
    ).strip().rstrip("/")
    if not api_base:
        mode = (
            getattr(settings, "PAYPAL_MODE", "")
            or getattr(settings, "PAYPAL_ENVIRONMENT", "")
            or "live"
        ).strip().lower()
        api_base = "https://api-m.paypal.com" if mode == "live" else "https://api-m.sandbox.paypal.com"
    return api_base, client_id, client_secret


def _safe_json(response):
    try:
        data = response.json()
        return data if isinstance(data, dict) else {"data": data}
    except ValueError:
        return {"http_status": response.status_code, "raw": (response.text or "")[:500]}


def _extract_debug_id(response, resp_json):
    if isinstance(resp_json, dict) and resp_json.get("debug_id"):
        return resp_json.get("debug_id")
    headers = getattr(response, "headers", None)
    if headers is not None and hasattr(headers, "get"):
        for key in ("PayPal-Debug-Id", "paypal-debug-id"):
            val = headers.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
    return None


def _extract_order_id(path, resp_json):
    if isinstance(resp_json, dict) and resp_json.get("id") and path.startswith("/v2/checkout/orders"):
        return resp_json.get("id")
    prefix = "/v2/checkout/orders/"
    if path.startswith(prefix):
        rest = path[len(prefix):].split("/", 1)[0]
        return rest or None
    return None


def _token_cache_key(api_base, client_id):
    digest = hashlib.sha256(f"{api_base}|{client_id}".encode("utf-8")).hexdigest()[:24]
    return f"paypal_access_token:{digest}"


def get_paypal_access_token(api_base, client_id, client_secret, force_refresh=False):
    """Fetch (and cache) an OAuth2 bearer token from the PayPal REST API."""
    cache_key = _token_cache_key(api_base, client_id)
    if not force_refresh:
        cached = cache.get(cache_key)
        if cached:
            return cached, {"cached": True}

    token_url = f"{api_base}/v1/oauth2/token"
    hostname = urlparse(token_url).hostname or ""
    logger.info("[PAYPAL_API_REQUEST] endpoint=%s hostname=%s method=POST context=oauth_token", token_url, hostname)

    try:
        token_response = requests.post(
            token_url,
            headers={
                "Accept": "application/json",
                "Accept-Language": "en_US",
                "Content-Type": "application/x-www-form-urlencoded",
            },
            data={"grant_type": "client_credentials"},
            auth=(client_id, client_secret),
            timeout=PAYPAL_HTTP_TIMEOUT,
        )
    except requests.RequestException as exc:
        logger.error(
            "[PAYPAL_API_RESPONSE] endpoint=%s hostname=%s status_code=%s order_id=%s debug_id=%s issue=%s",
            token_url,
            hostname,
            None,
            None,
            None,
            type(exc).__name__,
        )
        return None, {"error": f"{type(exc).__name__}: {exc}"}

    token_json = _safe_json(token_response)
    access_token = token_json.get("access_token")
    debug_id = _extract_debug_id(token_response, token_json)
    issue = None if access_token and token_response.status_code < 400 else (
        token_json.get("error") or get_paypal_issue(token_json)
    )
    logger.info(
        "[PAYPAL_API_RESPONSE] endpoint=%s hostname=%s status_code=%s order_id=%s debug_id=%s issue=%s",
        token_url,
        hostname,
        token_response.status_code,
        None,
        debug_id,
        issue,
    )
    if access_token:
        try:
            expires_in = int(token_json.get("expires_in") or 0)
        except (TypeError, ValueError):
            expires_in = 0
        # Refresh 5 minutes before PayPal expires the token.
        ttl = max(60, expires_in - 300) if expires_in else 600
        cache.set(cache_key, access_token, ttl)
    return access_token, token_json


def _paypal_request(method, path, context, json_body=None, extra_headers=None, retries=0):
    """
    Call the PayPal REST API with a cached token.
    - Refreshes the token once on HTTP 401.
    - Retries timeouts / connection errors / 5xx up to `retries` times
      (only pass retries>0 for idempotent calls, e.g. with PayPal-Request-Id).
    Returns (http_status or None, json_dict).
    """
    api_base, client_id, client_secret = get_paypal_api_config()
    if not client_id or not client_secret:
        log_payment_event("PAYPAL_CONFIG_MISSING", level="ERROR", context=context)
        return None, {"name": "CONFIG_MISSING", "message": "PayPal credentials are not configured on the server."}

    request_url = f"{api_base}{path}"
    hostname = urlparse(request_url).hostname or ""

    token_refreshed = False
    attempt = 0
    while True:
        access_token, token_json = get_paypal_access_token(
            api_base, client_id, client_secret, force_refresh=token_refreshed
        )
        if not access_token:
            safe_token_details = {
                k: v for k, v in token_json.items()
                if k not in ("access_token", "client_secret")
            } if isinstance(token_json, dict) else {}
            log_payment_event("PAYPAL_AUTH_FAILED", level="ERROR", context=context, api_base=api_base, details=str(safe_token_details))
            return None, {"name": "AUTH_FAILED", "message": "PayPal authentication failed."}

        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {access_token}",
        }
        if extra_headers:
            headers.update(extra_headers)

        logger.info(
            "[PAYPAL_API_REQUEST] endpoint=%s hostname=%s method=%s context=%s",
            request_url,
            hostname,
            method,
            context,
        )
        try:
            response = requests.request(
                method,
                request_url,
                json=json_body,
                headers=headers,
                timeout=PAYPAL_HTTP_TIMEOUT,
            )
        except requests.RequestException as exc:
            logger.error(
                "[PAYPAL_API_RESPONSE] endpoint=%s hostname=%s status_code=%s order_id=%s debug_id=%s issue=%s",
                request_url,
                hostname,
                None,
                _extract_order_id(path, None),
                None,
                type(exc).__name__,
            )
            if attempt < retries:
                attempt += 1
                log_payment_event("PAYPAL_HTTP_RETRY", level="WARNING", context=context, attempt=attempt, error=f"{type(exc).__name__}: {exc}")
                continue
            log_payment_event("PAYPAL_HTTP_ERROR", level="ERROR", context=context, error=f"{type(exc).__name__}: {exc}")
            return None, {"name": "PAYPAL_UNAVAILABLE", "message": str(exc)}

        resp_json = _safe_json(response)
        order_id = _extract_order_id(path, resp_json)
        debug_id = _extract_debug_id(response, resp_json)
        issue = get_paypal_issue(resp_json) if response.status_code >= 400 else None
        logger.info(
            "[PAYPAL_API_RESPONSE] endpoint=%s hostname=%s status_code=%s order_id=%s debug_id=%s issue=%s",
            request_url,
            hostname,
            response.status_code,
            order_id,
            debug_id,
            issue,
        )

        if response.status_code == 401 and not token_refreshed:
            token_refreshed = True
            continue

        if response.status_code >= 500 and attempt < retries:
            attempt += 1
            log_payment_event("PAYPAL_HTTP_RETRY", level="WARNING", context=context, attempt=attempt, status_code=response.status_code)
            continue

        return response.status_code, resp_json


def get_paypal_issue(paypal_json):
    """Extract PayPal's error issue code (e.g. INSTRUMENT_DECLINED) from an error response."""
    if not isinstance(paypal_json, dict):
        return None
    details = paypal_json.get("details") or []
    if details and isinstance(details[0], dict) and details[0].get("issue"):
        return details[0]["issue"]
    return paypal_json.get("name")


def _first_purchase_unit(order_json):
    units = order_json.get("purchase_units") or []
    return units[0] if units and isinstance(units[0], dict) else {}


def _first_capture(order_json):
    captures = (_first_purchase_unit(order_json).get("payments") or {}).get("captures") or []
    return captures[0] if captures and isinstance(captures[0], dict) else None


def _to_money(value):
    return Decimal(str(value)).quantize(Decimal("0.01"))


def create_paypal_order_api(amount_decimal, reference_id, custom_id, description):
    """Create a PayPal v2 order for exact USD amount_decimal. Returns (ok, order_id, raw_or_err)."""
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
        "application_context": {
            "brand_name": "Trinity Theological Seminary",
            "shipping_preference": "NO_SHIPPING",
            "user_action": "PAY_NOW",
        },
    }

    status_code, order_json = _paypal_request("POST", "/v2/checkout/orders", context="create_order", json_body=body)
    order_id = order_json.get("id")
    if not order_id:
        log_payment_event(
            "PAYPAL_ORDER_CREATE_FAILED",
            level="ERROR",
            reference_id=reference_id,
            custom_id=custom_id,
            amount=f"{amount_decimal:.2f}",
            status_code=status_code,
            response=str(order_json),
        )
        return False, None, order_json.get("message") or "Failed to create PayPal order."
    log_payment_event("PAYPAL_ORDER_CREATED", order_id=order_id, amount=f"{amount_decimal:.2f}", reference_id=reference_id, custom_id=custom_id)
    return True, order_id, order_json


def _verify_order_matches(order_id, order_json, expected_amount, expected_currency, expected_custom_id):
    """Check the order's purchase unit belongs to the expected payment before/after capture."""
    unit = _first_purchase_unit(order_json)
    actual_custom_id = unit.get("custom_id")
    capture = _first_capture(order_json)
    if not actual_custom_id and capture:
        actual_custom_id = capture.get("custom_id")

    if expected_custom_id is not None:
        expected_custom_id = str(expected_custom_id)[:127]
        if not actual_custom_id:
            # PayPal's documented order samples don't always show custom_id. Never block a
            # legitimate payment on its absence; amount/currency + session checks still apply.
            log_payment_event("PAYPAL_CUSTOM_ID_MISSING", level="WARNING", order_id=order_id, expected_custom_id=expected_custom_id)
        elif actual_custom_id != expected_custom_id:
            raise PayPalVerificationError(
                "ORDER_MISMATCH",
                "PayPal order does not match this payment.",
                expected_custom_id=expected_custom_id,
                actual_custom_id=actual_custom_id,
            )

    amount_obj = unit.get("amount") or {}
    if amount_obj:
        currency = amount_obj.get("currency_code")
        if expected_currency and currency != expected_currency:
            raise PayPalVerificationError("ORDER_MISMATCH", f"Unexpected currency {currency}.", expected=expected_currency, actual=currency)
        if expected_amount is not None:
            try:
                order_value = _to_money(amount_obj.get("value"))
            except (InvalidOperation, TypeError):
                raise PayPalVerificationError("ORDER_MISMATCH", "Invalid PayPal order amount.")
            if order_value != expected_amount:
                raise PayPalVerificationError(
                    "ORDER_MISMATCH",
                    "Payment amount verification failed.",
                    expected=f"{expected_amount:.2f}",
                    actual=f"{order_value:.2f}",
                )


def capture_and_verify_paypal_order(
    order_id,
    expected_amount_decimal=None,
    expected_currency="USD",
    idempotency_key=None,
    expected_custom_id=None,
):
    """
    Verify a PayPal v2 order belongs to the expected payment, capture it, then strictly
    verify completion, currency, and captured amount.

    Returns (ok, capture_id, capture_json, error_message).
    On failure, use `describe_capture_failure(capture_json, error_message)` to get a
    buyer-facing message and issue code.
    """
    expected_amount = _to_money(expected_amount_decimal) if expected_amount_decimal is not None else None

    # 1. Look the order up BEFORE capturing so money is never taken for the wrong payment.
    status_code, order_json = _paypal_request("GET", f"/v2/checkout/orders/{order_id}", context="get_order", retries=2)
    if status_code != 200:
        log_payment_event("PAYPAL_ORDER_LOOKUP_FAILED", level="ERROR", order_id=order_id, status_code=status_code, response=str(order_json))
        if status_code is None:
            return False, None, {"name": "PAYPAL_UNAVAILABLE"}, PAYPAL_ISSUE_MESSAGES["PAYPAL_UNAVAILABLE"]
        return False, None, order_json, "PayPal order could not be found."

    try:
        _verify_order_matches(order_id, order_json, expected_amount, expected_currency, expected_custom_id)
    except PayPalVerificationError as err:
        log_payment_event("PAYPAL_PRECAPTURE_MISMATCH", level="ERROR", order_id=order_id, issue=err.issue, message=err.message, **err.log_fields)
        return False, None, {"name": err.issue, "message": err.message}, err.message

    order_status = order_json.get("status")
    if order_status == "COMPLETED":
        # Already captured earlier (e.g. a retry after a network timeout) — verify that capture.
        log_payment_event("PAYPAL_ORDER_ALREADY_COMPLETED", order_id=order_id)
        capture_json = order_json
    else:
        if order_status != "APPROVED":
            log_payment_event("PAYPAL_ORDER_NOT_APPROVED", level="ERROR", order_id=order_id, status=order_status)
            return False, None, {"name": "ORDER_NOT_APPROVED", "order_status": order_status}, PAYPAL_ISSUE_MESSAGES["ORDER_NOT_APPROVED"]

        # 2. Capture. PayPal-Request-Id makes retries safe (PayPal returns the original result).
        headers = {"Prefer": "return=representation"}
        if idempotency_key:
            headers["PayPal-Request-Id"] = str(idempotency_key)[:108]
        status_code, capture_json = _paypal_request(
            "POST",
            f"/v2/checkout/orders/{order_id}/capture",
            context="capture_order",
            extra_headers=headers,
            retries=2 if idempotency_key else 0,
        )
        if status_code is None:
            return False, None, capture_json, PAYPAL_ISSUE_MESSAGES["PAYPAL_UNAVAILABLE"]

        if get_paypal_issue(capture_json) == "ORDER_ALREADY_CAPTURED":
            status_code, capture_json = _paypal_request("GET", f"/v2/checkout/orders/{order_id}", context="get_order_after_capture", retries=2)
            if status_code != 200:
                return False, None, capture_json, PAYPAL_ISSUE_MESSAGES["PAYPAL_UNAVAILABLE"]

    if capture_json.get("status") != "COMPLETED":
        log_payment_event(
            "PAYPAL_CAPTURE_NOT_COMPLETED",
            level="ERROR",
            order_id=order_id,
            status=capture_json.get("status"),
            issue=get_paypal_issue(capture_json),
            debug_id=capture_json.get("debug_id"),
            response=str(capture_json),
        )
        return False, None, capture_json, "PayPal payment was not completed."

    if capture_json.get("id") and capture_json.get("id") != order_id:
        log_payment_event("PAYPAL_ORDER_ID_MISMATCH", level="ERROR", expected_order_id=order_id, returned_order_id=capture_json.get("id"))
        return False, None, capture_json, "PayPal order ID mismatch."

    capture_unit = _first_capture(capture_json)
    try:
        capture_id = capture_unit.get("id") or order_id
        capture_status = capture_unit.get("status")
        amount_obj = capture_unit.get("amount") or {}
        capture_currency = amount_obj.get("currency_code")
        captured_value = _to_money(amount_obj.get("value"))
    except (AttributeError, KeyError, TypeError, InvalidOperation):
        log_payment_event("PAYPAL_CAPTURE_MALFORMED", level="ERROR", order_id=order_id, response=str(capture_json))
        return False, None, capture_json, "Invalid PayPal capture verification response."

    if capture_status != "COMPLETED":
        log_payment_event(
            "PAYPAL_CAPTURE_UNIT_NOT_COMPLETED",
            level="ERROR",
            order_id=order_id,
            capture_id=capture_id,
            capture_status=capture_status,
            status_details=str(capture_unit.get("status_details")),
        )
        return False, None, capture_json, "PayPal capture status is not completed."

    if expected_currency and capture_currency != expected_currency:
        log_payment_event("PAYPAL_CURRENCY_MISMATCH", level="ERROR", order_id=order_id, capture_id=capture_id, expected=expected_currency, actual=capture_currency)
        return False, None, capture_json, f"Unexpected currency {capture_currency}."

    if expected_amount is not None and captured_value != expected_amount:
        log_payment_event(
            "PAYPAL_AMOUNT_MISMATCH",
            level="ERROR",
            order_id=order_id,
            capture_id=capture_id,
            expected=f"{expected_amount:.2f}",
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


def describe_capture_failure(capture_json, error_message=None):
    """
    Turn a failed capture result into a buyer-facing payload.
    Returns (payload_dict, http_status). payload has status, issue, message, restart.
      status: "failed" or "pending" (pending = money is with PayPal; webhook will finish it).
      restart: True when the PayPal popup should be reopened so the buyer can pick
               another card/funding source (frontend calls actions.restart()).
    """
    capture_json = capture_json if isinstance(capture_json, dict) else {}
    issue = get_paypal_issue(capture_json)

    capture_unit = _first_capture(capture_json) if capture_json.get("purchase_units") else None
    if capture_unit:
        unit_status = capture_unit.get("status")
        if unit_status == "PENDING":
            issue = "CAPTURE_PENDING"
        elif unit_status in ("DECLINED", "FAILED"):
            issue = "CAPTURE_DECLINED"

    message = PAYPAL_ISSUE_MESSAGES.get(issue) or error_message or "PayPal payment was not completed. No money was taken."
    if issue == "CAPTURE_PENDING":
        return {"status": "pending", "issue": issue, "message": message, "restart": False}, 202
    return {
        "status": "failed",
        "issue": issue or "PAYMENT_FAILED",
        "message": message,
        "restart": issue in PAYPAL_RESTARTABLE_ISSUES,
    }, 400


def verify_paypal_webhook_signature(headers, body_dict):
    """Verify an incoming PayPal webhook event via PayPal verify-webhook-signature API."""
    webhook_id = (getattr(settings, "PAYPAL_WEBHOOK_ID", "") or "").strip()
    if not webhook_id:
        log_payment_event("PAYPAL_WEBHOOK_ID_MISSING", level="ERROR")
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
    status_code, resp_json = _paypal_request(
        "POST",
        "/v1/notifications/verify-webhook-signature",
        context="verify_webhook",
        json_body=verify_payload,
        retries=1,
    )
    verified = status_code == 200 and resp_json.get("verification_status") == "SUCCESS"
    if not verified:
        log_payment_event("PAYPAL_WEBHOOK_SIGNATURE_INVALID", level="ERROR", status_code=status_code, event_type=body_dict.get("event_type"))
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

    if hasattr(payment_obj, "payment_method"):
        payment_obj.payment_method = "paypal"

    if ref_parts:
        note = f"Paid via PayPal ({', '.join(ref_parts)})"
        existing_msg = (payment_obj.message or "").strip()
        if note not in existing_msg:
            payment_obj.message = f"{existing_msg} | {note}".strip(" | ")
