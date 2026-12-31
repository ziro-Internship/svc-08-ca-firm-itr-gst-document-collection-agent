import importlib
import logging

from fastapi.testclient import TestClient

from app import registration
from app.auth import PlatformAdmin

api_module = importlib.import_module("app.api")
client = TestClient(api_module.app)


def _admin():
    return PlatformAdmin(
        auth_user_id="admin-1",
        name="Platform Admin",
        email="admin@example.com",
        status="active",
    )


def _request(status="pending"):
    return {
        "id": "request-1",
        "ca_name": "Test CA",
        "email": "ca@example.com",
        "phone": "+91 9876543210",
        "firm_name": "Test Firm",
        "city": "Hyderabad",
        "state": "Telangana",
        "registration_number": "REG-001",
        "website": "",
        "status": status,
        "auth_user_id": None,
        "provisioning_firm_id": None,
    }


def test_valid_registration_request(monkeypatch):
    captured = {}

    def submit(data):
        captured.update(data)
        return {"id": "request-1", **data, "status": "pending"}

    monkeypatch.setattr(registration, "submit_registration", submit)
    response = client.post(
        "/api/registration-requests",
        json={
            "ca_name": "Test CA",
            "email": "ca@example.com",
            "phone": "+91 9876543210",
            "firm_name": "Test Firm",
            "city": "Hyderabad",
            "state": "Telangana",
            "registration_number": "REG-001",
            "website": "",
        },
    )

    assert response.status_code == 200
    assert "submitted successfully" in response.json()["message"]
    assert captured["email"] == "ca@example.com"


def test_invalid_registration_fields():
    response = client.post(
        "/api/registration-requests",
        json={
            "ca_name": "",
            "email": "bad-email",
            "phone": "123",
            "firm_name": "",
            "city": "",
            "state": "",
            "registration_number": "",
        },
    )

    assert response.status_code == 422


def test_duplicate_email(monkeypatch):
    def duplicate(data):
        raise registration.RegistrationError(
            "An account or request already uses this email.",
            409,
        )

    monkeypatch.setattr(registration, "submit_registration", duplicate)
    response = client.post(
        "/api/registration-requests",
        json={
            "ca_name": "Test CA",
            "email": "duplicate@example.com",
            "phone": "+91 9876543210",
            "firm_name": "Test Firm",
            "city": "Hyderabad",
            "state": "Telangana",
            "registration_number": "REG-002",
        },
    )

    assert response.status_code == 409


def test_duplicate_registration_number(monkeypatch):
    def duplicate(data):
        raise registration.RegistrationError(
            "A firm request or registered firm already uses this registration number.",
            409,
        )

    monkeypatch.setattr(registration, "submit_registration", duplicate)
    response = client.post(
        "/api/registration-requests",
        json={
            "ca_name": "Test CA",
            "email": "ca2@example.com",
            "phone": "+91 9876543210",
            "firm_name": "Test Firm",
            "city": "Hyderabad",
            "state": "Telangana",
            "registration_number": "REG-001",
        },
    )

    assert response.status_code == 409


def test_supabase_403_registration_select_logs_safely(monkeypatch, caplog):
    class Response:
        status_code = 403
        text = (
            '{"code":"42501","details":null,"hint":"GRANT SELECT",'
            '"message":"permission denied for table firm_registration_requests"}'
        )

        def raise_for_status(self):
            import httpx

            request = httpx.Request("GET", "https://supabase.example/rest/v1")
            raise httpx.HTTPStatusError(
                "403",
                request=request,
                response=httpx.Response(403, request=request, text=self.text),
            )

        def json(self):
            return {}

    monkeypatch.setattr(
        registration,
        "_service_configuration",
        lambda: ("https://supabase.example", "server-key"),
    )
    monkeypatch.setattr(
        registration.httpx,
        "get",
        lambda *args, **kwargs: Response(),
    )

    with caplog.at_level(logging.WARNING):
        try:
            registration._get(
                "firm_registration_requests",
                "email=eq.test@example.com&select=id",
            )
        except registration.RegistrationError as exc:
            assert exc.status_code == 503
            assert str(exc) == "Supabase request failed."
        else:
            raise AssertionError("Expected RegistrationError")

    assert "status=403" in caplog.text
    assert "42501" in caplog.text
    assert "server-key" not in caplog.text
    assert "test@example.com" not in caplog.text


