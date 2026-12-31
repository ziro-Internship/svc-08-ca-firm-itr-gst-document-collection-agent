"""Secure firm registration, platform administration and provisioning."""

import os
import logging
import re
import uuid
import time
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote

import httpx

logger = logging.getLogger(__name__)


class RegistrationError(RuntimeError):
    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code


_registration_attempts: dict[str, list[float]] = {}


def check_registration_rate_limit(ip_address: str) -> None:
    now = time.monotonic()
    cutoff = now - 900
    attempts = [
        timestamp for timestamp in _registration_attempts.get(ip_address, [])
        if timestamp > cutoff
    ]
    if len(attempts) >= 5:
        raise RegistrationError(
            "Too many registration attempts. Try again later.",
            429,
        )
    attempts.append(now)
    _registration_attempts[ip_address] = attempts


def _service_configuration() -> tuple[str, str]:
    url = os.getenv("SUPABASE_URL", "").strip().rstrip("/")
    key = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "").strip()
    if not url or not key:
        raise RegistrationError("Supabase configuration is incomplete.", 503)
    return url, key


def _headers(key: str, prefer: str | None = None) -> dict[str, str]:
    headers = {
        "apikey": key,
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
    }
    if prefer:
        headers["Prefer"] = prefer
    return headers


def _safe_error_response(response: httpx.Response) -> str:
    """Extract a redacted Supabase error response for server logs."""

    try:
        data = response.json()
    except ValueError:
        data = {"message": response.text[:300]}

    if isinstance(data, dict):
        selected = {
            key: data.get(key)
            for key in (
                "code",
                "error_code",
                "message",
                "msg",
                "details",
                "hint",
            )
            if data.get(key) is not None
        }
    else:
        selected = {"message": str(data)[:300]}

    text = str(selected)
    text = re.sub(
        r"(?i)[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}",
        "<redacted-email>",
        text,
    )
    text = re.sub(
        r"(?i)(phone|registration_number|email)\)?\s*=\s*\([^)]*\)",
        r"\1=<redacted>",
        text,
    )
    text = re.sub(
        r"(?<!\d)(?:\+\d[\d\s().-]{7,19})(?!\d)",
        "<redacted-phone>",
        text,
    )
    return text[:700]


def _log_supabase_error(
    operation: str,
    table: str,
    response: httpx.Response,
) -> None:
    logger.warning(
        "Supabase REST %s failed table=%s status=%s error=%s",
        operation,
        table,
        response.status_code,
        _safe_error_response(response),
    )


def _rest(table: str, query: str = "") -> str:
    url, _ = _service_configuration()
    return f"{url}/rest/v1/{table}" + (f"?{query}" if query else "")


def _get(table: str, query: str) -> list[dict[str, Any]]:
    _, key = _service_configuration()
    try:
        response = httpx.get(
            _rest(table, query),
            headers=_headers(key),
            timeout=20,
        )
        response.raise_for_status()
        rows = response.json()
    except httpx.HTTPStatusError as exc:
        _log_supabase_error("GET", table, exc.response)
        raise RegistrationError("Supabase request failed.", 503) from exc
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning("Supabase REST GET failed table=%s error=%s", table, type(exc).__name__)
        raise RegistrationError("Supabase request failed.", 503) from exc
    if not isinstance(rows, list):
        raise RegistrationError("Invalid Supabase response.", 503)
    return rows


def _post(table: str, record: dict[str, Any]) -> dict[str, Any]:
    _, key = _service_configuration()
    try:
        response = httpx.post(
            _rest(table),
            headers=_headers(key, "return=representation"),
            json=record,
            timeout=20,
        )
        response.raise_for_status()
        rows = response.json()
    except httpx.HTTPStatusError as exc:
        _log_supabase_error("POST", table, exc.response)
        raise RegistrationError("Supabase request failed.", 503) from exc
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning("Supabase REST POST failed table=%s error=%s", table, type(exc).__name__)
        raise RegistrationError("Supabase request failed.", 503) from exc
    if not isinstance(rows, list) or not rows:
        raise RegistrationError("Supabase did not return the created record.", 503)
    return rows[0]


def _patch(table: str, query: str, record: dict[str, Any]) -> None:
    _, key = _service_configuration()
    try:
        response = httpx.patch(
            _rest(table, query),
            headers=_headers(key),
            json=record,
            timeout=20,
        )
        response.raise_for_status()
    except httpx.HTTPStatusError as exc:
        _log_supabase_error("PATCH", table, exc.response)
        raise RegistrationError("Supabase request failed.", 503) from exc
    except httpx.HTTPError as exc:
        logger.warning("Supabase REST PATCH failed table=%s error=%s", table, type(exc).__name__)
        raise RegistrationError("Supabase request failed.", 503) from exc


