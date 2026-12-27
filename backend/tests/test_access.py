"""Who may ring a real phone (guests never, an account a few times, everyone together a capped number a day),
and what the owner sees about how the app is used. No network: the phone line and both models are faked."""
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import config, engine, voice
from app.db import Contact, UsageEvent, User, now
from conftest import make_task, plan
from test_live_calls import ARRIVAL, connected, heard, line, result, review  # noqa: F401  (line is a fixture)


def new(db, user):
    """A new task of this user for a number they have saved, so no approval stands between it and the call."""
    if not db.scalar(select(Contact).where(Contact.user_id == user.id)):
        db.add(Contact(user_id=user.id, name="Conductor", phone="+919876543210"))
    return make_task(db, user, saved=False)


def call(db, user, fake):
    """A new task of this user, planned and called. Returns the task; its last call says which line it used."""
    task = new(db, user)
    plan(db, task, user)
    assert task.state == "CALLING", task.status_detail
    return task


def someone(db, email, **kw):
    u = User(email=email, password_hash="x", display_name="U", language="gu-IN", approve_every_call=False, **kw)
    db.add(u)
    db.commit()
    return u


def kinds(db, user=None):
    q = select(UsageEvent.kind).order_by(UsageEvent.id)
    return list(db.scalars(q.where(UsageEvent.user_id == user.id) if user else q))


# ---- who rings a real phone

def test_a_guest_always_gets_a_rehearsal(db, fake, line):
    guest = someone(db, "guest-abc" + engine.GUEST_DOMAIN)
    assert engine.real_call_allowance(db, guest) == {"allowed": False, "reason": "guest", "used": 0, "limit": 3}
    task = call(db, guest, fake)
    assert task.calls[-1].mode == "simulated" and line.placed == [] and task.turns  # Kuroko's own engine talks
    assert "Rehearsal call" in task.status_detail
    assert kinds(db, guest) == ["rehearsal_call"]


def test_an_account_gets_a_few_real_calls_and_then_rehearsals(db, user, fake, line, monkeypatch):
    monkeypatch.setattr(config, "REAL_CALLS_PER_USER", 2)
    first, second = call(db, user, fake), call(db, user, fake)
    assert [t.calls[-1].mode for t in (first, second)] == ["sarvam", "sarvam"] and len(line.placed) == 2
    assert engine.real_call_allowance(db, user) == {"allowed": False, "reason": "limit", "used": 2, "limit": 2}
    third = call(db, user, fake)
    assert third.calls[-1].mode == "simulated" and len(line.placed) == 2
    assert engine.call_line(db, new(db, user), user) == {"mode": "simulated", "reason": "limit"}
    db.delete(first)  # deleting a task does not give its real call back
    db.commit()
    assert engine.real_call_allowance(db, user)["used"] == 2


def test_a_task_counts_once_however_often_it_calls_back(db, user, fake, line, monkeypatch):
    monkeypatch.setattr(config, "REAL_CALLS_PER_USER", 1)
    task = call(db, user, fake)
    result(db, task, user, {"attempt_id": "att-1", "status": "no_answer", "duration": None})
    assert task.state == "WAITING_RETRY" and engine.real_call_allowance(db, user)["reason"] == "limit"
    assert engine.call_line(db, task, user) == {"mode": "sarvam", "reason": None}  # it stays on the line it began on
    engine.retry(db, task, user)
    assert task.calls[-1].mode == "sarvam" and len(line.placed) == 2
    assert kinds(db, user) == ["real_call_started", "call_finished", "real_call_again"]
    assert engine.real_call_allowance(db, user)["used"] == 1


def test_a_request_sarvam_turns_down_uses_nothing_up(db, user, fake, line):
    line.error = voice.ProviderError("sarvam-voice", "no Sarvam credits left for calls", status=402)
    task = new(db, user)
    plan(db, task, user)
    assert task.calls[-1].status == "failed" and engine.real_call_allowance(db, user)["used"] == 0
    line.error = None
    engine.retry(db, task, user)
    assert task.calls[-1].mode == "sarvam" and engine.real_call_allowance(db, user)["used"] == 1
    assert kinds(db, user).count("real_call_started") == 1


