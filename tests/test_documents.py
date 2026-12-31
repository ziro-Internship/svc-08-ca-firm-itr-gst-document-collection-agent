import importlib
import io
import zipfile

from fastapi.testclient import TestClient

from app import storage

api_module = importlib.import_module("app.api")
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


def test_successful_upload(monkeypatch):
    monkeypatch.setattr(
        api_module.document_service,
        "client_access",
        lambda client_id, firm_id=None: "belongs",
    )
    monkeypatch.setattr(api_module, "configured_firm_id", lambda: "F001")
    monkeypatch.setattr(
        api_module.storage,
        "upload_document",
        lambda **kwargs: {
            "bucket": "ca-documents",
            "storage_path": "F001/C0001/ITR/uuid_form16.pdf",
            "filename": "form16.pdf",
            "content_type": "application/pdf",
            "size_bytes": 4,
        },
    )
    inserted = {}

    def insert(record):
        inserted.update(record)
        return {"id": "doc-1", **record}

    monkeypatch.setattr(api_module.document_service, "insert_document", insert)

    response = client.post(
        "/api/documents/upload",
        data={"client_id": "C0001", "category": "ITR"},
        files={"file": ("form16.pdf", b"%PDF-1", "application/pdf")},
    )

    assert response.status_code == 201
    assert response.json()["id"] == "doc-1"
    assert inserted["firm_id"] == "F001"
    assert inserted["client_id"] == "C0001"
    assert inserted["storage_path"].startswith("F001/C0001/ITR/")


def test_multiple_uploads(monkeypatch):
    monkeypatch.setattr(
        api_module.document_service,
        "client_access",
        lambda client_id, firm_id=None: "belongs",
    )
    monkeypatch.setattr(api_module, "configured_firm_id", lambda: "F001")
    upload_count = {"count": 0}

    def upload(**kwargs):
        upload_count["count"] += 1
        return {
            "bucket": "ca-documents",
            "storage_path": f"F001/C0001/ITR/{upload_count['count']}.pdf",
            "filename": kwargs["filename"],
            "content_type": "application/pdf",
            "size_bytes": len(kwargs["content"]),
        }

    monkeypatch.setattr(api_module.storage, "upload_document", upload)
    monkeypatch.setattr(
        api_module.document_service,
        "insert_document",
        lambda record: {"id": record["storage_path"], **record},
    )

    response = client.post(
        "/api/documents/upload/batch",
        data={"client_id": "C0001", "category": "ITR"},
        files=[
            ("files", ("one.pdf", b"%PDF-1", "application/pdf")),
            ("files", ("two.pdf", b"%PDF-2", "application/pdf")),
        ],
    )

    assert response.status_code == 207
    assert len(response.json()["results"]) == 2
    assert all(result["success"] for result in response.json()["results"])
    assert upload_count["count"] == 2


def test_batch_partial_failure(monkeypatch):
    monkeypatch.setattr(
        api_module.document_service,
        "client_access",
        lambda client_id, firm_id=None: "belongs",
    )
    monkeypatch.setattr(api_module, "configured_firm_id", lambda: "F001")
    def upload(**kwargs):
        if kwargs["filename"] == "notes.txt":
            raise storage.StorageError("Unsupported file type.")
        return {
            "bucket": "ca-documents",
            "storage_path": "F001/C0001/ITR/valid.pdf",
            "filename": kwargs["filename"],
            "content_type": "application/pdf",
            "size_bytes": len(kwargs["content"]),
        }

    monkeypatch.setattr(api_module.storage, "upload_document", upload)
    monkeypatch.setattr(
        api_module.document_service,
        "insert_document",
        lambda record: {"id": "doc-1", **record},
    )

    response = client.post(
        "/api/documents/upload/batch",
        data={"client_id": "C0001", "category": "ITR"},
        files=[
            ("files", ("valid.pdf", b"%PDF-1", "application/pdf")),
            ("files", ("notes.txt", b"not a document", "text/plain")),
        ],
    )

    results = response.json()["results"]
    assert response.status_code == 207
    assert results[0]["success"] is True
    assert results[1]["success"] is False
    assert "Unsupported file type" in results[1]["error"]