def validate_registration(data: dict[str, Any]) -> dict[str, str]:
    fields = (
        "ca_name",
        "email",
        "phone",
        "firm_name",
        "city",
        "state",
        "registration_number",
        "website",
    )
    clean = {
        field: str(data.get(field, "") or "").strip()
        for field in fields
    }
    required = (
        "ca_name",
        "email",
        "phone",
        "firm_name",
        "city",
        "state",
        "registration_number",
    )
    for field in required:
        if not clean[field]:
            raise RegistrationError(f"{field} is required.", 422)
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", clean["email"]):
        raise RegistrationError("A valid email address is required.", 422)
    if not re.fullmatch(r"[+\d][\d\s().-]{7,19}", clean["phone"]):
        raise RegistrationError("A valid phone number is required.", 422)
    if clean["website"] and not re.fullmatch(
        r"https?://[^\s]+",
        clean["website"],
        re.I,
    ):
        raise RegistrationError("Website must start with http:// or https://.", 422)
    clean["email"] = clean["email"].lower()
    clean["registration_number"] = clean["registration_number"].upper()
    return clean


def duplicate_email(email: str) -> bool:
    email = quote(email.lower(), safe="")
    if _get(
        "firm_registration_requests",
        f"email=eq.{email}&select=id",
    ):
        return True
    if _get("ca_staff_memberships", f"email=eq.{email}&select=auth_user_id"):
        return True
    return False


def duplicate_registration_number(number: str) -> bool:
    number = quote(number.upper(), safe="")
    if _get(
        "firm_registration_requests",
        f"registration_number=eq.{number}&select=id",
    ):
        return True
    return bool(_get("firms", f"registration_number=eq.{number}&select=firm_id"))


def submit_registration(data: dict[str, Any]) -> dict[str, Any]:
    clean = validate_registration(data)
    if duplicate_email(clean["email"]):
        raise RegistrationError("An account or request already uses this email.", 409)
    if find_auth_user_by_email(clean["email"]):
        raise RegistrationError("An Auth account already uses this email.", 409)
    if duplicate_registration_number(clean["registration_number"]):
        raise RegistrationError(
            "A firm request or registered firm already uses this registration number.",
            409,
        )
    clean["status"] = "pending"
    return _post("firm_registration_requests", clean)


def list_requests() -> list[dict[str, Any]]:
    return _get(
        "firm_registration_requests",
        "select=*",
    )


def get_request(request_id: str) -> dict[str, Any] | None:
    rows = _get(
        "firm_registration_requests",
        f"id=eq.{quote(request_id, safe='')}&select=*",
    )
    return rows[0] if rows else None


def update_request(request_id: str, record: dict[str, Any]) -> None:
    _patch(
        "firm_registration_requests",
        f"id=eq.{quote(request_id, safe='')}",
        record,
    )


def generate_firm_id() -> str:
    return f"F{uuid.uuid4().hex[:8].upper()}"


def create_firm(record: dict[str, Any]) -> dict[str, Any]:
    return _post("firms", record)


def get_firm_by_id(firm_id: str) -> dict[str, Any] | None:
    rows = _get("firms", f"firm_id=eq.{quote(firm_id, safe='')}&select=*")
    return rows[0] if rows else None


def create_membership(record: dict[str, Any]) -> dict[str, Any]:
    return _post("ca_staff_memberships", record)


def get_membership_by_email(email: str) -> dict[str, Any] | None:
    rows = _get(
        "ca_staff_memberships",
        f"email=eq.{quote(email.lower(), safe='')}&select=*",
    )
    return rows[0] if rows else None


def invite_user(email: str, redirect_to: str) -> str:
    url, key = _service_configuration()
    try:
        response = httpx.post(
            f"{url}/auth/v1/invite",
            headers=_headers(key),
            json={"email": email, "redirect_to": redirect_to},
            timeout=20,
        )
        response.raise_for_status()
        data = response.json()
    except httpx.HTTPStatusError as exc:
        _log_supabase_error("INVITE", "auth.users", exc.response)
        if exc.response.status_code == 429:
            raise RegistrationError(
                "Supabase invitation failed. Provisioning can be retried.",
                503,
            ) from exc
        raise RegistrationError(
            "Supabase invitation failed. Provisioning can be retried.",
            503,
        ) from exc
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning(
            "Supabase Auth invite failed operation=invite error=%s",
            type(exc).__name__,
        )
        raise RegistrationError(
            "Supabase invitation failed. Provisioning can be retried.",
            503,
        ) from exc
    try:
        return data["user"]["id"]
    except (KeyError, TypeError) as exc:
        raise RegistrationError("Invalid invitation response.", 503) from exc


