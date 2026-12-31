import importlib

import pytest
from fastapi.testclient import TestClient

from app import auth
from app.auth import AuthError, AuthSession, PlatformAdmin, Staff

api_module = importlib.import_module("app.api")
client = TestClient(api_module.app)


@pytest.fixture(autouse=True)
def disable_login_rate_limit(monkeypatch):
    monkeypatch.setattr(auth, "check_login_rate_limit", lambda ip: None)


def _staff(role="CA", status="active", firm_id="F001"):
    return Staff(
        auth_user_id="user-1",
        name="Test CA",
        email="ca@example.com",
        firm_id=firm_id,
        role=role,
        status=status,
    )


def _session():
    return AuthSession(
        access_token="access-token",
        refresh_token="refresh-token",
        expires_in=3600,
        user_id="user-1",
        email="ca@example.com",
    )


def _real_auth_dependencies():
    saved = dict(api_module.app.dependency_overrides)
    api_module.app.dependency_overrides.pop(api_module.get_current_staff, None)
    api_module.app.dependency_overrides.pop(api_module.require_csrf, None)
    return saved


def _restore_auth_dependencies(saved):
    api_module.app.dependency_overrides.clear()
    api_module.app.dependency_overrides.update(saved)


def test_successful_ca_login(monkeypatch):
    monkeypatch.setattr(auth, "login", lambda email, password: _session())
    monkeypatch.setattr(auth, "get_staff", lambda user_id: _staff())

    response = client.post(
        "/api/auth/login",
        json={
            "email": "ca@example.com",
            "password": "password",
            "remember": False,
        },
    )

    assert response.status_code == 200
    assert response.json()["role"] == "CA"
    assert "ca_access" in response.headers.get("set-cookie", "")
    assert "ca_csrf" in response.headers.get("set-cookie", "")
    client.cookies.clear()


def test_invalid_email_password(monkeypatch):
    def invalid(email, password):
        raise AuthError("Invalid email or password.", 401)

    monkeypatch.setattr(auth, "login", invalid)

    response = client.post(
        "/api/auth/login",
        json={"email": "bad@example.com", "password": "wrong"},
    )

    assert response.status_code == 401
    assert response.json()["detail"] == "Invalid email or password."


def test_unauthenticated_dashboard_and_api_access():
    client.cookies.clear()
    saved = _real_auth_dependencies()
    try:
        dashboard = client.get("/")
        api_response = client.get("/api/documents?client_id=C0001")
        assert dashboard.status_code == 200
        assert "CA Staff Sign In" in dashboard.text
        assert api_response.status_code == 401
    finally:
        _restore_auth_dependencies(saved)


def test_successful_logout(monkeypatch):
    saved = _real_auth_dependencies()
    try:
        monkeypatch.setattr(
            auth,
            "logout",
            lambda token, refresh_token=None: None,
        )
        client.cookies.set("ca_access", "access-token", path="/")
        client.cookies.set("ca_csrf", "csrf-token", path="/")
        response = client.post(
            "/api/auth/logout",
            headers={"X-CSRF-Token": "csrf-token"},
        )
        assert response.status_code == 200
        assert response.json() == {"ok": True}
    finally:
        client.cookies.clear()
        _restore_auth_dependencies(saved)


def test_successful_platform_admin_login(monkeypatch):
    monkeypatch.setattr(auth, "login", lambda email, password: _session())
    monkeypatch.setattr(
        auth,
        "get_platform_admin",
        lambda user_id: PlatformAdmin(
            auth_user_id=user_id,
            name="Platform Admin",
            email="admin@example.com",
            status="active",
        ),
    )

    response = client.post(
        "/api/platform-admin/login",
        json={"email": "admin@example.com", "password": "password"},
    )

    assert response.status_code == 200
    assert response.json()["name"] == "Platform Admin"
    assert "pa_access" in response.headers.get("set-cookie", "")
    assert "pa_csrf" in response.headers.get("set-cookie", "")
    client.cookies.clear()


def test_successful_platform_admin_logout(monkeypatch):
    monkeypatch.setattr(
        auth,
        "logout",
        lambda token, refresh_token=None: None,
    )
    client.cookies.set("pa_access", "access-token", path="/")
    client.cookies.set("pa_csrf", "csrf-token", path="/")

    response = client.post(
        "/api/platform-admin/logout",
        headers={"X-CSRF-Token": "csrf-token"},
    )

    assert response.status_code == 200
    assert response.json() == {"ok": True}
    client.cookies.clear()


def test_authenticated_admin_dashboard_design(monkeypatch):
    admin = PlatformAdmin(
        auth_user_id="admin-1",
        name="Platform Admin",
        email="admin@example.com",
        status="active",
    )
    async def authenticated(request, response):
        return admin

    monkeypatch.setattr(
        api_module,
        "get_current_platform_admin",
        authenticated,
    )
    response = client.get("/admin")
    assert response.status_code == 200
    assert "Platform Administration" in response.text
    assert "Firm Registration Requests" in response.text
    assert "Total requests" in response.text
    assert 'view.textContent="View Details"' in response.text
    assert "details.innerHTML" not in response.text
    assert "tr.innerHTML" not in response.text