def test_everyone_together_is_capped_for_the_day_except_the_owner(db, user, fake, line, monkeypatch):
    monkeypatch.setattr(config, "REAL_CALLS_PER_DAY", 2)
    monkeypatch.setattr(config, "OWNER_EMAILS", {"owner@x.com"})
    for n in range(2):
        call(db, someone(db, f"u{n}@x.com"), fake)
    assert engine.real_call_allowance(db, user) == {"allowed": False, "reason": "daily", "used": 0, "limit": 3}
    assert call(db, user, fake).calls[-1].mode == "simulated"
    owner = someone(db, "Owner@x.com")
    assert engine.real_call_allowance(db, owner) == {"allowed": True, "reason": None, "used": 0, "limit": None}
    assert call(db, owner, fake).calls[-1].mode == "sarvam"
    for e in db.scalars(select(UsageEvent).where(UsageEvent.kind == "real_call_started")):
        e.created_at = now() - engine.timedelta(hours=25)  # a day later the cap is open again
    db.commit()
    assert engine.real_call_allowance(db, user)["allowed"]


def test_without_a_phone_line_everything_is_a_rehearsal(db, user, fake):
    assert engine.real_call_allowance(db, user)["reason"] == "off"
    assert call(db, user, fake).calls[-1].mode == "simulated"


def test_a_real_call_is_timed_by_the_minutes_on_the_line(db, user, fake, line):
    task = call(db, user, fake)
    fake.reviews.append(review(heard(ARRIVAL, "estimate", "about 20 minutes", line=6)))
    result(db, task, user, connected())  # 48 seconds on the line
    done = [e.detail for e in db.scalars(select(UsageEvent).where(UsageEvent.kind == "call_finished"))]
    assert done == [{"mode": "sarvam", "status": "completed", "seconds": 48}]
    assert [e.detail for e in db.scalars(select(UsageEvent).where(UsageEvent.kind == "task_finished"))] == [
        {"state": "COMPLETED"}]


# ---- over HTTP: what the app is told, and the owner's insights

@pytest.fixture
def client(db):
    from app.main import app
    return TestClient(app)


def signup(client, email, name="Asha"):
    r = client.post("/api/auth/register", json={"email": email, "password": "password123", "display_name": name})
    assert r.status_code == 200, r.text
    client.patch("/api/me", json={"language": "gu-IN", "approve_every_call": True})
    return r.json()


def new_task(client):
    tid = client.post("/api/tasks", json={"request": "Ask the conductor when bus 21G reaches Guindy",
                                          "contact_phone": "+91 98765 43210", "recipient_language": "ta-IN"}).json()["id"]
    t = client.get(f"/api/tasks/{tid}").json()  # planned by now
    assert t["state"] == "AWAITING_APPROVAL", t
    return t


def approve(client, t):
    return client.post(f"/api/tasks/{t['id']}/approvals/{t['approvals'][-1]['id']}", json={"decision": "approve"}).json()


def test_the_app_is_told_which_line_the_next_call_uses(client, fake, line):
    guest = TestClient(client.app)
    assert guest.get("/api/meta").json()["real_calls_per_user"] == 3  # the welcome screen says so before sign-up
    me = guest.post("/api/auth/guest").json()
    assert me["guest"] and not me["owner"] and me["real_calls"] == {"allowed": False, "reason": "guest", "used": 0, "limit": 3}
    guest.patch("/api/me", json={"language": "gu-IN", "approve_every_call": True})
    t = new_task(guest)
    assert t["next_call"] == {"mode": "simulated", "reason": "guest"}  # shown on the approval card before any call
    assert approve(guest, t)["active_call"]["mode"] == "simulated" and line.placed == []

    me = signup(client, "asha@x.com")
    assert me["real_calls"] == {"allowed": True, "reason": None, "used": 0, "limit": 3} and not me["guest"]
    t = new_task(client)
    assert t["next_call"] == {"mode": "sarvam", "reason": None}
    assert approve(client, t)["active_call"]["mode"] == "sarvam" and len(line.placed) == 1
    assert client.get("/api/me").json()["real_calls"]["used"] == 1


def test_a_guest_who_signs_up_keeps_their_work_and_can_ring_a_real_phone(client, fake, line):
    assert client.post("/api/auth/guest").json()["real_calls"]["reason"] == "guest"
    client.patch("/api/me", json={"language": "gu-IN", "approve_every_call": True})
    rehearsal = approve(client, new_task(client))
    assert rehearsal["active_call"]["mode"] == "simulated"
    signup(TestClient(client.app), "taken@x.com")
    form = {"email": "taken@x.com", "password": "password123", "display_name": "Asha"}
    assert client.post("/api/auth/upgrade", json=form).status_code == 409   # somebody else's address
    me = client.post("/api/auth/upgrade", json={**form, "email": "Asha@x.com"}).json()
    assert me["email"] == "asha@x.com" and not me["guest"] and me["real_calls"]["allowed"] and me["display_name"] == "Asha"
    assert [t["id"] for t in client.get("/api/tasks").json()] == [rehearsal["id"]]     # still signed in, work kept
    assert client.get(f"/api/tasks/{rehearsal['id']}").json()["next_call"]["mode"] == "simulated"  # it began as one
    assert new_task(client)["next_call"] == {"mode": "sarvam", "reason": None}
    assert client.post("/api/auth/upgrade", json=form).status_code == 409   # already an account
    fresh = TestClient(client.app)
    assert fresh.post("/api/auth/login", json={"email": "asha@x.com", "password": "password123"}).status_code == 200


