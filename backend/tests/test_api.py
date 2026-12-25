"""HTTP API: sign-in, per-user authorization, and the Sarvam-backed routes."""
import pytest
from fastapi.testclient import TestClient

from app import config, sarvam


@pytest.fixture
def client(db):
    from app.main import app
    return TestClient(app)


def _signup(client, email):
    r = client.post("/api/auth/register", json={"email": email, "password": "password123"})
    assert r.status_code == 200, r.text
    client.patch("/api/me", json={"language": "gu-IN", "approve_every_call": True})


def test_requires_login(client):
    assert client.get("/api/tasks").status_code == 401
    assert client.get("/api/llm/health").status_code == 401


def test_meta_lists_languages_and_models_but_no_key(client, monkeypatch):
    monkeypatch.setattr(config, "SARVAM_API_KEY", "super-secret")
    r = client.get("/api/meta")
    assert len(r.json()["languages"]) == 11 and r.json()["models"]["stt"] == "saaras:v4"
    assert r.json()["sarvam_ready"] is True and "super-secret" not in r.text


def test_users_cannot_see_each_others_tasks(client, fake):
    from app.main import app
    _signup(client, "a@x.com")
    r = client.post("/api/tasks", json={"request": "Ask the conductor when bus 21G reaches Guindy",
                                        "contact_phone": "+91 98765 43210"})
    assert r.status_code == 200, r.text
    tid = r.json()["id"]
    t = client.get(f"/api/tasks/{tid}").json()
    assert t["state"] == "AWAITING_APPROVAL"  # background planning ran; approval enforced
    other = TestClient(app)
    _signup(other, "b@x.com")
    assert other.get(f"/api/tasks/{tid}").status_code == 404
    assert other.post(f"/api/tasks/{tid}/cancel").status_code == 404
    aid = t["approvals"][-1]["id"]
    assert other.post(f"/api/tasks/{tid}/approvals/{aid}", json={"decision": "approve"}).status_code == 404
    r = client.post(f"/api/tasks/{tid}/approvals/{aid}", json={"decision": "approve"})
    assert r.json()["state"] == "CALLING" and r.json()["active_call"]["mode"] == "simulated"


def test_stt_without_key_returns_503(client):
    _signup(client, "c@x.com")
    r = client.post("/api/stt", files={"audio": ("a.wav", b"RIFF")}, data={"language": "hi-IN"})
    assert r.status_code == 503 and "SARVAM_API_KEY" in r.json()["detail"]


def test_subtitles_keep_their_order(client, monkeypatch):
    _signup(client, "e@x.com")
    monkeypatch.setattr(sarvam, "to_english", lambda t: f"en:{t}")
    r = client.post("/api/demo/translate", json={"texts": ["ek", "do", "teen", "char", "paanch"]})
    assert r.json() == {"english": ["en:ek", "en:do", "en:teen", "en:char", "en:paanch"]}


def test_wrong_password(client):
    _signup(client, "d@x.com")
    assert client.post("/api/auth/login", json={"email": "d@x.com", "password": "wrongpass1"}).status_code == 401
