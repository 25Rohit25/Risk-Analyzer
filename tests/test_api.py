from datetime import date, timedelta

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.api import app
from app.db import Base, get_db


def test_project_document_question_and_impact_flow(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)

    def test_db():
        with Session(engine) as db:
            yield db

    app.dependency_overrides[get_db] = test_db
    try:
        client = TestClient(app)
        created = client.post("/api/projects", json={"name": "Support migration", "client": "Client A",
            "owner": "Maya", "target_date": (date.today() + timedelta(days=30)).isoformat(),
            "teams": ["Customer Support"], "systems": ["Salesforce CRM"], "workflows": ["Case routing"]})
        assert created.status_code == 201, created.text
        project_id = created.json()["id"]
        uploaded = client.post(f"/api/projects/{project_id}/documents", json={"title": "Cutover note",
            "content": "The Salesforce CRM case export is delayed. Customer Support needs role-based training before cutover."})
        assert uploaded.status_code == 201, uploaded.text
        answer = client.post("/api/ask", json={"question": "Why is the Salesforce case export delayed?", "project_id": project_id})
        assert answer.status_code == 200, answer.text
        assert answer.json()["sources"][0]["title"] == "Cutover note"
        impact = client.post("/api/change-impact", json={"announcement": "Replace Salesforce customer support platform"})
        assert impact.status_code == 200, impact.text
        assert impact.json()["affected_projects"][0]["project"] == "Support migration"
        updated = client.patch(f"/api/projects/{project_id}", json={"budget": 100, "spend": 150})
        assert updated.status_code == 200, updated.text
        assert updated.json()["risk"]["contributions"]["budget"] == 10
    finally:
        app.dependency_overrides.clear()


def test_project_validation_lifecycle_and_upload_guards(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)

    def test_db():
        with Session(engine) as db:
            yield db

    app.dependency_overrides[get_db] = test_db
    try:
        client = TestClient(app)
        assert client.get("/api/health").json() == {"status": "ok"}

        payload = {
            "name": "Payments Core Upgrade",
            "client": "Client B",
            "owner": "Arjun",
            "target_date": (date.today() + timedelta(days=45)).isoformat(),
        }
        first = client.post("/api/projects", json=payload)
        assert first.status_code == 201
        project_id = first.json()["id"]

        # Duplicate name rejected with 409
        assert client.post("/api/projects", json=payload).status_code == 409
        # Explicit null PATCH field rejected with 422
        assert client.patch(f"/api/projects/{project_id}", json={"owner": None}).status_code == 422
        # Missing project returns 404 before reading upload payload
        missing_upload = client.post(
            "/api/projects/999999/upload",
            files={"file": ("note.txt", b"hello world", "text/plain")},
        )
        assert missing_upload.status_code == 404
        # Unsupported file extension rejected with 415
        bad_type = client.post(
            f"/api/projects/{project_id}/upload",
            files={"file": ("script.exe", b"binary", "application/octet-stream")},
        )
        assert bad_type.status_code == 415
        # Valid markdown upload succeeds
        good_upload = client.post(
            f"/api/projects/{project_id}/upload",
            files={"file": ("status.md", b"Database cutover window confirmed for Saturday.", "text/markdown")},
        )
        assert good_upload.status_code == 201
        assert good_upload.json()["chunks"] >= 1

        # Blocker create + resolve lifecycle
        blocker = client.post(f"/api/projects/{project_id}/blockers", json={"title": "Vendor sign-off pending", "severity": "high"})
        assert blocker.status_code == 201
        resolved = client.patch(f"/api/blockers/{blocker.json()['id']}/resolve")
        assert resolved.status_code == 200
        assert resolved.json()["resolved"] is True

        # Briefing and explain endpoints work without an OpenAI key
        assert client.get("/api/briefing").status_code == 200
        assert client.post(f"/api/projects/{project_id}/explain").status_code == 200
    finally:
        app.dependency_overrides.clear()
