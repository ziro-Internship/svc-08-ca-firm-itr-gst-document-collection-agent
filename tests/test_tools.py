import json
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
    results = json.loads(
        lookup_document.invoke({
            "client_id": "C0001",
            "firm_id": "F001",
        })
    )

    assert isinstance(results, list)
    assert all(
        document["client_id"] == "C0001"
        for document in results
    )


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