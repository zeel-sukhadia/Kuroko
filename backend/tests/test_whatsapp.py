"""Kuroko on WhatsApp: linking a number, a task from chat to report, and what must never happen.
No network: Meta, the phone line and the models are faked."""
import hashlib
import hmac
import json
from datetime import timedelta
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import config, engine, whatsapp, worker
from app.db import Contact, Task, User, WhatsAppLink, WhatsAppMessage, now
from test_live_calls import TALK, connected, heard, line, review  # noqa: F401 (line is a fixture)

REAL_SEND = whatsapp.send
ME, STRANGER = "+919000000001", "+919000000002"
ASK = "Ask the conductor on 98765 43210 when bus KA-01 reaches Guindy"


def message(text, phone=ME, mid="wamid.1", **extra):
    """One incoming message, in the shape of Meta's documented example."""
    sender = {"from": phone.lstrip("+"), "from_user_id": "IN.1"} if phone.startswith("+") else {"from_user_id": phone}
    m = {**sender, "id": mid, "timestamp": str(int(now().timestamp())), "type": "text", "text": {"body": text}, **extra}
    return {"object": "whatsapp_business_account", "entry": [{"id": "1", "changes": [{"field": "messages", "value": {
        "messaging_product": "whatsapp", "metadata": {"display_phone_number": "15550783881", "phone_number_id": "106"},
        "messages": [m]}}]}]}


def post(client, payload, secret="app-secret", signature=None):
    raw = json.dumps(payload).encode()
    signature = signature or "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    return client.post("/api/whatsapp/webhook", content=raw,
                       headers={"X-Hub-Signature-256": signature, "Content-Type": "application/json"})


class Chat:
    def __init__(self, client, sent):
        self.client, self.sent, self.n = client, sent, 0

    def say(self, text, phone=ME, mid=None, **extra):
        """Send Kuroko a message; returns what it sent back."""
        self.n += 1
        before = len(self.sent)
        r = post(self.client, message(text, phone, mid or f"wamid.{self.n}", **extra))
        assert r.status_code == 200, r.text
        return [text for _, text in self.sent[before:]]


@pytest.fixture
def chat(db, fake, line, monkeypatch):  # noqa: F811
    from app.main import app
    for k, v in {"WHATSAPP_ON": True, "WHATSAPP_TOKEN": "tok", "WHATSAPP_PHONE_NUMBER_ID": "106",
                 "WHATSAPP_NUMBER": "+15550783881", "WHATSAPP_APP_SECRET": "app-secret",
                 "WHATSAPP_VERIFY_TOKEN": "my-words"}.items():
        monkeypatch.setattr(config, k, v)
    monkeypatch.setattr(whatsapp.time, "sleep", lambda s: None)
    sent = []
    monkeypatch.setattr(whatsapp, "send", lambda phone, text: sent.append((phone, text)))
    return Chat(TestClient(app), sent)


def signup(client, email="a@x.com", name="Asha"):
    client.post("/api/auth/register", json={"email": email, "password": "password123", "display_name": name})
    client.patch("/api/me", json={"language": "gu-IN"})


def code_message(client):
    url = client.post("/api/whatsapp/link").json()["link_url"]
    return parse_qs(urlsplit(url).query)["text"][0]


@pytest.fixture
def linked(chat):
    signup(chat.client)
    chat.say(code_message(chat.client))
    chat.sent.clear()
    return chat


def task_of(db):
    db.expire_all()
    return db.scalars(select(Task).order_by(Task.created_at.desc())).first()


def finish(chat, db, payload):
    """Sarvam pushes the result of the call that is out, with nobody on the website."""
    from app import voice
    db.expire_all()
    call = next(c for t in db.scalars(select(Task)) if (c := engine.active_call(t)))
    r = TestClient(chat.client.app).post(f"/api/voice/result/{call.id}/{voice.signature(call.id)}", json=payload)
    assert r.status_code == 200, r.text


# ---- linking

