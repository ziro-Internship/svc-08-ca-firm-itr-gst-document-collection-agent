import importlib

from fastapi.testclient import TestClient

from app.graph import build_graph
from app.llm import OfflineLLM

# Import the API module and replace its real model with OfflineLLM.
api_module = importlib.import_module("app.api")
api_module.graph = build_graph(OfflineLLM())

client = TestClient(api_module.app)


def test_health():
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"ok": True}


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