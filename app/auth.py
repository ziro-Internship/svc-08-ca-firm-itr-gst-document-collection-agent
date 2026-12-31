"""Supabase Auth session and CA staff membership integration."""

import os
import secrets
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

import httpx


class AuthError(RuntimeError):
    """Raised when authentication or staff authorization fails."""

    def __init__(self, message: str, status_code: int = 401):
        super().__init__(message)
        self.status_code = status_code


@dataclass
class AuthSession:
    access_token: str
    refresh_token: str
    expires_in: int
    user_id: str
    email: str


@dataclass
class Staff:
    auth_user_id: str
    name: str
    email: str
    firm_id: str
    role: str
    status: str


@dataclass
class PlatformAdmin:
    auth_user_id: str
    name: str
    email: str
    status: str


def _configuration() -> tuple[str, str]:
    url = os.getenv("SUPABASE_URL", "").strip().rstrip("/")
    key = (
        os.getenv("SUPABASE_ANON_KEY", "").strip()
        or os.getenv("SUPABASE_SERVICE_ROLE_KEY", "").strip()
    )
    if not url or not key:
        raise AuthError("Supabase Auth configuration is incomplete.", 503)
    return url, key


def _service_configuration() -> tuple[str, str]:
    url = os.getenv("SUPABASE_URL", "").strip().rstrip("/")
    key = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "").strip()
    if not url or not key:
        raise AuthError("Supabase membership configuration is incomplete.", 503)
    return url, key


def _auth_headers(key: str, token: str | None = None) -> dict[str, str]:
    return {
        "apikey": key,
        "Authorization": f"Bearer {token or key}",
        "Content-Type": "application/json",
    }


def login(email: str, password: str) -> AuthSession:
    """Create a Supabase password session."""

    url, key = _configuration()
    try:
        response = httpx.post(
            f"{url}/auth/v1/token?grant_type=password",
            headers=_auth_headers(key),
            json={"email": email, "password": password},
            timeout=20,
        )
    except httpx.HTTPError as exc:
        raise AuthError("Authentication service unavailable.", 503) from exc

    if response.status_code in {400, 401, 403}:
        raise AuthError("Invalid email or password.", 401)
    if response.status_code >= 400:
        raise AuthError("Authentication service unavailable.", 503)

    try:
        data = response.json()
        user = data["user"]
        return AuthSession(
            access_token=data["access_token"],
            refresh_token=data["refresh_token"],
            expires_in=int(data.get("expires_in", 3600)),
            user_id=user["id"],
            email=user.get("email", email),
        )
    except (ValueError, KeyError, TypeError) as exc:
        raise AuthError("Invalid authentication response.", 503) from exc


def get_user(access_token: str) -> dict[str, Any]:
    """Verify an access token through Supabase Auth."""

    url, key = _configuration()
    try:
        response = httpx.get(
            f"{url}/auth/v1/user",
            headers=_auth_headers(key, access_token),
            timeout=20,
        )
    except httpx.HTTPError as exc:
        raise AuthError("Authentication service unavailable.", 503) from exc

    if response.status_code in {401, 403}:
        raise AuthError("Session expired or invalid.", 401)
    if response.status_code >= 400:
        raise AuthError("Authentication service unavailable.", 503)

    try:
        user = response.json()
        if not isinstance(user, dict) or not user.get("id"):
            raise KeyError("id")
        return user
    except (ValueError, KeyError, TypeError) as exc:
        raise AuthError("Invalid authentication response.", 503) from exc


def refresh_session(refresh_token: str) -> AuthSession:
    """Exchange a refresh token for a new session."""

    url, key = _configuration()
    try:
        response = httpx.post(
            f"{url}/auth/v1/token?grant_type=refresh_token",
            headers=_auth_headers(key),
            json={"refresh_token": refresh_token},
            timeout=20,
        )
    except httpx.HTTPError as exc:
        raise AuthError("Authentication service unavailable.", 503) from exc

    if response.status_code in {400, 401, 403}:
        raise AuthError("Session expired or invalid.", 401)
    if response.status_code >= 400:
        raise AuthError("Authentication service unavailable.", 503)

    try:
        data = response.json()
        user = data["user"]
        return AuthSession(
            access_token=data["access_token"],
            refresh_token=data["refresh_token"],
            expires_in=int(data.get("expires_in", 3600)),
            user_id=user["id"],
            email=user.get("email", ""),
        )
    except (ValueError, KeyError, TypeError) as exc:
        raise AuthError("Invalid authentication response.", 503) from exc