def test_sending_the_code_links_the_number_it_was_sent_from(chat, db):
    signup(chat.client)
    assert chat.client.get("/api/whatsapp").json()["linked"] is False
    text = code_message(chat.client)
    assert "connected" in chat.say(text)[0] and chat.sent[0][0] == ME
    assert chat.client.get("/api/whatsapp").json() == {
        "enabled": True, "linked": True, "phone": "••••0001", "test_number": True,
        "chat_url": "https://wa.me/15550783881?text=Hi%20Kuroko"}
    assert "expired or was already used" in chat.say(text, phone=STRANGER)[0]  # one use only
    assert db.scalar(select(WhatsAppLink.phone)) == ME


def test_an_expired_code_links_nothing(chat, db):
    signup(chat.client)
    text = code_message(chat.client)
    db.scalar(select(WhatsAppLink)).code_expires_at = now() - timedelta(seconds=1)
    db.commit()
    assert "expired" in chat.say(text)[0]
    assert chat.client.get("/api/whatsapp").json()["linked"] is False


def test_a_number_belongs_to_one_account_and_can_be_unlinked(linked, db):
    other = TestClient(linked.client.app)
    signup(other, "b@x.com", "Ravi")
    assert "Ravi" in linked.say(code_message(other))[0]
    assert linked.client.get("/api/whatsapp").json()["linked"] is False
    assert other.delete("/api/whatsapp/link").json()["linked"] is False
    assert "sign in and connect" in linked.say(ASK)[0]


def test_strangers_and_guests_get_no_calls(chat, db):
    assert "sign in and connect" in chat.say(ASK, phone=STRANGER)[0]
    assert task_of(db) is None
    guest = TestClient(chat.client.app)
    guest.post("/api/auth/guest")
    assert guest.post("/api/whatsapp/link").status_code == 403


# ---- the webhook

def test_only_meta_can_post_messages(linked, db):
    payload = message(ASK)
    for wrong in ({"signature": "nonsense"}, {"secret": "other"}):
        assert post(linked.client, payload, **wrong).status_code == 404
    raw = json.dumps(payload).encode()
    signature = "sha256=" + hmac.new(b"app-secret", raw, hashlib.sha256).hexdigest()
    assert post(linked.client, message(ASK, STRANGER), signature=signature).status_code == 404  # changed after signing
    assert linked.client.post("/api/whatsapp/webhook", content=raw).status_code == 404
    assert task_of(db) is None


def test_meta_can_check_the_address_only_with_the_right_words(chat):
    ask = lambda words: chat.client.get("/api/whatsapp/webhook", params={  # noqa: E731
        "hub.mode": "subscribe", "hub.challenge": "1158201444", "hub.verify_token": words})
    assert ask("my-words").status_code == 200 and ask("my-words").text == "1158201444"
    assert ask("wrong").status_code == ask("").status_code == 404


def test_messages_for_another_number_and_delivery_reports_are_ignored(linked, db, caplog):
    other = message(ASK)
    other["entry"][0]["changes"][0]["value"]["metadata"]["phone_number_id"] = "999"
    report = message(ASK)
    value = report["entry"][0]["changes"][0]["value"]
    del value["messages"]
    value["statuses"] = [{"id": "w", "status": "failed", "errors": [{"code": 131047, "title": "Re-engagement message"}]}]
    assert post(linked.client, other).status_code == post(linked.client, report).status_code == 200
    assert task_of(db) is None and linked.sent == [] and "131047" in caplog.text


def test_several_messages_in_one_post_are_read_in_order(linked, db):
    payload = message("Ask the conductor when bus KA-01 reaches Guindy", mid="a", timestamp="1700000000")
    payload["entry"][0]["changes"][0]["value"]["messages"].append(
        message("98765 43210", mid="b", timestamp="1700000005")["entry"][0]["changes"][0]["value"]["messages"][0])
    post(linked.client, payload)
    assert len(db.scalars(select(Task)).all()) == 1 and "+919876543210" in linked.sent[-1][1]


