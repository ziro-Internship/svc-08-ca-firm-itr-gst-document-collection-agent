"""Supabase Storage integration for persistent CA client documents."""

import os
import re
import uuid
from pathlib import Path
from urllib.parse import quote

import httpx
from dotenv import load_dotenv

load_dotenv()

MAX_FILE_SIZE = 10 * 1024 * 1024

ALLOWED_MIME_TYPES = {
    "application/pdf",
    "image/jpeg",
    "image/png",
}

EXTENSION_MIME_TYPES = {
    ".pdf": "application/pdf",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
}


class StorageError(RuntimeError):
    """Raised when a Supabase Storage operation fails."""


def _configuration() -> tuple[str, str, str]:
    """Return validated Supabase Storage configuration."""

    url = os.getenv("SUPABASE_URL", "").strip().rstrip("/")
    key = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "").strip()
    bucket = os.getenv("SUPABASE_STORAGE_BUCKET", "ca-documents").strip()

    if not url or not key or not bucket:
        raise StorageError("Supabase Storage configuration is incomplete.")

    return url, key, bucket


def _safe_filename(filename: str) -> str:
    """Sanitize an uploaded filename."""

    name = Path(filename).name
    name = re.sub(r"[^A-Za-z0-9._-]", "_", name)
    name = name.strip("._")

    if not name:
        raise StorageError("Invalid filename.")

    return name[:150]


def _safe_path_segment(value: str) -> str:
    """Validate a trusted path segment before using it in storage."""

    segment = value.strip()
    if (
        not segment
        or segment in {".", ".."}
        or not re.fullmatch(r"[A-Za-z0-9_-]+", segment)
    ):
        raise StorageError("Invalid storage path segment.")
    return segment


def _validate_file(filename: str, content: bytes, content_type: str) -> str:
    """Validate extension, declared MIME type and file signature."""

    if not content:
        raise StorageError("The uploaded file is empty.")

    if len(content) > MAX_FILE_SIZE:
        raise StorageError("File exceeds the 10 MB size limit.")

    if content_type not in ALLOWED_MIME_TYPES:
        raise StorageError("Unsupported file type.")

    safe_name = _safe_filename(filename)
    extension = Path(safe_name).suffix.lower()
    expected_type = EXTENSION_MIME_TYPES.get(extension)

    if expected_type is None or expected_type != content_type:
        raise StorageError("File extension and MIME type do not match.")

    if content_type == "application/pdf":
        valid_signature = content.startswith(b"%PDF-")
    elif content_type == "image/jpeg":
        valid_signature = content.startswith(b"\xff\xd8\xff")
    else:
        valid_signature = content.startswith(
            b"\x89PNG\r\n\x1a\n"
        )

    if not valid_signature:
        raise StorageError("File content does not match its MIME type.")

    return safe_name


def upload_document(
    *,
    firm_id: str,
    client_id: str,
    category: str,
    filename: str,
    content: bytes,
    content_type: str,
) -> dict:
    """Upload a document to the private Supabase bucket."""

    if category not in {"ITR", "GST", "Other"}:
        raise StorageError("Unsupported document category.")

    safe_name = _validate_file(filename, content, content_type)
    firm_segment = _safe_path_segment(firm_id)
    client_segment = _safe_path_segment(client_id)
    storage_path = (
        f"{firm_segment}/{client_segment}/{category}/"
        f"{uuid.uuid4().hex}_{safe_name}"
    )

    url, key, bucket = _configuration()

    endpoint = (
        f"{url}/storage/v1/object/"
        f"{quote(bucket, safe='')}/{quote(storage_path, safe='/')}"
    )

    headers = {
        "apikey": key,
        "Authorization": f"Bearer {key}",
        "Content-Type": content_type,
        "x-upsert": "false",
    }

    try:
        response = httpx.post(
            endpoint,
            headers=headers,
            content=content,
            timeout=60,
        )
        response.raise_for_status()
    except httpx.HTTPError as exc:
        raise StorageError("Unable to upload document to Supabase Storage.") from exc

    return {
        "bucket": bucket,
        "storage_path": storage_path,
        "filename": safe_name,
        "content_type": content_type,
        "size_bytes": len(content),
    }


def delete_document(storage_path: str) -> None:
    """Delete an uploaded object after a metadata rollback."""

    if (
        not storage_path
        or storage_path.startswith("/")
        or ".." in storage_path.split("/")
    ):
        raise StorageError("Invalid storage path.")

    url, key, bucket = _configuration()
    endpoint = (
        f"{url}/storage/v1/object/"
        f"{quote(bucket, safe='')}"
    )
    headers = {
        "apikey": key,
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
    }

    try:
        response = httpx.delete(
            endpoint,
            headers=headers,
            json={"prefixes": [storage_path]},
            timeout=20,
        )
        response.raise_for_status()
    except httpx.HTTPError as exc:
        raise StorageError("Unable to remove uploaded document.") from exc


def create_download_url(
    storage_path: str,
    expires_in: int = 300,
) -> str:
    """Create a short-lived signed URL for a private document."""

    if not storage_path or storage_path.startswith("/"):
        raise StorageError("Invalid storage path.")

    if ".." in storage_path.split("/"):
        raise StorageError("Invalid storage path.")

    if expires_in < 1 or expires_in > 3600:
        raise StorageError("Signed URL expiry must be between 1 and 3600 seconds.")

    url, key, bucket = _configuration()

    endpoint = (
        f"{url}/storage/v1/object/sign/"
        f"{quote(bucket, safe='')}/{quote(storage_path, safe='/')}"
    )

    headers = {
        "apikey": key,
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
    }

    try:
        response = httpx.post(
            endpoint,
            headers=headers,
            json={"expiresIn": expires_in},
            timeout=20,
        )
        response.raise_for_status()
        result = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise StorageError("Unable to create document download URL.") from exc

    signed_path = result.get("signedURL") or result.get("signedUrl")

    if not signed_path:
        raise StorageError("Supabase did not return a signed URL.")

    if signed_path.startswith("http://") or signed_path.startswith("https://"):
        return signed_path

    return f"{url}/storage/v1{signed_path}"


def download_document(storage_path: str) -> bytes:
    """Download a private object through a short-lived signed URL."""

    signed_url = create_download_url(storage_path, expires_in=300)
    try:
        response = httpx.get(signed_url, timeout=60)
        response.raise_for_status()
        return response.content
    except httpx.HTTPError as exc:
        raise StorageError("Unable to download document from Storage.") from exc