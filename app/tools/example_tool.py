"""Read-only database lookup and search tools for the CA Agent."""

import json
from pathlib import Path
from typing import Any

from langchain_core.tools import tool

DATA_DIR = Path(__file__).resolve().parents[2] / "data"


def _load_records(filename: str) -> list[dict[str, Any]]:
    """Load a JSON dataset safely."""
    file_path = DATA_DIR / filename

    if not file_path.exists():
        return []

    try:
        data = json.loads(file_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        raise RuntimeError(
            f"Unable to load dataset: {filename}"
        ) from exc

    if not isinstance(data, list):
        raise RuntimeError(f"Invalid dataset format: {filename}")

    return data


@tool
def lookup_client(client_id: str, firm_id: str) -> str:
    """Find a client belonging to a firm and retrieve their filing requirements and documents."""
    client_id = client_id.strip()
    firm_id = firm_id.strip()

    if not client_id or not firm_id:
        return json.dumps({"error": "client_id and firm_id are required"})

    clients = _load_records("clients.json")
    requirements = _load_records("filing_requirements.json")
    documents = _load_records("documents.json")

    client = next(
        (
            record for record in clients
            if record.get("client_id") == client_id
            and record.get("firm_id") == firm_id
        ),
        None,
    )

    if client is None:
        return json.dumps({"error": "Client not found"})

    client_requirements = [
        record for record in requirements
        if record.get("client_id") == client_id
    ]

    client_documents = [
        record for record in documents
        if record.get("client_id") == client_id
    ]

    result = {
        "client": client,
        "filing_requirements": client_requirements,
        "documents": client_documents,
    }

    return json.dumps(result, ensure_ascii=False)


@tool
def search_records(query: str, firm_id: str) -> str:
    """Search clients by name, city, filing type, document name or status within a firm."""
    query = query.strip().lower()
    firm_id = firm_id.strip()

    if not query or not firm_id:
        return "[]"

    clients = _load_records("clients.json")
    requirements = _load_records("filing_requirements.json")
    documents = _load_records("documents.json")

    firm_clients = [
        client for client in clients
        if client.get("firm_id") == firm_id
    ]

    results = []

    for client in firm_clients:
        client_id = client.get("client_id")

        client_requirements = [
            record for record in requirements
            if record.get("client_id") == client_id
        ]

        client_documents = [
            record for record in documents
            if record.get("client_id") == client_id
        ]

        searchable_values = [
            client.get("name", ""),
            client.get("city", ""),
            client.get("client_type", ""),
        ]

        for record in client_requirements + client_documents:
            searchable_values.extend(
                str(value) for value in record.values()
                if value is not None
            )

        if any(query in str(value).lower() for value in searchable_values):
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
    """Send a message to a person. Needs human approval before it runs."""
    # Real messaging integration will be added in a later phase.
    return f"(demo) message to {to}: {text}"