def test_someone_whose_username_hides_their_number_can_use_it_too(chat, db, line):  # noqa: F811
    signup(chat.client)
    chat.say(code_message(chat.client), phone="IN.13491208655302741918")
    status = chat.client.get("/api/whatsapp").json()
    assert status["linked"] is True and status["phone"] is None
    chat.say(ASK, phone="IN.13491208655302741918")
    chat.say("yes", phone="IN.13491208655302741918")
    assert len(line.placed) == 1 and {p for p, _ in chat.sent} == {"IN.13491208655302741918"}


def test_a_repeated_message_is_acted_on_once(linked, db, line):  # noqa: F811
    linked.say(ASK, mid="same")
    assert linked.say(ASK, mid="same") == []
    assert len(db.scalars(select(Task)).all()) == 1
    linked.say("YES", mid="yes")
    linked.say("YES", mid="yes")
    assert len(line.placed) == 1


def test_whatsapp_is_off_without_its_settings(chat, monkeypatch):
    signup(chat.client)
    monkeypatch.setattr(config, "WHATSAPP_ON", False)
    assert chat.client.get("/api/whatsapp").json()["enabled"] is False
    assert chat.client.post("/api/whatsapp/link").status_code == 404
    assert post(chat.client, message("hi")).status_code == 404


# ---- a task, from the chat to the answer

def test_a_call_from_request_to_answer_without_opening_the_website(linked, db, fake, line):  # noqa: F811
    card, = linked.say(ASK)
    assert "+919876543210" in card and "approximate minutes" in card and "*YES*" in card
    assert line.placed == []  # nothing rings before the YES
    assert "Calling" in linked.say("Yes!")[0]
    assert line.placed[0]["phone"] == "+919876543210" and task_of(db).calls[-1].mode == "sarvam"
    fake.reviews.append(review(heard("arrival_minutes", "estimate", "about 20 minutes", 6)))
    before = len(linked.sent)
    finish(linked, db, connected())
    assert task_of(db).state == "COMPLETED"
    assert [(p, "summary in requester language" in t) for p, t in linked.sent[before:]] == [(ME, True)]
    with whatsapp.SessionLocal() as s:  # another pass sends nothing twice, and no text is kept
        worker.tick(s)
    assert len(linked.sent) == before + 1
    assert set(db.scalars(select(WhatsAppMessage.body))) == {""}


def test_the_worker_brings_the_answer_when_sarvam_never_pushes_it(linked, db, fake, line, monkeypatch):  # noqa: F811
    linked.say(ASK)
    linked.say("haan")
    fake.reviews.append(review(heard("arrival_minutes", "estimate", "about 20 minutes", 6)))
    line.fetched = connected()
    monkeypatch.setattr(worker, "now", lambda: now() + timedelta(seconds=30))
    monkeypatch.setattr(config, "CRON_SECRET", "s")
    before = len(linked.sent)
    r = TestClient(linked.client.app).get("/api/cron/tick", headers={"Authorization": "Bearer s"})
    assert r.status_code == 200 and task_of(db).state == "COMPLETED"
    assert len(linked.sent) == before + 1 and "summary" in linked.sent[-1][1]


def test_a_transcript_that_could_not_be_read_is_tried_again_with_the_website_closed(linked, db, fake, line, monkeypatch):  # noqa: F811,E501
    linked.say(ASK)
    linked.say("yes")
    line.fetched = connected()
    fake.reviews.append(review(heard("arrival_minutes", "estimate", "about 20 minutes", 6)))
    fake.fail_next = 3  # every attempt of the first reading fails
    before, real = len(linked.sent), now
    for minutes in (1, 3):
        for module in (worker, engine):
            monkeypatch.setattr(module, "now", lambda m=minutes: real() + timedelta(minutes=m))
        with whatsapp.SessionLocal() as s:
            worker.tick(s)
        assert (task_of(db).state == "COMPLETED") == (minutes == 3)
    assert len(linked.sent) == before + 1 and "summary" in linked.sent[-1][1]