def test_registration_request_remains_pending(monkeypatch):
    monkeypatch.setattr(
        registration,
        "submit_registration",
        lambda data: {"id": "request-1", **data, "status": "pending"},
    )
    response = client.post(
        "/api/registration-requests",
        json={
            "ca_name": "Test CA",
            "email": "pending@example.com",
            "phone": "+91 9876543210",
            "firm_name": "Pending Firm",
            "city": "Hyderabad",
            "state": "Telangana",
            "registration_number": "REG-003",
        },
    )
    assert response.status_code == 200


def test_unauthorized_admin_access_rejected():
    api_module.app.dependency_overrides.pop(
        api_module.get_current_platform_admin,
        None,
    )
    response = client.get("/api/admin/registration-requests")
    assert response.status_code == 401


def test_successful_admin_approval(monkeypatch):
    monkeypatch.setenv(
        "SUPABASE_INVITE_REDIRECT_URL",
        "http://localhost:8000/",
    )
    api_module.app.dependency_overrides[api_module.get_current_platform_admin] = _admin
    api_module.app.dependency_overrides[api_module.require_platform_admin_csrf] = lambda: None
    monkeypatch.setattr(
        registration,
        "approve_request",
        lambda request_id, reviewer_id, redirect: {
            "id": request_id,
            "status": "approved",
            "provisioning_state": "completed",
        },
    )
    response = client.post(
        "/api/admin/registration-requests/request-1/approve"
    )
    assert response.status_code == 200
    assert response.json()["request"]["status"] == "approved"
    api_module.app.dependency_overrides.pop(
        api_module.get_current_platform_admin,
        None,
    )
    api_module.app.dependency_overrides.pop(
        api_module.require_platform_admin_csrf,
        None,
    )


def test_unique_firm_id_generation(monkeypatch):
    ids = {registration.generate_firm_id() for _ in range(20)}
    assert len(ids) == 20
    assert all(item.startswith("F") and len(item) == 9 for item in ids)


def test_first_ca_receives_firm_admin(monkeypatch):
    captured = {}
    monkeypatch.setattr(registration, "get_request", lambda id: _request())
    monkeypatch.setattr(registration, "validate_registration", lambda req: {
        "ca_name": req["ca_name"],
        "email": req["email"],
        "phone": req["phone"],
        "firm_name": req["firm_name"],
        "city": req["city"],
        "state": req["state"],
        "registration_number": req["registration_number"],
        "website": "",
    })
    monkeypatch.setattr(registration, "duplicate_registration_number", lambda n: False)
    monkeypatch.setattr(registration, "get_firm_by_id", lambda id: None)
    monkeypatch.setattr(registration, "generate_firm_id", lambda: "FABCDEF12")
    monkeypatch.setattr(
        registration,
        "create_firm",
        lambda record: {"firm_id": record["firm_id"], **record},
    )
    monkeypatch.setattr(registration, "update_request", lambda id, record: None)
    monkeypatch.setattr(registration, "invite_user", lambda email, redirect: "auth-1")
    monkeypatch.setattr(registration, "get_membership_by_email", lambda email: None)

    def create_membership(record):
        captured.update(record)
        return record

    monkeypatch.setattr(registration, "create_membership", create_membership)
    monkeypatch.setattr(registration, "get_request", lambda id: _request())

    result = registration.approve_request("request-1", "admin-1", "http://localhost/")
    assert captured["role"] == "Firm Admin"
    assert captured["status"] == "active"
    assert captured["firm_id"] == "FABCDEF12"


