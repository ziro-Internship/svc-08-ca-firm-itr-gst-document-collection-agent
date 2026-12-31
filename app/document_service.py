"""Supabase metadata persistence and firm-scoped client checks."""

import json
import os
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

from app.client_config import configured_firm_id

DATA_DIR = Path(__file__).resolve().parents[1] / "data"


class DocumentServiceError(RuntimeError):
    """Raised when document metadata cannot be read or persisted."""


def _rest_configuration() -> tuple[str, str]:
    url = os.getenv("SUPABASE_URL", "").strip().rstrip("/")
    key = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "").strip()
    if not url or not key:
        raise DocumentServiceError(
            "Supabase metadata configuration is incomplete."
        )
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


def client_access(client_id: str, firm_id: str | None = None) -> str:
    """Return belongs, cross_firm or unknown for the configured firm."""

    client_id = client_id.strip()
    if not client_id:
        return "unknown"

    try:
        clients = json.loads(
            (DATA_DIR / "clients.json").read_text(encoding="utf-8")
        )
    except (json.JSONDecodeError, OSError) as exc:
        raise DocumentServiceError("Unable to load client records.") from exc

    if not isinstance(clients, list):
        raise DocumentServiceError("Invalid client records.")

    firm_id = firm_id or configured_firm_id()
    matching = [
        client for client in clients
        if client.get("client_id") == client_id
    ]
    if not matching:
        return "unknown"
    if any(client.get("firm_id") == firm_id for client in matching):
        return "belongs"
    return "cross_firm"


def insert_document(record: dict[str, Any]) -> dict[str, Any]:
    """Insert one uploaded_documents row and return it."""

    url, key = _rest_configuration()
    endpoint = f"{url}/rest/v1/uploaded_documents"
    try:
        response = httpx.post(
            endpoint,
            headers=_headers(key, "return=representation"),
            json=record,
            timeout=20,
        )
        response.raise_for_status()
        rows = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise DocumentServiceError(
            "Unable to persist uploaded document metadata."
        ) from exc

    if not isinstance(rows, list) or not rows:
        raise DocumentServiceError(
            "Supabase did not return inserted document metadata."
        )
    return rows[0]


def list_documents(
    client_id: str,
    firm_id: str | None = None,
) -> list[dict[str, Any]]:
    """List documents for the configured firm and client."""

    url, key = _rest_configuration()
    firm_id = firm_id or configured_firm_id()
    query = (
        f"firm_id=eq.{quote(firm_id, safe='')}"
        f"&client_id=eq.{quote(client_id, safe='')}"
        "&order=uploaded_at.desc"
    )
    endpoint = f"{url}/rest/v1/uploaded_documents?{query}"
    try:
        response = httpx.get(
            endpoint,
            headers=_headers(key),
            timeout=20,
        )
        response.raise_for_status()
        rows = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise DocumentServiceError(
            "Unable to list uploaded document metadata."
        ) from exc

    if not isinstance(rows, list):
        raise DocumentServiceError("Invalid document metadata response.")
    return rows


def get_document(
    document_id: str,
    firm_id: str | None = None,
) -> dict[str, Any] | None:
    """Return one document row within the configured firm."""

    url, key = _rest_configuration()
    firm_id = firm_id or configured_firm_id()
    query = (
        f"id=eq.{quote(document_id, safe='')}"
        f"&firm_id=eq.{quote(firm_id, safe='')}"
    )
    endpoint = f"{url}/rest/v1/uploaded_documents?{query}"
    try:
        response = httpx.get(
            endpoint,
            headers=_headers(key),
            timeout=20,
        )
        response.raise_for_status()
        rows = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise DocumentServiceError(
            "Unable to retrieve uploaded document metadata."
        ) from exc

    if not isinstance(rows, list):
        raise DocumentServiceError("Invalid document metadata response.")
    return rows[0] if rows else None