def test_no_drops_the_call(linked, db, line):  # noqa: F811
    linked.say(ASK)
    assert "won't call" in linked.say("ના")[0]
    assert task_of(db).state == "CANCELLED" and line.placed == []


def test_anything_else_changes_the_plan_and_needs_a_new_yes(linked, db, line):  # noqa: F811
    linked.say(ASK)
    card, = linked.say("the number is 91234 56789, and speak Tamil")
    assert "+919123456789" in card and line.placed == []
    linked.say("ok")
    assert line.placed[0]["phone"] == "+919123456789"


def test_a_missing_number_is_asked_for(linked, db, line):  # noqa: F811
    assert "phone number" in linked.say("Ask the conductor when bus KA-01 reaches Guindy")[0]
    assert "still need the phone number" in linked.say("he is at the depot")[0]
    assert "+919876543210" in linked.say("98765-43210")[0]
    linked.say("yes")
    assert len(line.placed) == 1


def test_no_answer_offers_another_call_and_one_yes_is_enough(linked, db, line):  # noqa: F811
    linked.say(ASK)
    linked.say("yes")
    before = len(linked.sent)
    finish(linked, db, {"attempt_id": "att-1", "status": "no_answer"})
    assert "Call again?" in linked.sent[before][1] and len(linked.sent) == before + 1
    replies = linked.say("yes")
    assert len(line.placed) == 2 and len(replies) == 1 and "Calling" in replies[0]


def test_yes_with_two_calls_waiting_never_guesses(linked, db, line):  # noqa: F811
    linked.say(ASK)
    linked.say("yes")
    linked.say("Ask the plumber on 91234 56789 when he can come")
    finish(linked, db, {"attempt_id": "att-1", "status": "busy"})  # now both wait for a yes
    question, = linked.say("yes")
    assert "Which one?" in question and len(line.placed) == 1
    linked.say("yes 2")
    assert [p["phone"] for p in line.placed] == ["+919876543210", "+919123456789"]


def test_a_yes_sent_before_the_plan_was_does_not_approve_it(linked, db, line):  # noqa: F811
    linked.say(ASK)
    late = str(int(now().timestamp()) - 60)  # Meta delivers it only now, but it was sent a minute ago
    assert "*YES*" in linked.say("yes", timestamp=late)[0] and line.placed == []
    assert "Calling" in linked.say("yes")[0]


def test_greetings_yes_out_of_nowhere_and_media_make_no_task(linked, db):
    assert "Asha" in linked.say("Hi")[0]
    assert "Nothing is waiting" in linked.say("yes")[0]
    assert "only read text" in linked.say("", type="audio")[0]
    assert linked.say("", type="reaction") == []
    assert task_of(db) is None


# ---- never a rehearsal that waits forever

def test_when_no_real_call_is_left_the_chat_says_so(linked, db, line, monkeypatch):  # noqa: F811
    linked.say(ASK)
    monkeypatch.setattr(config, "REAL_CALLS_PER_USER", 0)
    assert "can't ring a real phone" in linked.say("yes")[0]
    linked.say("no")
    assert task_of(db).state == "CANCELLED"
    assert "used your 0 real calls" in linked.say("Ask the plumber on 91234 56789 when he can come")[0]
    assert len(db.scalars(select(Task)).all()) == 1 and line.placed == []


def test_a_saved_contact_is_never_called_as_a_rehearsal(linked, db, monkeypatch):
    user = db.scalar(select(User))
    user.approve_every_call = False
    db.add(Contact(user_id=user.id, name="Conductor", phone="+919876543210"))
    db.commit()
    task = engine.create_task(db, user, ASK, "gu-IN", channel="whatsapp")
    engine.resolve_contact(db, task, None, "9876543210")
    engine.begin_planning(db, task)
    monkeypatch.setattr(config, "REAL_CALLS_PER_USER", 0)
    engine.run_planning(db, task, user)
    db.commit()
    assert task.state == "NEEDS_HUMAN_HELP" and task.calls == []


