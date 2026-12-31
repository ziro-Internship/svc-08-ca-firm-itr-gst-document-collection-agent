"""Database lookup, messaging, payment, calendar and document tools."""

import json
from pathlib import Path
from typing import Any

from langchain_core.tools import tool

from app import document_service

DATA_DIR = Path(__file__).resolve().parents[2] / "data"


def _load_records(filename: str) -> list[dict[str, Any]]:
    """Load a JSON dataset safely."""
    file_path = DATA_DIR / filename

    if not file_path.exists():
        return []

    try:
        data = json.loads(file_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        raise RuntimeError(f"Unable to load dataset: {filename}") from exc

    if not isinstance(data, list):
        raise RuntimeError(f"Invalid dataset format: {filename}")

    return data


def _find_client(client_id: str, firm_id: str):
    """Find a client within the specified firm."""
    return next(
        (
            client for client in _load_records("clients.json")
            if client.get("client_id") == client_id
            and client.get("firm_id") == firm_id
        ),
        None,
    )


@tool
def lookup_client(client_id: str, firm_id: str) -> str:
    """Find a client and retrieve their filing requirements and documents."""
    client_id = client_id.strip()
    firm_id = firm_id.strip()

    if not client_id or not firm_id:
        return json.dumps({"error": "client_id and firm_id are required"})

    client = _find_client(client_id, firm_id)

    if client is None:
        return json.dumps({"error": "Client not found"})

    requirements = [
        record for record in _load_records("filing_requirements.json")
        if record.get("client_id") == client_id
    ]

    documents = [
        record for record in _load_records("documents.json")
        if record.get("client_id") == client_id
    ]

    return json.dumps({
        "client": client,
        "filing_requirements": requirements,
        "documents": documents,
    }, ensure_ascii=False)


@tool
def search_records(query: str, firm_id: str) -> str:
    """Search clients by name, city, filing type, document or status."""
    query = query.strip().lower()
    firm_id = firm_id.strip()

    if not query or not firm_id:
        return "[]"

    requirements = _load_records("filing_requirements.json")
    documents = _load_records("documents.json")
    results = []

    for client in _load_records("clients.json"):
        if client.get("firm_id") != firm_id:
            continue

        client_id = client.get("client_id")

        client_requirements = [
            item for item in requirements
            if item.get("client_id") == client_id
        ]

        client_documents = [
            item for item in documents
            if item.get("client_id") == client_id
        ]

        searchable = [client.get("name", ""), client.get("city", ""),
                      client.get("client_type", "")]

        for record in client_requirements + client_documents:
            searchable.extend(str(value) for value in record.values())

        if any(query in str(value).lower() for value in searchable):
            results.append({
                "client": client,
                "filing_requirements": client_requirements,
                "documents": client_documents,
            })

        if len(results) >= 10:
            break

    return json.dumps(results, ensure_ascii=False)


@tool
def send_message(to: str, text: str) -> str:
    """Send a demo message. Human approval is required before execution."""
    return f"(demo) message to {to}: {text}"


@tool
def get_payment_status(client_id: str, firm_id: str) -> str:
    """Retrieve a client's payment records within their firm."""
    if not client_id.strip() or not firm_id.strip():
        return json.dumps({"error": "client_id and firm_id are required"})

    client = _find_client(client_id.strip(), firm_id.strip())

    if client is None:
        return json.dumps({"error": "Client not found"})

    payments = [
        payment for payment in _load_records("payments.json")
        if payment.get("client_id") == client_id.strip()
    ]

    return json.dumps({
        "client_id": client_id,
        "payments": payments,
    }, ensure_ascii=False)


@tool
def get_calendar_events(firm_id: str, client_id: str = "") -> str:
    """Retrieve scheduled client follow-ups within a firm."""
    firm_id = firm_id.strip()

    if not firm_id:
        return "[]"

    firm_clients = {
        client["client_id"]
        for client in _load_records("clients.json")
        if client.get("firm_id") == firm_id
    }

    if client_id:
        if client_id not in firm_clients:
            return "[]"
        firm_clients = {client_id}

    events = [
        followup for followup in _load_records("followups.json")
        if followup.get("client_id") in firm_clients
    ]

    return json.dumps(events, ensure_ascii=False)


@tool
def lookup_document(client_id: str, firm_id: str) -> str:
    """Retrieve synthetic and uploaded documents for a client."""
    client = _find_client(client_id.strip(), firm_id.strip())

    if client is None:
        return json.dumps({"error": "Client not found"})

    synthetic_documents = [
        document for document in _load_records("documents.json")
        if document.get("client_id") == client_id.strip()
    ]

    try:
        uploaded_documents = document_service.list_documents(client_id.strip())
    except document_service.DocumentServiceError:
        uploaded_documents = []
        uploaded_error = (
            "Uploaded document metadata is currently unavailable."
        )
    else:
        uploaded_error = None

    safe_uploaded_documents = [
        {
            "id": document.get("id"),
            "original_filename": document.get("original_filename"),
            "category": document.get("category"),
            "content_type": document.get("content_type"),
            "size_bytes": document.get("size_bytes"),
            "uploaded_at": document.get("uploaded_at"),
            "source": "uploaded",
            "status": "pending_review",
            "status_label": "Pending review",
        }
        for document in uploaded_documents
    ]

    response = {
        "synthetic_documents": synthetic_documents,
        "uploaded_documents": safe_uploaded_documents,
        "source_summary": {
            "synthetic_records": len(synthetic_documents),
            "uploaded_documents": len(safe_uploaded_documents),
        },
    }
    if uploaded_error:
        response["uploaded_document_error"] = uploaded_error

    return json.dumps(response, ensure_ascii=False)


@tool
def check_missing_documents(client_id: str, firm_id: str) -> str:
    """Find filing requirements for which the client has not submitted a document."""
    client = _find_client(client_id.strip(), firm_id.strip())

    if client is None:
        return json.dumps({"error": "Client not found"})

    requirements = [
        requirement
        for requirement in _load_records("filing_requirements.json")
        if requirement.get("client_id") == client_id.strip()
    ]

    documents = [
        document
        for document in _load_records("documents.json")
        if document.get("client_id") == client_id.strip()
    ]

    submitted_requirement_ids = {
        document.get("requirement_id")
        for document in documents
    }

    missing = [
        requirement for requirement in requirements
        if requirement.get("requirement_id") not in submitted_requirement_ids
    ]

    return json.dumps(missing, ensure_ascii=False)