def test_invalid_file_type(monkeypatch):
    monkeypatch.setattr(
        api_module.document_service,
        "client_access",
        lambda client_id, firm_id=None: "belongs",
    )
    monkeypatch.setattr(api_module, "configured_firm_id", lambda: "F001")

    response = client.post(
        "/api/documents/upload",
        data={"client_id": "C0001", "category": "ITR"},
        files={"file": ("notes.txt", b"not a document", "text/plain")},
    )

    assert response.status_code == 400
    assert "Unsupported file type" in response.json()["detail"]


def test_oversized_file(monkeypatch):
    monkeypatch.setattr(
        api_module.document_service,
        "client_access",
        lambda client_id, firm_id=None: "belongs",
    )

    response = client.post(
        "/api/documents/upload",
        data={"client_id": "C0001", "category": "ITR"},
        files={
            "file": (
                "large.pdf",
                b"x" * (storage.MAX_FILE_SIZE + 1),
                "application/pdf",
            )
        },
    )

    assert response.status_code == 413
    assert "10 MB" in response.json()["detail"]


def test_unknown_client(monkeypatch):
    monkeypatch.setattr(
        api_module.document_service,
        "client_access",
        lambda client_id, firm_id=None: "unknown",
    )

    response = client.post(
        "/api/documents/upload",
        data={"client_id": "C9999", "category": "ITR"},
        files={"file": ("form16.pdf", b"%PDF-1", "application/pdf")},
    )

    assert response.status_code == 404


def test_cross_firm_access_rejected(monkeypatch):
    monkeypatch.setattr(
        api_module.document_service,
        "client_access",
        lambda client_id, firm_id=None: "cross_firm",
    )

    response = client.post(
        "/api/documents/upload",
        data={"client_id": "C0003", "category": "ITR"},
        files={"file": ("form16.pdf", b"%PDF-1", "application/pdf")},
    )

    assert response.status_code == 403


def test_document_listing(monkeypatch):
    monkeypatch.setattr(
        api_module.document_service,
        "client_access",
        lambda client_id, firm_id=None: "belongs",
    )
    monkeypatch.setattr(api_module, "configured_firm_id", lambda: "F001")
    monkeypatch.setattr(
        api_module.document_service,
        "list_documents",
        lambda client_id, firm_id=None: [
            {"id": "doc-1", "firm_id": "F001", "client_id": client_id}
        ],
    )

    response = client.get("/api/documents?client_id=C0001")

    assert response.status_code == 200
    assert response.json()["documents"][0]["id"] == "doc-1"


def test_secure_download(monkeypatch):
    monkeypatch.setattr(api_module, "configured_firm_id", lambda: "F001")
    monkeypatch.setattr(
        api_module.document_service,
        "get_document",
        lambda document_id, firm_id=None: {
            "id": document_id,
            "firm_id": "F001",
            "storage_path": "F001/C0001/ITR/uuid_form16.pdf",
        },
    )
    signed = {}

    def sign(path, expires_in):
        signed["path"] = path
        signed["expires_in"] = expires_in
        return "https://signed.example/document"

    monkeypatch.setattr(api_module.storage, "create_download_url", sign)

    response = client.get("/api/documents/doc-1/download")

    assert response.status_code == 200
    assert response.json()["download_url"].startswith("https://signed.")
    assert signed["expires_in"] == 300
    assert signed["path"].startswith("F001/C0001/ITR/")


def _mock_bulk_access(monkeypatch, rows):
    monkeypatch.setattr(
        api_module.document_service,
        "client_access",
        lambda client_id, firm_id=None: "belongs",
    )
    monkeypatch.setattr(api_module, "configured_firm_id", lambda: "F001")
    monkeypatch.setattr(
        api_module.document_service,
        "list_documents",
        lambda client_id, firm_id=None: rows,
    )


