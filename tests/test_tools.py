import json
from app import document_service
from app.tools import example_tool
from app.tools.example_tool import (
    get_payment_status,
    get_calendar_events,
    lookup_document,
    check_missing_documents,
)


from app.tools.example_tool import (
    lookup_client,
    search_records,
    send_message,
)


def test_lookup_existing_client():
    result = json.loads(
        lookup_client.invoke({
            "client_id": "C0001",
            "firm_id": "F001",
        })
    )

    assert "client" in result
    assert result["client"]["client_id"] == "C0001"
    assert result["client"]["firm_id"] == "F001"
    assert isinstance(result["filing_requirements"], list)
    assert isinstance(result["documents"], list)


def test_lookup_nonexistent_client():
    result = json.loads(
        lookup_client.invoke({
            "client_id": "INVALID",
            "firm_id": "F001",
        })
    )

    assert result["error"] == "Client not found"


def test_lookup_prevents_cross_firm_access():
    result = json.loads(
        lookup_client.invoke({
            "client_id": "C0001",
            "firm_id": "F002",
        })
    )

    assert result["error"] == "Client not found"


def test_lookup_empty_client_id():
    result = json.loads(
        lookup_client.invoke({
            "client_id": " ",
            "firm_id": "F001",
        })
    )

    assert "error" in result


def test_search_client_by_city():
    results = json.loads(
        search_records.invoke({
            "query": "Hyderabad",
            "firm_id": "F001",
        })
    )

    assert results
    assert all(
        item["client"]["firm_id"] == "F001"
        for item in results
    )
    assert any(
        item["client"]["city"] == "Hyderabad"
        for item in results
    )


def test_search_by_document_status():
    results = json.loads(
        search_records.invoke({
            "query": "pending",
            "firm_id": "F001",
        })
    )

    assert results
    assert all(
        item["client"]["firm_id"] == "F001"
        for item in results
    )


def test_search_empty_query():
    result = search_records.invoke({
        "query": " ",
        "firm_id": "F001",
    })

    assert result == "[]"


def test_search_prevents_cross_firm_access():
    results = json.loads(
        search_records.invoke({
            "query": "Hyderabad",
            "firm_id": "F002",
        })
    )

    assert all(
        item["client"]["firm_id"] == "F002"
        for item in results
    )


def test_send_message_is_demo_only():
    result = send_message.invoke({
        "to": "Ravi",
        "text": "hello",
    })

    assert "(demo)" in result
def test_get_payment_status():
    result = json.loads(
        get_payment_status.invoke({
            "client_id": "C0001",
            "firm_id": "F001",
        })
    )

    assert "payments" in result
    assert result["client_id"] == "C0001"


def test_payment_status_prevents_cross_firm_access():
    result = json.loads(
        get_payment_status.invoke({
            "client_id": "C0001",
            "firm_id": "F002",
        })
    )

    assert result["error"] == "Client not found"


def test_get_calendar_events():
    results = json.loads(
        get_calendar_events.invoke({
            "firm_id": "F001",
        })
    )

    assert isinstance(results, list)
    assert results
    assert all(
        event["client_id"].startswith("C")
        for event in results
    )


def test_calendar_prevents_cross_firm_access():
    results = json.loads(
        get_calendar_events.invoke({
            "firm_id": "F002",
            "client_id": "C0001",
        })
    )

    assert results == []


def test_lookup_document():
    result = json.loads(
        lookup_document.invoke({
            "client_id": "C0001",
            "firm_id": "F001",
        })
    )

    assert isinstance(result["synthetic_documents"], list)
    assert all(
        document["client_id"] == "C0001"
        for document in result["synthetic_documents"]
    )
    assert isinstance(result["uploaded_documents"], list)


def test_lookup_document_prevents_cross_firm_access():
    result = json.loads(
        lookup_document.invoke({
            "client_id": "C0001",
            "firm_id": "F002",
        })
    )

    assert result["error"] == "Client not found"


def test_check_missing_documents():
    results = json.loads(
        check_missing_documents.invoke({
            "client_id": "C0001",
            "firm_id": "F001",
        })
    )

    assert isinstance(results, list)
    assert all(
        item["client_id"] == "C0001"
        for item in results
    )


def test_missing_documents_prevents_cross_firm_access():
    result = json.loads(
        check_missing_documents.invoke({
            "client_id": "C0001",
            "firm_id": "F002",
        })
    )

    assert result["error"] == "Client not found"


def test_lookup_document_merges_synthetic_and_uploaded(monkeypatch):
    monkeypatch.setattr(
        example_tool.document_service,
        "list_documents",
        lambda client_id: [
            {
                "id": "upload-1",
                "firm_id": "F001",
                "client_id": client_id,
                "original_filename": "form16.pdf",
                "category": "ITR",
                "content_type": "application/pdf",
                "size_bytes": 123,
                "uploaded_at": "2026-12-31T00:00:00Z",
                "storage_path": "F001/C0001/ITR/private.pdf",
            }
        ],
    )

    result = json.loads(
        lookup_document.invoke({
            "client_id": "C0001",
            "firm_id": "F001",
        })
    )

    assert result["synthetic_documents"]
    assert result["source_summary"]["synthetic_records"] > 0
    assert result["uploaded_documents"][0]["id"] == "upload-1"
    assert result["uploaded_documents"][0]["status"] == "pending_review"
    assert result["uploaded_documents"][0]["status_label"] == "Pending review"
    assert "storage_path" not in result["uploaded_documents"][0]
    assert "private.pdf" not in json.dumps(result)


def test_supabase_list_query_is_configured_firm_scoped(monkeypatch):
    captured = {}

    monkeypatch.setattr(document_service, "configured_firm_id", lambda: "F002")
    monkeypatch.setattr(
        document_service,
        "_rest_configuration",
        lambda: ("https://supabase.example", "server-key"),
    )

    class Response:
        def raise_for_status(self):
            return None

        def json(self):
            return []

    def get(url, headers, timeout):
        captured["url"] = url
        return Response()

    monkeypatch.setattr(document_service.httpx, "get", get)

    assert document_service.list_documents("C0003") == []
    assert "firm_id=eq.F002" in captured["url"]
    assert "client_id=eq.C0003" in captured["url"]


def test_supabase_download_query_is_configured_firm_scoped(monkeypatch):
    captured = {}

    monkeypatch.setattr(document_service, "configured_firm_id", lambda: "F002")
    monkeypatch.setattr(
        document_service,
        "_rest_configuration",
        lambda: ("https://supabase.example", "server-key"),
    )

    class Response:
        def raise_for_status(self):
            return None

        def json(self):
            return []

    def get(url, headers, timeout):
        captured["url"] = url
        return Response()

    monkeypatch.setattr(document_service.httpx, "get", get)

    assert document_service.get_document("doc-1") is None
    assert "id=eq.doc-1" in captured["url"]
    assert "firm_id=eq.F002" in captured["url"]