def test_tasks_from_the_website_stay_off_whatsapp(linked, db):
    linked.client.post("/api/tasks", json={"request": ASK, "contact_phone": "9876543210"})
    assert task_of(db).state == "AWAITING_APPROVAL" and linked.sent == []


# ---- sending, and picking up what a cut-off request left behind

def test_messages_left_behind_are_picked_up_but_never_acted_on_twice(linked, db):
    long_ago = now() - timedelta(minutes=10)
    db.add_all([WhatsAppMessage(id="A", direction="in", phone=ME, body=ASK, status="running", attempts=1, claimed_at=long_ago),
                WhatsAppMessage(id="B", direction="in", phone=ME, body=ASK, status="working", attempts=1, claimed_at=long_ago),
                WhatsAppMessage(id="C", direction="in", phone=ME, body=ASK, status="running", attempts=3, claimed_at=long_ago)])
    db.commit()
    whatsapp.catch_up(db)
    db.expire_all()
    assert [db.get(WhatsAppMessage, i).status for i in "ABC"] == ["done", "done", "failed"]
    assert len(db.scalars(select(Task)).all()) == 1


def test_a_message_waits_while_an_earlier_one_is_still_being_read(linked, db):
    db.add(WhatsAppMessage(id="A", direction="in", phone=ME, body="", status="working", claimed_at=now()))
    db.commit()
    assert linked.say("Hi", mid="B") == []
    db.get(WhatsAppMessage, "A").status = "done"
    db.commit()
    whatsapp.run_inbox(ME)
    assert len(linked.sent) == 1


@pytest.mark.parametrize("status,code,tries,left", [
    (429, 130429, 2, "pending"), (400, 131056, 2, "pending"), (503, 2, 2, "pending"),
    (400, 131030, 1, "failed"), (401, 190, 1, "failed")])
def test_a_refused_message_is_retried_only_when_that_can_help(chat, db, monkeypatch, caplog, status, code, tries, left):
    posts = []
    monkeypatch.setattr(whatsapp, "send", REAL_SEND)
    monkeypatch.setattr(httpx, "post", lambda url, **kw: posts.append((url, kw)) or httpx.Response(
        status, json={"error": {"code": code, "message": "no"}}))
    db.add(WhatsAppMessage(id="O", direction="out", phone=ME, body="x" * 5000))
    db.commit()
    whatsapp.deliver(db)
    db.expire_all()
    assert len(posts) == tries and db.get(WhatsAppMessage, "O").status == left
    url, sent = posts[0]
    assert url.endswith("/106/messages") and sent["headers"]["Authorization"] == "Bearer tok"
    assert sent["json"]["to"] == ME[1:] and len(sent["json"]["text"]["body"]) <= 4096
    assert ("expired" in caplog.text) == (code == 190) and "tok" not in caplog.text.replace("WHATSAPP_TOKEN", "").split()


def test_a_hidden_number_is_answered_by_metas_id(monkeypatch):
    posts = []
    monkeypatch.setattr(httpx, "post", lambda url, **kw: posts.append(kw["json"]) or httpx.Response(200, json={}))
    REAL_SEND("IN.134", "hi")
    assert posts[0]["recipient"] == "IN.134" and "to" not in posts[0]


@pytest.mark.parametrize("text,phone", [
    ("call 98765 43210 now", "+919876543210"), ("+91 98765-43210", "+919876543210"), ("09876543210", "+919876543210"),
    ("at 5 9876543210", "+919876543210"), ("9198765432", "+919198765432"), ("+1 415 523 8886", None),
    ("9876543210 or 9123456789", None), ("bus 21G at 10:30", None), ("987654321", None)])
def test_phone_numbers_are_read_by_rule(text, phone):
    assert whatsapp._phone_in(text) == phone