def test_bulk_zip_success_and_category_folders(monkeypatch):
    rows = [
        {
            "firm_id": "F001",
            "client_id": "C0001",
            "category": "ITR",
            "original_filename": "form16.pdf",
            "storage_path": "F001/C0001/ITR/form16.pdf",
        },
        {
            "firm_id": "F001",
            "client_id": "C0001",
            "category": "GST",
            "original_filename": "gst.pdf",
            "storage_path": "F001/C0001/GST/gst.pdf",
        },
        {
            "firm_id": "F001",
            "client_id": "C0001",
            "category": "Other",
            "original_filename": "pan.png",
            "storage_path": "F001/C0001/Other/pan.png",
        },
    ]
    _mock_bulk_access(monkeypatch, rows)
    monkeypatch.setattr(
        api_module.storage,
        "download_document",
        lambda path: path.encode(),
    )

    response = client.get(
        "/api/documents/client/C0001/download-all"
    )

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/zip"
    assert "C0001_Documents.zip" in response.headers["content-disposition"]
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        assert set(archive.namelist()) == {
            "ITR/form16.pdf",
            "GST/gst.pdf",
            "Other/pan.png",
        }


def test_bulk_zip_multiple_documents_and_duplicate_names(monkeypatch):
    rows = [
        {
            "firm_id": "F001",
            "client_id": "C0001",
            "category": "ITR",
            "original_filename": "form.pdf",
            "storage_path": "F001/C0001/ITR/one.pdf",
        },
        {
            "firm_id": "F001",
            "client_id": "C0001",
            "category": "ITR",
            "original_filename": "form.pdf",
            "storage_path": "F001/C0001/ITR/two.pdf",
        },
    ]
    _mock_bulk_access(monkeypatch, rows)
    monkeypatch.setattr(
        api_module.storage,
        "download_document",
        lambda path: path.encode(),
    )

    response = client.get(
        "/api/documents/client/C0001/download-all"
    )

    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        assert set(archive.namelist()) == {
            "ITR/form.pdf",
            "ITR/form_2.pdf",
        }


def test_bulk_zip_empty_collection(monkeypatch):
    _mock_bulk_access(monkeypatch, [])

    response = client.get(
        "/api/documents/client/C0001/download-all"
    )

    assert response.status_code == 404
    assert "No uploaded documents" in response.json()["detail"]


def test_bulk_zip_unknown_client(monkeypatch):
    monkeypatch.setattr(
        api_module.document_service,
        "client_access",
        lambda client_id, firm_id=None: "unknown",
    )

    response = client.get(
        "/api/documents/client/C9999/download-all"
    )

    assert response.status_code == 404


def test_bulk_zip_cross_firm_rejected(monkeypatch):
    monkeypatch.setattr(
        api_module.document_service,
        "client_access",
        lambda client_id, firm_id=None: "cross_firm",
    )

    response = client.get(
        "/api/documents/client/C0003/download-all"
    )

    assert response.status_code == 403


def test_bulk_zip_missing_storage_file_skipped(monkeypatch):
    rows = [
        {
            "firm_id": "F001",
            "client_id": "C0001",
            "category": "ITR",
            "original_filename": "missing.pdf",
            "storage_path": "F001/C0001/ITR/missing.pdf",
        },
        {
            "firm_id": "F001",
            "client_id": "C0001",
            "category": "GST",
            "original_filename": "available.pdf",
            "storage_path": "F001/C0001/GST/available.pdf",
        },
    ]
    _mock_bulk_access(monkeypatch, rows)

    def download(path):
        if path.endswith("missing.pdf"):
            raise storage.StorageError("Missing object.")
        return b"available"

    monkeypatch.setattr(api_module.storage, "download_document", download)

    response = client.get(
        "/api/documents/client/C0001/download-all"
    )

    assert response.status_code == 200
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        assert archive.namelist() == ["GST/available.pdf"]


def test_bulk_zip_all_missing_files(monkeypatch):
    rows = [
        {
            "firm_id": "F001",
            "client_id": "C0001",
            "category": "ITR",
            "original_filename": "missing.pdf",
            "storage_path": "F001/C0001/ITR/missing.pdf",
        }
    ]
    _mock_bulk_access(monkeypatch, rows)
    monkeypatch.setattr(
        api_module.storage,
        "download_document",
        lambda path: (_ for _ in ()).throw(
            storage.StorageError("Missing object.")
        ),
    )

    response = client.get(
        "/api/documents/client/C0001/download-all"
    )

    assert response.status_code == 404
    assert "No accessible" in response.json()["detail"]