def test_official_logo_assets_are_served():
    for path in (
        "/static/ca-desk-official-logo.png",
        "/static/ca-desk-logo-sidebar.png",
        "/static/ca-desk-logo-login.png",
        "/static/ca-desk-logo-admin.png",
        "/static/ai-assistant-icon.png",
        "/static/user-avatar-base.png",
    ):
        response = client.get(path)
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("image/png")


def test_runtime_auth_pages_use_official_logo():
    client.cookies.clear()
    saved = _real_auth_dependencies()
    try:
        staff_login = client.get("/")
        registration = client.get("/register")
        admin_login = client.get("/admin")
        assert "/static/ca-desk-logo-login.png" in staff_login.text
        assert "/static/ca-desk-logo-login.png" in registration.text
        assert "/static/ca-desk-logo-login.png" in admin_login.text
    finally:
        _restore_auth_dependencies(saved)


def test_runtime_registration_back_button():
    response = client.get("/register")

    assert response.status_code == 200
    assert 'class="back" href="/"' in response.text
    assert 'class="back-arrow"' in response.text
    assert "Back to Sign In" in response.text
    assert "background:#E8F5EF" in response.text


def test_platform_admin_logo_header_styles(monkeypatch):
    async def authenticated(request, response):
        return PlatformAdmin(
            auth_user_id="admin-1",
            name="Platform Admin",
            email="admin@example.com",
            status="active",
        )

    monkeypatch.setattr(
        api_module,
        "get_current_platform_admin",
        authenticated,
    )
    response = client.get("/admin")

    assert response.status_code == 200
    assert 'class="admin-logo"' in response.text
    assert "object-fit:contain" in response.text
    assert "object-position:left center" in response.text
    assert "height:52px" in response.text


def test_expired_session_refresh(monkeypatch):
    saved = _real_auth_dependencies()
    try:
        def get_user(token):
            if token == "expired-access":
                raise AuthError("Session expired.", 401)
            return {"id": "user-1", "email": "ca@example.com"}

        monkeypatch.setattr(auth, "get_user", get_user)
        monkeypatch.setattr(auth, "refresh_session", lambda token: _session())
        monkeypatch.setattr(auth, "get_staff", lambda user_id: _staff())
        monkeypatch.setattr(
            api_module.document_service,
            "client_access",
            lambda client_id, firm_id=None: "belongs",
        )
        monkeypatch.setattr(
            api_module.document_service,
            "list_documents",
            lambda client_id, firm_id=None: [],
        )
        client.cookies.set("ca_access", "expired-access")
        client.cookies.set("ca_refresh", "refresh-token")
        response = client.get("/api/documents?client_id=C0001")
        assert response.status_code == 200
        assert "ca_access" in response.headers.get("set-cookie", "")
    finally:
        client.cookies.clear()
        _restore_auth_dependencies(saved)


def test_inactive_ca_account(monkeypatch):
    monkeypatch.setattr(auth, "login", lambda email, password: _session())
    monkeypatch.setattr(
        auth,
        "get_staff",
        lambda user_id: _staff(status="inactive"),
    )
    monkeypatch.setattr(
        auth,
        "logout",
        lambda token, refresh_token=None: None,
    )

    response = client.post(
        "/api/auth/login",
        json={"email": "ca@example.com", "password": "password"},
    )

    assert response.status_code == 403
    assert "inactive" in response.json()["detail"].lower()


@pytest.mark.parametrize("role", ["Firm Admin", "CA", "CA Staff"])
def test_staff_roles_login(monkeypatch, role):
    monkeypatch.setattr(auth, "login", lambda email, password: _session())
    monkeypatch.setattr(auth, "get_staff", lambda user_id: _staff(role=role))

    response = client.post(
        "/api/auth/login",
        json={"email": "ca@example.com", "password": "password"},
    )

    assert response.status_code == 200
    assert response.json()["role"] == role


def test_cross_firm_client_rejected(monkeypatch):
    saved = _real_auth_dependencies()
    try:
        monkeypatch.setattr(auth, "get_user", lambda token: {"id": "user-1"})
        monkeypatch.setattr(auth, "get_staff", lambda user_id: _staff())
        monkeypatch.setattr(
            api_module.document_service,
            "client_access",
            lambda client_id, firm_id=None: "cross_firm",
        )
        client.cookies.set("ca_access", "access-token")
        response = client.get("/api/documents?client_id=C0003")
        assert response.status_code == 403
    finally:
        client.cookies.clear()
        _restore_auth_dependencies(saved)


def test_cross_firm_document_download_rejected(monkeypatch):
    saved = _real_auth_dependencies()
    try:
        monkeypatch.setattr(auth, "get_user", lambda token: {"id": "user-1"})
        monkeypatch.setattr(auth, "get_staff", lambda user_id: _staff())
        monkeypatch.setattr(
            api_module.document_service,
            "get_document",
            lambda document_id, firm_id=None: {
                "id": document_id,
                "firm_id": "F002",
                "storage_path": "F002/C0003/ITR/file.pdf",
            },
        )
        client.cookies.set("ca_access", "access-token")
        response = client.get("/api/documents/doc-1/download")
        assert response.status_code == 404
    finally:
        client.cookies.clear()
        _restore_auth_dependencies(saved)


def test_public_registration_request_cannot_view_requests():
    saved = _real_auth_dependencies()
    try:
        client.cookies.clear()
        response = client.get("/api/admin/registration-requests")
        assert response.status_code == 401
    finally:
        _restore_auth_dependencies(saved)