def logout(access_token: str, refresh_token: str | None = None) -> None:
    """Revoke the current Supabase Auth session."""

    if refresh_token:
        try:
            session = refresh_session(refresh_token)
            access_token = session.access_token
        except AuthError:
            pass
    url, key = _configuration()
    try:
        response = httpx.post(
            f"{url}/auth/v1/logout?scope=local",
            headers=_auth_headers(key, access_token),
            timeout=20,
        )
    except httpx.HTTPError:
        return
    if response.status_code in {401, 403, 404}:
        return


def get_staff(auth_user_id: str) -> Staff:
    """Load trusted active staff membership from Supabase."""

    url, key = _service_configuration()
    query = (
        f"auth_user_id=eq.{quote(auth_user_id, safe='')}"
        "&select=auth_user_id,name,email,firm_id,role,status"
    )
    try:
        response = httpx.get(
            f"{url}/rest/v1/ca_staff_memberships?{query}",
            headers={
                "apikey": key,
                "Authorization": f"Bearer {key}",
                "Content-Type": "application/json",
            },
            timeout=20,
        )
    except httpx.HTTPError as exc:
        raise AuthError("Membership service unavailable.", 503) from exc

    if response.status_code >= 400:
        raise AuthError("Membership service unavailable.", 503)
    try:
        rows = response.json()
    except ValueError as exc:
        raise AuthError("Invalid membership response.", 503) from exc

    if not isinstance(rows, list) or not rows:
        raise AuthError("No active CA staff membership found.", 403)
    row = rows[0]
    if row.get("status") != "active":
        raise AuthError("This CA staff account is inactive.", 403)
    try:
        return Staff(
            auth_user_id=row["auth_user_id"],
            name=row["name"],
            email=row["email"],
            firm_id=row["firm_id"],
            role=row["role"],
            status=row["status"],
        )
    except KeyError as exc:
        raise AuthError("Invalid staff membership.", 503) from exc


def get_platform_admin(auth_user_id: str) -> PlatformAdmin:
    """Load trusted active platform administrator."""

    url, key = _service_configuration()
    query = (
        f"auth_user_id=eq.{quote(auth_user_id, safe='')}"
        "&select=auth_user_id,name,email,status"
    )
    try:
        response = httpx.get(
            f"{url}/rest/v1/platform_admins?{query}",
            headers={
                "apikey": key,
                "Authorization": f"Bearer {key}",
                "Content-Type": "application/json",
            },
            timeout=20,
        )
    except httpx.HTTPError as exc:
        raise AuthError("Administrator service unavailable.", 503) from exc
    if response.status_code >= 400:
        raise AuthError("Administrator service unavailable.", 503)
    try:
        rows = response.json()
    except ValueError as exc:
        raise AuthError("Invalid administrator response.", 503) from exc
    if not isinstance(rows, list) or not rows:
        raise AuthError("Platform administrator access denied.", 403)
    row = rows[0]
    if row.get("status") != "active":
        raise AuthError("This platform administrator account is inactive.", 403)
    try:
        return PlatformAdmin(
            auth_user_id=row["auth_user_id"],
            name=row["name"],
            email=row["email"],
            status=row["status"],
        )
    except KeyError as exc:
        raise AuthError("Invalid platform administrator.", 503) from exc


def csrf_token() -> str:
    """Generate a CSRF double-submit token."""

    return secrets.token_urlsafe(32)


_login_attempts: dict[str, list[float]] = {}


def check_login_rate_limit(ip_address: str) -> None:
    """Allow five login attempts per IP in fifteen minutes."""

    now = time.monotonic()
    cutoff = now - 900
    attempts = [
        timestamp for timestamp in _login_attempts.get(ip_address, [])
        if timestamp > cutoff
    ]
    if len(attempts) >= 5:
        raise AuthError("Too many login attempts. Try again later.", 429)
    attempts.append(now)
    _login_attempts[ip_address] = attempts