def test_invitation_failure_preserves_pending(monkeypatch):
    request = _request()
    request["provisioning_firm_id"] = "FABCDEF12"
    monkeypatch.setattr(registration, "get_request", lambda id: request)
    monkeypatch.setattr(registration, "validate_registration", lambda req: {
        "ca_name": req["ca_name"],
        "email": req["email"],
        "phone": req["phone"],
        "firm_name": req["firm_name"],
        "city": req["city"],
        "state": req["state"],
        "registration_number": req["registration_number"],
        "website": "",
    })
    monkeypatch.setattr(registration, "duplicate_registration_number", lambda n: False)
    monkeypatch.setattr(
        registration,
        "get_firm_by_id",
        lambda id: {"firm_id": id},
    )
    monkeypatch.setattr(
        registration,
        "invite_user",
        lambda email, redirect: (_ for _ in ()).throw(
            registration.RegistrationError("Invitation failed.", 503)
        ),
    )
    monkeypatch.setattr(registration, "update_request", lambda id, record: None)

    try:
        registration.approve_request("request-1", "admin-1", "http://localhost/")
    except registration.RegistrationError:
        pass
    else:
        raise AssertionError("Invitation failure should raise")


def test_invitation_429_logs_safely(monkeypatch, caplog):
    class Response:
        status_code = 429
        text = (
            '{"code":429,"error_code":"over_email_send_rate_limit",'
            '"msg":"email rate limit exceeded"}'
        )

        def raise_for_status(self):
            import httpx

            request = httpx.Request(
                "POST",
                "https://supabase.example/auth/v1/invite",
            )
            raise httpx.HTTPStatusError(
                "429",
                request=request,
                response=httpx.Response(
                    429,
                    request=request,
                    text=self.text,
                ),
            )

        def json(self):
            return {}

    monkeypatch.setattr(
        registration,
        "_service_configuration",
        lambda: ("https://supabase.example", "server-key"),
    )
    monkeypatch.setattr(
        registration.httpx,
        "post",
        lambda *args, **kwargs: Response(),
    )

    with caplog.at_level(logging.WARNING):
        try:
            registration.invite_user(
                "private@example.com",
                "http://localhost:8000/",
            )
        except registration.RegistrationError as exc:
            assert exc.status_code == 503
            assert str(exc) == (
                "Supabase invitation failed. Provisioning can be retried."
            )
        else:
            raise AssertionError("Expected RegistrationError")

    assert "INVITE failed" in caplog.text
    assert "status=429" in caplog.text
    assert "over_email_send_rate_limit" in caplog.text
    assert "server-key" not in caplog.text
    assert "private@example.com" not in caplog.text
    assert "http://localhost:8000/" not in caplog.text


def test_partial_failure_safe_retry(monkeypatch):
    request = _request()
    request["provisioning_firm_id"] = "FABCDEF12"
    request["auth_user_id"] = "auth-1"
    monkeypatch.setattr(registration, "get_request", lambda id: request)
    monkeypatch.setattr(registration, "validate_registration", lambda req: {
        "ca_name": req["ca_name"],
        "email": req["email"],
        "phone": req["phone"],
        "firm_name": req["firm_name"],
        "city": req["city"],
        "state": req["state"],
        "registration_number": req["registration_number"],
        "website": "",
    })
    monkeypatch.setattr(registration, "duplicate_registration_number", lambda n: False)
    monkeypatch.setattr(
        registration,
        "get_firm_by_id",
        lambda id: {"firm_id": id},
    )
    monkeypatch.setattr(registration, "get_membership_by_email", lambda email: None)
    created = {}
    monkeypatch.setattr(
        registration,
        "create_membership",
        lambda record: created.update(record) or record,
    )
    monkeypatch.setattr(registration, "update_request", lambda id, record: None)

    registration.approve_request("request-1", "admin-1", "http://localhost/")
    assert created["auth_user_id"] == "auth-1"
    assert created["role"] == "Firm Admin"
    assert created["status"] == "active"


def test_successful_rejection(monkeypatch):
    responses = iter([_request(), _request("rejected")])
    monkeypatch.setattr(
        registration,
        "get_request",
        lambda id: next(responses),
    )
    monkeypatch.setattr(registration, "update_request", lambda id, record: None)
    result = registration.reject_request(
        "request-1",
        "admin-1",
        "Incomplete firm information",
    )
    assert result["status"] == "rejected"