def test_screen_events_take_only_known_kinds_and_plain_names(client):
    signup(client, "asha@x.com")
    assert client.post("/api/usage", json={"kind": "screen", "name": "kuroko"}).json() == {"ok": True}
    assert client.post("/api/usage", json={"kind": "mascot", "name": "dance"}).status_code == 200
    assert client.post("/api/usage", json={"kind": "anything", "name": "x"}).status_code == 422
    assert client.post("/api/usage", json={"kind": "screen", "name": "My phone is 98765 43210"}).status_code == 422
    assert TestClient(client.app).post("/api/usage", json={"kind": "screen", "name": "home"}).status_code == 401


def test_insights_are_for_the_owner_only_and_hold_no_content(client, fake, line, monkeypatch):
    monkeypatch.setattr(config, "OWNER_EMAILS", {"owner@x.com"})
    guest = TestClient(client.app)
    guest.post("/api/auth/guest")
    guest.patch("/api/me", json={"language": "hi-IN", "approve_every_call": True})
    approve(guest, new_task(guest))                       # a guest rehearsal
    signup(client, "asha@x.com")
    t = approve(client, new_task(client))                 # a real call that is answered
    fake.reviews.append(review(heard(ARRIVAL, "estimate", "about 20 minutes", line=6)))
    cid = t["calls"][0]["id"]
    assert TestClient(client.app).post(f"/api/voice/result/{cid}/{voice.signature(cid)}",
                                       json=connected(duration=95.0)).json() == {"ok": True}
    client.post("/api/usage", json={"kind": "screen", "name": "kuroko"})
    assert client.get("/api/owner/insights").status_code == 404   # an ordinary account
    assert guest.get("/api/owner/insights").status_code == 404

    owner = TestClient(client.app)
    assert signup(owner, "owner@x.com", "Zed")["owner"] is True
    got = owner.get("/api/owner/insights?days=7").json()
    assert got["days"] == 7 and len(got["by_day"]) == 7
    assert got["totals"] == {"accounts": 2, "guests": 1, "tasks": 2, "real_calls": 1, "rehearsal_calls": 1,
                             "real_minutes": 2, "estimated_cost": 7.8, "real_call_users": 1}
    assert got["period"]["active_users"] == 3 and got["period"]["tasks"] == 2
    assert got["by_day"][-1] == {"day": got["by_day"][-1]["day"], "new_accounts": 2, "new_guests": 1, "tasks": 2,
                                 "real_calls": 1, "rehearsal_calls": 1}
    assert [(f["step"], f["users"]) for f in got["funnel"]] == [
        ("Opened the app", 3), ("Created a task", 2), ("Placed a call", 2), ("Finished a call", 1), ("Got an answer", 1)]
    assert sorted(got["languages"]["requester"], key=lambda r: r["code"]) == [
        {"code": "gu-IN", "count": 1}, {"code": "hi-IN", "count": 1}]
    assert got["languages"]["recipient"] == [{"code": "ta-IN", "count": 2}]
    assert got["outcomes"]["real_calls"] == [{"status": "completed", "count": 1}]
    assert got["limits"] == {"per_user": 3, "per_day": 20, "started_last_24h": 1, "rate_per_minute": 3.9, "phone_line": True}
    assert {"kind": "screen:kuroko", "events": 1, "users": 1} in got["features"]
    people = {u["email"]: u for u in got["users"]}
    assert people["asha@x.com"] | {"joined": 0, "last_active": 0} == {
        "name": "Asha", "email": "asha@x.com", "guest": False, "joined": 0, "last_active": 0, "tasks": 1,
        "real_calls": 1, "rehearsal_calls": 0, "real_minutes": 2}
    assert people[None]["guest"] and people[None]["rehearsal_calls"] == 1  # a guest has no address to show
    text = owner.get("/api/owner/insights").text
    assert "98765" not in text and "Guindy" not in text and "twenty" not in text  # no numbers called, no words said
