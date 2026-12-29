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


def test_subtitles_keep_their_order_and_use_the_requested_language(client, monkeypatch):
    _signup(client, "e@x.com")
    monkeypatch.setattr(sarvam, "translate", lambda t, target: f"{target}:{t}")
    r = client.post("/api/subtitles", json={"texts": ["ek", "do", "teen", "char", "paanch"], "target": "gu-IN"})
    assert r.json() == {"subtitles": ["gu-IN:ek", "gu-IN:do", "gu-IN:teen", "gu-IN:char", "gu-IN:paanch"]}
    assert client.post("/api/subtitles", json={"texts": ["ek"]}).json() == {"subtitles": ["en-IN:ek"]}
    assert client.post("/api/subtitles", json={"texts": ["ek"], "target": "xx-XX"}).status_code == 422


def test_subtitles_are_translated_together_and_fall_back_line_by_line(monkeypatch):
    from app import engine, llm
    monkeypatch.setattr(sarvam, "translate", lambda t, target: f"mayura:{t}")
    asked = []

    def together(system, user, schema):
        asked.append((system, user))
        return schema(lines=reply)
    monkeypatch.setattr(llm, "ask_json", together)
    reply = ["એક", "બે"]
    assert engine.subtitles(["one", "two"], "gu-IN") == ["એક", "બે"]  # one request, each line read with the others
    assert len(asked) == 1 and "Gujarati" in asked[0][0] and '"one", "two"' in asked[0][1]
    reply = ["એક"]  # a line went missing: never guess which subtitle belongs to which line
    assert engine.subtitles(["one", "two"], "gu-IN") == ["mayura:one", "mayura:two"]
    reply = ["એક", " "]
    assert engine.subtitles(["one", "two"], "gu-IN") == ["mayura:one", "mayura:two"]

    def down(system, user, schema):
        raise llm.ProviderError("sarvam-105b", "request timed out", retryable=True)
    monkeypatch.setattr(llm, "ask_json", down)
    assert engine.subtitles(["one"], "gu-IN") == ["mayura:one"]


def test_guest_can_try_without_signing_up(client, fake):
    from app.main import app
    r = client.post("/api/auth/guest")
    assert r.status_code == 200 and r.json()["guest"] is True and r.json()["token"]
    assert client.get("/api/me").json()["guest"] is True
    client.patch("/api/me", json={"language": "hi-IN", "display_name": "Asha"})
    r = client.post("/api/tasks", json={"request": "Ask the plumber when he can come", "contact_phone": "9876543210"})
    assert r.status_code == 200, r.text
    other = TestClient(app)
    assert other.post("/api/auth/guest").json()["id"] != client.get("/api/me").json()["id"]
    assert other.get(f"/api/tasks/{r.json()['id']}").status_code == 404  # guests are separate accounts
    # a guest address can't be used to sign in or sign up
    email = client.get("/api/me").json()["email"]
    assert other.post("/api/auth/login", json={"email": email, "password": "password123"}).status_code == 422
    assert other.post("/api/auth/register", json={"email": email, "password": "password123"}).status_code == 422


def test_signed_up_user_is_not_a_guest(client):
    _signup(client, "f@x.com")
    assert client.get("/api/me").json()["guest"] is False


def test_wrong_password(client):
    _signup(client, "d@x.com")
    assert client.post("/api/auth/login", json={"email": "d@x.com", "password": "wrongpass1"}).status_code == 401


def test_kuroko_says_hello_in_its_own_fixed_words_and_only_once_per_language(client, monkeypatch):
    """The mascot's greeting: signed-in users only, one fixed line per language, synthesized once and reused."""
    from app import main
    assert client.get("/api/kuroko/hello/hi-IN").status_code == 401
    spoken = []
    monkeypatch.setattr(sarvam, "synthesize", lambda text, language, voice=None: spoken.append((text, language)) or b"mp3")
    monkeypatch.setattr(main, "_hello_audio", {})
    _signup(client, "buddy@example.com")
    for _ in range(2):
        r = client.get("/api/kuroko/hello/hi-IN")
        assert r.status_code == 200 and r.content == b"mp3" and r.headers["content-type"] == "audio/mpeg"
    assert spoken == [("नमस्ते!", "hi-IN")]
    assert set(main.KUROKO_HELLO) == set(sarvam.LANGUAGES)
    assert client.get("/api/kuroko/hello/fr-FR").status_code == 404


# ---- a host with no always-on worker (Vercel): due jobs run from requests

def _due_follow_up(db, email):
    """A task of this account whose scheduled follow-up is already due."""
    from datetime import timedelta
    from sqlalchemy import select
    from app.db import Job, Task, User, now
    owner = db.scalar(select(User).where(User.email == email))
    task = Task(user_id=owner.id, original_request="x", requester_language="gu-IN", state="WAITING_FOLLOW_UP",
                follow_up_at=now() - timedelta(minutes=1))
    db.add(task)
    db.flush()
    db.add(Job(task_id=task.id, kind="follow_up_due", run_at=now() - timedelta(minutes=1), dedupe_key=f"{task.id}:f"))
    db.commit()
    return task


def _job(db, task):
    from sqlalchemy import select
    from app.db import Job
    db.expire_all()
    return db.scalar(select(Job).where(Job.task_id == task.id))


def test_due_jobs_wait_for_the_worker_unless_the_host_has_none(client, db, monkeypatch):
    from app.main import app
    _signup(client, "a@x.com")
    other = TestClient(app)
    _signup(other, "b@x.com")
    mine, theirs = _due_follow_up(db, "a@x.com"), _due_follow_up(db, "b@x.com")
    client.get("/api/notifications")
    assert _job(db, mine).status == "pending"  # a normal host: the worker process runs it
    monkeypatch.setattr(config, "JOBS_ON_REQUEST", True)
    client.get("/api/notifications")
    assert _job(db, mine).status == "done"  # no worker: it runs when its owner's app asks for updates
    assert _job(db, theirs).status == "pending"  # and never on somebody else's request
    assert [n["kind"] for n in client.get("/api/notifications").json()] == ["follow_up_due"]


def test_the_scheduled_request_runs_one_worker_pass_and_needs_the_secret(client, db, monkeypatch):
    _signup(client, "a@x.com")
    task = _due_follow_up(db, "a@x.com")
    assert client.post("/api/cron/tick").status_code == 404  # no secret set: the address does not exist
    monkeypatch.setattr(config, "CRON_SECRET", "s3cret-value")
    assert client.get("/api/cron/tick").status_code == 404
    assert client.get("/api/cron/tick", headers={"Authorization": "Bearer wrong"}).status_code == 404
    assert _job(db, task).status == "pending"
    r = client.get("/api/cron/tick", headers={"Authorization": "Bearer s3cret-value"})
    assert r.status_code == 200 and r.json() == {"ok": True, "jobs": 1}
    assert _job(db, task).status == "done"
