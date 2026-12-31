import importlib

from fastapi.testclient import TestClient

from app.graph import build_graph
from app.llm import OfflineLLM

# Use OfflineLLM to keep API tests independent of external model services.
api_module = importlib.import_module("app.api")
api_module.graph = build_graph(OfflineLLM())

staff = api_module.Staff(
    auth_user_id="user-1",
    name="Test CA",
    email="ca@example.com",
    firm_id="F001",
    role="CA",
    status="active",
)
api_module.app.dependency_overrides[api_module.get_current_staff] = lambda: staff
api_module.app.dependency_overrides[api_module.require_csrf] = lambda: None

client = TestClient(api_module.app)


def test_health():
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"ok": True}


def test_dashboard_has_no_notification_bell():
    response = client.get("/")

    assert response.status_code == 200
    assert "notification-button" not in response.text
    assert "notification-badge" not in response.text


def test_chat_and_approve():
    response = client.post(
        "/chat",
        json={
            "thread_id": "api1",
            "message": "send Asha: meeting at 5",
        },
    )

    assert response.status_code == 200
    result = response.json()
    assert result["pending_action"]["name"] == "send_message"

    response = client.post(
        "/approve",
        json={
            "thread_id": "api1",
            "approve": True,
        },
    )

    assert response.status_code == 200
    result = response.json()

    assert "(demo) message to Asha" in result["reply"]
    assert result["pending_action"] is None


def test_chat_returns_structured_response():
    response = client.post(
        "/chat",
        json={
            "thread_id": "structured1",
            "message": "hello",
        },
    )

    assert response.status_code == 200
    result = response.json()

    assert result["status"] == "success"
    assert "message" in result
    assert "data" in result
    assert result["requires_approval"] is False


def test_pending_action_returns_structured_response():
    response = client.post(
        "/chat",
        json={
            "thread_id": "structured2",
            "message": "send Asha: Please submit your Form 16",
        },
    )

    assert response.status_code == 200
    result = response.json()

    assert result["status"] == "pending"
    assert result["requires_approval"] is True
    assert result["pending_action"]["name"] == "send_message"


# Day 13: Edge-case tests

def test_chat_rejects_empty_message():
    response = client.post(
        "/chat",
        json={
            "thread_id": "empty-message",
            "message": "",
        },
    )

    assert response.status_code == 422


def test_chat_rejects_missing_thread_id():
    response = client.post(
        "/chat",
        json={"message": "hello"},
    )

    assert response.status_code == 422


def test_chat_rejects_missing_message():
    response = client.post(
        "/chat",
        json={"thread_id": "missing-message"},
    )

    assert response.status_code == 422


def test_chat_rejects_missing_request_body():
    response = client.post("/chat")

    assert response.status_code == 422


def test_approve_rejects_missing_thread_id():
    response = client.post(
        "/approve",
        json={"approve": True},
    )

    assert response.status_code == 422


def test_approve_rejects_missing_approval_value():
    response = client.post(
        "/approve",
        json={"thread_id": "missing-approval"},
    )

    assert response.status_code == 422


def test_approve_rejects_invalid_approval_value():
    response = client.post(
        "/approve",
        json={
            "thread_id": "invalid-approval",
            "approve": "not-a-boolean",
        },
    )

    assert response.status_code == 422


def test_rejected_action_is_not_executed():
    response = client.post(
        "/chat",
        json={
            "thread_id": "reject-api-1",
            "message": "send Ravi: your order is ready",
        },
    )

    assert response.status_code == 200
    assert response.json()["requires_approval"] is True

    response = client.post(
        "/approve",
        json={
            "thread_id": "reject-api-1",
            "approve": False,
        },
    )

    assert response.status_code == 200
    result = response.json()

    assert result["pending_action"] is None
    assert result["requires_approval"] is False
    assert "rejected" in result["reply"].lower()

    state = api_module.graph.get_state(
        {"configurable": {"thread_id": "F001:reject-api-1"}}
    )

    assert state.values.get("pending_action") is None
    assert state.values.get("approved") is False