def find_auth_user_by_email(email: str) -> str | None:
    url, key = _service_configuration()
    try:
        response = httpx.get(
            f"{url}/auth/v1/admin/users",
            headers=_headers(key),
            params={"email": email.lower()},
            timeout=20,
        )
        response.raise_for_status()
        data = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise RegistrationError("Unable to check existing Auth accounts.", 503) from exc
    users = data.get("users", []) if isinstance(data, dict) else []
    for user in users:
        if str(user.get("email", "")).lower() == email.lower():
            return user.get("id")
    return None


def approve_request(
    request_id: str,
    reviewer_id: str,
    redirect_to: str,
) -> dict[str, Any]:
    """Provision a firm and first Firm Admin, then approve the request."""

    request = get_request(request_id)
    if request is None:
        raise RegistrationError("Registration request not found.", 404)
    if request.get("status") == "approved":
        return request
    if request.get("status") != "pending":
        raise RegistrationError("Only pending requests can be approved.", 409)

    update_request(request_id, {"status": "approving"})
    request["status"] = "approving"

    clean = validate_registration(request)
    if duplicate_registration_number(clean["registration_number"]):
        existing = get_firm_by_registration_number(clean["registration_number"])
        if existing and request.get("provisioning_firm_id") != existing["firm_id"]:
            raise RegistrationError(
                "Registration number already belongs to another firm.",
                409,
            )

    firm_id = request.get("provisioning_firm_id")
    if firm_id:
        firm = get_firm_by_id(firm_id)
    else:
        firm = None
    if firm is None:
        while True:
            firm_id = generate_firm_id()
            if get_firm_by_id(firm_id) is None:
                break
        try:
            firm = create_firm({
                "firm_id": firm_id,
                "firm_name": clean["firm_name"],
                "city": clean["city"],
                "state": clean["state"],
                "registration_number": clean["registration_number"],
                "website": clean["website"] or None,
            })
        except RegistrationError:
            update_request(request_id, {"status": "pending"})
            raise
        update_request(request_id, {
            "provisioning_firm_id": firm_id,
            "provisioning_state": "firm_created",
        })
    firm_id = firm["firm_id"]

    auth_user_id = request.get("auth_user_id")
    if not auth_user_id:
        try:
            auth_user_id = invite_user(clean["email"], redirect_to)
        except RegistrationError as exc:
            update_request(request_id, {
                "status": "pending",
                "provisioning_state": "invite_failed",
                "invite_error": str(exc),
            })
            raise
        update_request(request_id, {
            "auth_user_id": auth_user_id,
            "provisioning_state": "invited",
            "invite_sent_at": datetime.now(timezone.utc).isoformat(),
            "invite_error": None,
        })

    membership = get_membership_by_email(clean["email"])
    if membership:
        if membership.get("firm_id") != firm_id:
            raise RegistrationError(
                "Existing membership belongs to another firm.",
                409,
            )
        if (
            membership.get("status") != "active"
            or membership.get("role") != "Firm Admin"
        ):
            _patch(
                "ca_staff_memberships",
                f"auth_user_id=eq.{quote(membership['auth_user_id'], safe='')}",
                {
                    "firm_id": firm_id,
                    "role": "Firm Admin",
                    "status": "active",
                },
            )
    else:
        try:
            create_membership({
                "auth_user_id": auth_user_id,
                "name": clean["ca_name"],
                "email": clean["email"],
                "firm_id": firm_id,
                "role": "Firm Admin",
                "status": "active",
            })
        except RegistrationError as exc:
            update_request(request_id, {
                "status": "pending",
                "provisioning_state": "membership_failed",
                "invite_error": str(exc),
            })
            raise

    try:
        update_request(request_id, {
            "status": "approved",
            "reviewed_at": datetime.now(timezone.utc).isoformat(),
            "reviewed_by": reviewer_id,
            "provisioning_state": "completed",
            "admin_notes": "Approved and provisioned.",
        })
    except RegistrationError:
        update_request(request_id, {"status": "pending"})
        raise
    return get_request(request_id) or request


def reject_request(
    request_id: str,
    reviewer_id: str,
    reason: str,
) -> dict[str, Any]:
    request = get_request(request_id)
    if request is None:
        raise RegistrationError("Registration request not found.", 404)
    if request.get("status") != "pending":
        raise RegistrationError("Only pending requests can be rejected.", 409)
    update_request(request_id, {
        "status": "rejected",
        "reviewed_at": datetime.now(timezone.utc).isoformat(),
        "reviewed_by": reviewer_id,
        "admin_notes": reason.strip() or None,
    })
    return get_request(request_id) or request


def get_firm_by_registration_number(number: str) -> dict[str, Any] | None:
    rows = _get(
        "firms",
        f"registration_number=eq.{quote(number.upper(), safe='')}&select=*",
    )
    return rows[0] if rows else None
