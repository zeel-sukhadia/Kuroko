"""Real phone calls through Sarvam Voice Agents: placing the call, receiving its result, reading the transcript.
No network: the request to Sarvam and both models are faked."""
import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import config, engine, voice, worker
from app.db import Contact, Job, Notification, now
from conftest import make_task, plan

ARRIVAL = "arrival_minutes"
TALK = [
    {"role": "agent", "en_text": "Hello, I am an AI assistant calling for Asha about bus KA-01. Is now a good time?"},
    {"role": "user", "en_text": "Yes, tell me."},
    {"role": "agent", "en_text": "When will the bus reach Guindy?"},
    {"role": "user", "en_text": "It is nearby."},
    {"role": "agent", "en_text": "About how many minutes from now?"},
    {"role": "user", "en_text": "About twenty minutes."},
    {"role": "agent", "en_text": "So about twenty minutes to Guindy. Is that right?"},
    {"role": "user", "en_text": "Yes, correct."},
]


def connected(talk=TALK, **kw):
    return {"attempt_id": "att-1", "status": "connected", "duration": 48.0, "interaction_id": "i/1",
            "failure_reason": None, "final_agent_variables": {}, "interaction_transcript": talk, **kw}


def review(*updates, **kw):
    return {"updates": list(updates), **kw}


def heard(key, status, value=None, line=None, **kw):
    return {"key": key, "status": status, "value": value, "evidence": value, "line": line, **kw}


@pytest.fixture
def line(monkeypatch):
    """A connected phone line: every call Kuroko places is recorded here instead of ringing anyone."""
    class Line:
        placed, error, asked, fetched = [], None, [], None

        def place(self, call_id, phone, language, variables, opening=None):
            if self.error:
                raise self.error
            self.placed.append({"call_id": call_id, "phone": phone, "language": language,
                                "variables": variables, "opening": opening})
            return "att-1"

        def fetch_result(self, attempt_id, placed_at):
            """What Sarvam answers when Kuroko asks how the call went: nothing yet, a result, or an error."""
            self.asked.append(attempt_id)
            if isinstance(self.fetched, Exception):
                raise self.fetched
            return self.fetched
    ln = Line()
    ln.placed, ln.asked = [], []
    monkeypatch.setattr(config, "TELEPHONY_MODE", "sarvam")
    monkeypatch.setattr(config, "VOICE_API_KEY", "voice-key")
    monkeypatch.setattr(config, "PUBLIC_BASE_URL", "https://kuroko.example")
    monkeypatch.setattr(voice, "place", ln.place)
    monkeypatch.setattr(voice, "fetch_result", ln.fetch_result)
    return ln


def ringing(db, user, fake, **kw):
    task = make_task(db, user, **kw)
    plan(db, task, user)
    assert task.state == "CALLING", task.status_detail
    return task


def result(db, task, user, payload):
    reading = engine.live_result(db, task, user, engine.active_call(task), payload)
    db.commit()
    if reading:
        engine.read_live_call(db, task, user)
        db.commit()


# ---- placing the call

def test_an_approved_call_is_handed_to_sarvam_with_the_plan(db, user, fake, line):
    task = ringing(db, user, fake)
    call = task.calls[-1]
    assert call.mode == "sarvam" and call.status == "in_progress" and engine.live_phase(task) == "calling"
    assert "phone" in task.status_detail and "Rehearsal" not in task.status_detail
    assert task.turns == []  # nothing is invented: the words come back from the phone line
    sent = line.placed[0]
    assert sent["phone"] == "+919876543210" and sent["language"] == "ta-IN" and sent["call_id"] == call.id
    assert sent["opening"].startswith("[agent] Greet")  # Kuroko's own first line: an AI, calling for Asha
    v = sent["variables"]
    assert v["requester_name"] == "Asha" and v["call_language"] == "Tamil" and v["call_kind"] == "first call"
    assert v["questions"] == "1. approximate minutes until the bus reaches Guindy"
    assert v["goal"] == fake.plan["goal"] and v["allowed_commitments"] == "none"
    assert task.checkpoint["live"]["attempt_id"] == "att-1"
    assert db.scalar(select(Job).where(Job.task_id == task.id, Job.kind == "call_timeout")).status == "pending"


def test_the_same_request_never_rings_twice(db, user, fake, line):
    task = ringing(db, user, fake)
    assert engine.place_call(db, task, user, "first", None, task.calls[0].idempotency_key) is task.calls[0]
    with pytest.raises(engine.EngineError):
        engine.place_call(db, task, user, "first", None, "another-key")  # one call at a time
    assert len(line.placed) == 1


def test_a_call_sarvam_refuses_is_reported_with_the_reason(db, user, fake, line):
    line.error = voice.ProviderError("sarvam-voice", "the Voice Agents API key was rejected", status=401)
    task = make_task(db, user)
    plan(db, task, user)
    assert task.state == "WAITING_RETRY" and task.calls[-1].status == "failed"
    assert "API key was rejected" in task.status_detail and not engine.active_call(task)


def test_a_request_with_no_reply_keeps_waiting_and_then_gives_up(db, user, fake, line):
    line.error = voice.Unconfirmed("sarvam-voice", "no reply from Sarvam (ReadTimeout)")
    task = make_task(db, user)
    plan(db, task, user)
    assert task.state == "CALLING" and engine.live_phase(task) == "calling"  # it may be ringing
    assert not engine.settle_live_call(db, task, user)
    task.calls[-1].created_at = now() - engine.timedelta(minutes=config.VOICE_RESULT_TIMEOUT_MINUTES + 1)
    assert engine.settle_live_call(db, task, user)
    assert task.state == "WAITING_RETRY" and "no result came back" in task.status_detail


# ---- the result

def test_a_finished_call_is_read_scored_and_reported(db, user, fake, line, monkeypatch):
    task = ringing(db, user, fake)
    fake.reviews.append(review(heard(ARRIVAL, "confirmed", "about 20 minutes", line=6),
                               asked_again=[5], read_back=7, signals={"readback_confirmed": True}))
    asked = []

    def prism(state, questions):
        asked.append((state, questions))
        return {ARRIVAL: {"probabilities": {"confirmed": 0.2, "estimate": 0.7, "uncertain": 0.1, "refused": 0,
                                            "not_addressed": 0}}}
    monkeypatch.setattr(engine.sarvam, "decide", prism)
    result(db, task, user, connected())

    assert task.state == "COMPLETED" and task.calls[-1].status == "completed" and not engine.active_call(task)
    item = task.required_info[0]
    assert item["status"] == "estimate" and item["value"] == "about 20 minutes"  # Prism: approximate, not exact
    assert item["confidence"] == 0.9 and item["evidence"] == "About twenty minutes."  # their words, not a retelling
    assert "THEM: About twenty minutes." in asked[0][0]["phone_call"]
    assert "7. ASSISTANT: So about twenty minutes" in fake.reviewed["transcript"]
    assert [t.speaker for t in task.turns] == ["agent", "recipient"] * 4
    assert [t.intent for t in task.turns if t.speaker == "agent"] == ["open", "ask", "clarify", "verify"]
    assert "rehearsal" not in fake.summaries[-1].lower()  # the summary no longer says the call was a rehearsal

    r = engine.call_report(task)
    assert r["mode"] == "sarvam" and r["seconds"] == 48 and r["connected"] == 1
    assert r["answers"] == {"total": 1, "confirmed": 0, "estimate": 1, "open": 0, "skipped": 0}
    assert r["asked_again"] == 1 and r["read_back"] is True and r["confidence"] == 0.9
    assert r["language"] == {"start": "ta-IN", "end": "ta-IN"}  # the English transcript is not the language spoken
    tl = r["timeline"]
    assert tl["estimated"] is True and tl["seconds"] == 48.0
    assert [m["kind"] for m in tl["marks"]] == ["asked_again", "answer", "read_back"]
    assert [p["grade"] for p in tl["parts"]] == ["talk", "talk", "approximate", "talk"]
    assert db.scalar(select(Job).where(Job.kind == "call_timeout")).status == "cancelled"
    assert db.scalars(select(Notification)).all()[-1].kind == "answer_received"


def test_an_answer_only_the_assistant_said_is_dropped(db, user, fake, line, monkeypatch):
    task = ringing(db, user, fake)
    fake.reviews.append(review(heard(ARRIVAL, "confirmed", "20 minutes", line=2)))
    monkeypatch.setattr(engine.sarvam, "decide", lambda s, q: {ARRIVAL: {"probabilities": {
        "confirmed": 0.1, "estimate": 0.1, "uncertain": 0.1, "refused": 0, "not_addressed": 0.7}}})
    result(db, task, user, connected(TALK[:2]))
    assert task.required_info[0]["status"] == "unknown" and task.required_info[0]["value"] is None
    assert task.state == "NEEDS_HUMAN_HELP" and "not answered" in task.status_detail
    assert len(task.turns) == 2  # the conversation is kept for the requester to read


def test_no_answer_and_busy_cost_nothing_and_can_be_retried(db, user, fake, line):
    task = ringing(db, user, fake)
    result(db, task, user, {"attempt_id": "att-1", "status": "no_answer", "duration": None,
                            "interaction_transcript": None})
    assert task.state == "WAITING_RETRY" and task.calls[-1].status == "no_answer" and task.turns == []
    engine.retry(db, task, user)
    assert task.state == "CALLING" and len(line.placed) == 2 and line.placed[1]["variables"]["call_kind"] == "callback"
    result(db, task, user, {"status": "failed", "failure_reason": "vobiz: Phone number is registered under TRAI NDNC"})
    assert task.calls[-1].status == "failed" and "TRAI NDNC" in task.status_detail
    assert task.calls[-1].failure_reason.startswith("vobiz")


def test_a_callback_asks_only_what_is_still_open(db, user, fake, line, monkeypatch):
    fake.plan["required_information"].append({"key": "platform", "description": "which platform it stops at"})
    task = ringing(db, user, fake)
    monkeypatch.setattr(engine.sarvam, "decide", lambda s, q: {k: {"probabilities": {
        "confirmed": 0.9, "estimate": 0.05, "uncertain": 0.05, "refused": 0, "not_addressed": 0}} for k in q})
    fake.reviews.append(review(heard(ARRIVAL, "confirmed", "20 minutes", line=6),
                               promise="Will call back with the platform", promised_at=(now() + engine.timedelta(hours=1)).isoformat()))
    result(db, task, user, connected())
    assert task.state == "WAITING_FOLLOW_UP" and task.follow_up_reason == "Will call back with the platform"
    assert [i["status"] for i in task.required_info] == ["confirmed", "unanswered"]


def test_a_cut_off_reply_from_the_model_is_asked_again_at_once(db, user, fake, line):
    task = ringing(db, user, fake)
    fake.fail_next = 2
    fake.reviews.append(review(heard(ARRIVAL, "estimate", "about 20 minutes", line=6)))
    result(db, task, user, connected())
    assert task.state == "COMPLETED" and task.required_info[0]["value"] == "about 20 minutes"


def test_the_review_can_only_name_the_questions_of_this_task():
    schema = engine.review_schema(["arrival_minutes", "platform"])
    assert schema.__name__ == "CallReview" and issubclass(schema, engine.CallReview)
    ok = schema.model_validate({"updates": [{"key": "platform", "status": "confirmed", "value": "2"}]})
    assert ok.updates[0].key == "platform"
    with pytest.raises(ValueError):
        schema.model_validate({"updates": [{"key": "platfrom", "status": "confirmed", "value": "2"}]})


def test_a_clear_no_counts_as_an_answer(db, user, fake, line, monkeypatch):
    fake.plan["required_information"].append({"key": "how_to_book", "description": "how to book a seat"})
    task = ringing(db, user, fake)
    monkeypatch.setattr(engine.sarvam, "decide", lambda s, q: {k: (
        {"noul": 0.9} if v["type"] == "noul" else
        {"probabilities": {"confirmed": 0.95, "estimate": 0, "uncertain": 0.05, "refused": 0, "not_addressed": 0}})
        for k, v in q.items()})
    fake.reviews.append(review(heard(ARRIVAL, "confirmed", "No: the bus is cancelled today", line=2),
                               heard("how_to_book", "skipped", line=2)))
    result(db, task, user, connected(TALK[:2]))
    assert task.state == "COMPLETED"
    assert [(i["status"], i["value"]) for i in task.required_info] == [
        ("confirmed", "No: the bus is cancelled today"), ("skipped", None)]
    assert engine.call_report(task)["answers"] == {"total": 1, "confirmed": 1, "estimate": 0, "open": 0, "skipped": 1}


def test_they_ask_not_to_be_called_again(db, user, fake, line):
    task = ringing(db, user, fake)
    fake.reviews.append(review(signals={"do_not_call": True}))
    result(db, task, user, connected(TALK[:2]))
    assert task.state == "NEEDS_HUMAN_HELP" and task.calls[-1].status == "ended"
    assert db.get(Contact, task.contact_id).opted_out
    with pytest.raises(engine.EngineError):
        engine.place_call(db, task, user, "retry", None, "again")


def test_a_request_to_agree_to_something_goes_back_to_the_requester(db, user, fake, line, monkeypatch):
    task = ringing(db, user, fake)
    monkeypatch.setattr(engine.sarvam, "decide", lambda s, q: {k: {"probabilities": {
        "confirmed": 0.9, "estimate": 0.05, "uncertain": 0.05, "refused": 0, "not_addressed": 0}} for k in q})
    fake.reviews.append(review(heard(ARRIVAL, "confirmed", "20 minutes", line=6),
                               signals={"commitment_requested": "pay Rs 50 to hold the seat"}))
    result(db, task, user, connected())
    assert task.state == "AWAITING_APPROVAL" and task.pending_commitment == "pay Rs 50 to hold the seat"
    assert len(line.placed) == 1  # nothing more is dialled until the requester approves


def test_the_language_they_spoke_is_remembered(db, user, fake, line):
    task = ringing(db, user, fake)
    fake.reviews.append(review(heard(ARRIVAL, "estimate", "about 20 minutes", line=6)))
    result(db, task, user, connected(final_agent_variables={"spoken_language": "Hindi"}))
    assert task.recipient_language == "hi-IN" and db.get(Contact, task.contact_id).language == "hi-IN"
    assert engine.call_report(task)["language"]["end"] == "hi-IN"


def test_a_transcript_the_model_cannot_read_is_kept_and_tried_again(db, user, fake, line):
    task = ringing(db, user, fake)
    fake.fail_next = 3  # one reading asks the model up to three times
    result(db, task, user, connected())
    assert fake.fail_next == 0 and task.state == "CALLING" and engine.live_phase(task) == "reading"
    assert len(task.turns) == 8
    assert not engine.settle_live_call(db, task, user)  # the first reading is given time to finish
    engine._set_live(task, review_at=(now() - engine.timedelta(minutes=5)).isoformat())
    fake.reviews.append(review(heard(ARRIVAL, "estimate", "about 20 minutes", line=6)))
    assert engine.settle_live_call(db, task, user)
    assert task.state == "COMPLETED" and task.required_info[0]["status"] == "estimate" and len(task.turns) == 8


def test_after_several_failed_readings_the_requester_gets_the_conversation(db, user, fake, line):
    task = ringing(db, user, fake)
    fake.fail_next = engine.REVIEW_TRIES * 3
    result(db, task, user, connected())
    for _ in range(engine.REVIEW_TRIES - 1):
        engine._set_live(task, review_at=(now() - engine.timedelta(minutes=5)).isoformat())
        engine.settle_live_call(db, task, user)
        db.commit()
    assert task.state == "NEEDS_HUMAN_HELP" and "could not read it" in task.status_detail
    assert task.calls[-1].status == "completed" and len(task.turns) == 8 and not engine.active_call(task)


def test_cancelling_stops_waiting_and_a_late_result_is_ignored(db, user, fake, line):
    task = ringing(db, user, fake)
    said = len(fake.composed)
    engine.cancel(db, task, user)
    assert task.state == "CANCELLED" and task.calls[-1].status == "ended" and task.turns == []
    assert len(fake.composed) == said  # no goodbye is written for a phone Kuroko cannot speak on
    assert "live" not in task.checkpoint


def test_the_worker_gives_up_on_a_result_that_never_comes(db, user, fake, line):
    task = ringing(db, user, fake)
    db.commit()
    job = db.scalar(select(Job).where(Job.kind == "call_timeout"))
    job.run_at = now() - engine.timedelta(seconds=1)
    task.calls[-1].created_at = now() - engine.timedelta(minutes=config.VOICE_RESULT_TIMEOUT_MINUTES + 1)
    db.commit()
    worker.process_jobs(db)
    assert task.state == "WAITING_RETRY" and task.calls[-1].status == "failed"


# ---- fetching the result (no public address needed)

FETCHED = {"attempt_id": "att-1", "status": "connected", "duration": 48.0, "interaction_id": "20261227/abc",
           "failure_reason": None, "final_agent_variables": {}, "language_name": "Tamil",
           "ended_at": "2026-12-27T06:30:00+00:00",
           "interaction_transcript": [
               {"role": "agent", "text": "வணக்கம், பஸ் எப்போது கிண்டி வரும்?", "language": "Tamil"},
               {"role": "user", "text": "இருபது நிமிடத்தில்.", "language": "Tamil"},
               {"role": "agent", "text": "Thank you, goodbye.", "language": "Tamil"}]}


def test_kuroko_asks_sarvam_for_the_result_while_the_call_is_out(db, user, fake, line):
    task = ringing(db, user, fake)
    assert not engine.settle_live_call(db, task, user) and line.asked == ["att-1"]  # still out
    assert not engine.settle_live_call(db, task, user) and line.asked == ["att-1"]  # not asked again so soon
    engine._set_live(task, polled_at=(now() - engine.timedelta(seconds=engine.POLL_SECONDS + 1)).isoformat())
    line.fetched = FETCHED
    fake.reviews.append(review(heard(ARRIVAL, "estimate", "about 20 minutes", line=2)))
    assert engine.settle_live_call(db, task, user) and engine.needs_reading(task)
    assert engine.live_phase(task) == "reading" and line.asked == ["att-1", "att-1"]
    assert [(t.speaker, t.language) for t in task.turns] == [
        ("agent", "ta-IN"), ("recipient", "ta-IN"), ("agent", "en-IN")]  # the words as spoken, each in its language
    engine.read_live_call(db, task, user)
    call = task.calls[-1]
    assert task.state == "COMPLETED" and task.required_info[0]["value"] == "about 20 minutes"
    assert call.ended_at.isoformat().startswith("2026-12-27T06:30:00")  # Sarvam's own end time, to the second
    assert (call.ended_at - call.created_at).total_seconds() == 48
    assert engine.call_report(task)["language"] == {"start": "ta-IN", "end": "ta-IN"}
    assert not engine.settle_live_call(db, task, user) and len(line.asked) == 2  # nothing left to ask about


def test_a_fetched_no_answer_ends_the_wait(db, user, fake, line):
    task = ringing(db, user, fake)
    line.fetched = {"attempt_id": "att-1", "status": "no_answer", "duration": 0, "failure_reason": None,
                    "interaction_transcript": []}
    assert engine.settle_live_call(db, task, user)
    assert task.state == "WAITING_RETRY" and task.calls[-1].status == "no_answer" and not engine.needs_reading(task)


def test_a_failed_look_is_noted_and_the_wait_goes_on(db, user, fake, line):
    task = ringing(db, user, fake)
    line.fetched = voice.ProviderError("sarvam-voice", "HTTP 503")
    assert engine.settle_live_call(db, task, user)  # the note is new
    assert task.state == "CALLING" and engine.live_phase(task) == "calling"
    assert [e.detail["reason"] for e in task.events if e.kind == "call_check_failed"] == ["HTTP 503"]


def test_the_worker_finishes_a_call_when_nobody_has_the_app_open(db, user, fake, line):
    task = ringing(db, user, fake)
    db.commit()

    def due():
        job = db.scalar(select(Job).where(Job.kind == "call_check", Job.status == "pending"))
        job.run_at = now() - engine.timedelta(seconds=1)
        db.commit()
    due()
    worker.process_jobs(db)  # still out: the worker books another look
    assert task.state == "CALLING" and line.asked == ["att-1"]
    assert db.scalar(select(Job).where(Job.kind == "call_check", Job.status == "pending")).dedupe_key.endswith(":check:2")
    engine._set_live(task, polled_at=None)
    line.fetched = FETCHED
    fake.reviews.append(review(heard(ARRIVAL, "estimate", "about 20 minutes", line=2)))
    due()
    worker.process_jobs(db)
    assert task.state == "COMPLETED" and task.required_info[0]["value"] == "about 20 minutes"
    assert db.scalars(select(Job).where(Job.kind.in_(engine.WAITING_JOBS), Job.status == "pending")).all() == []
    assert db.scalars(select(Notification).where(Notification.title == "Result ready")).all()


def test_a_line_with_no_language_name_is_in_the_language_of_the_call(db, user, fake, line):
    task = ringing(db, user, fake)
    fake.reviews.append(review(heard(ARRIVAL, "estimate", "about 20 minutes", line=2)))
    result(db, task, user, {"attempt_id": "att-1", "status": "connected", "duration": 30, "language_name": "Gujarati",
                            "interaction_transcript": [
                                {"role": "agent", "text": "નમસ્તે", "language": "Gujarati"},
                                {"role": "user", "text": "વીસ મિનિટમાં.", "language": "UNKNOWN"},
                                {"role": "user", "text": "Twenty minutes.", "language": "UNKNOWN"}]})
    assert [t.language for t in task.turns] == ["gu-IN", "gu-IN", "en-IN"]


def test_the_screen_stops_saying_on_the_phone_as_soon_as_they_hang_up(db, user, fake, line):
    task = ringing(db, user, fake)
    db.commit()
    hung_up = (now() - engine.timedelta(seconds=3)).isoformat()
    line.fetched = {"attempt_id": "att-1", "status": "connected", "wrapping_up": True, "ended_at": hung_up}
    assert engine.settle_live_call(db, task, user) is True  # Sarvam: the call ended, the transcript is not ready
    assert task.state == "CALLING" and engine.live_phase(task) == "reading" and task.turns == []
    assert engine._live(task)["hung_up_at"] == hung_up and not engine.needs_reading(task)
    engine._set_live(task, polled_at=None)
    engine.settle_live_call(db, task, user)  # asked again, still not ready: noted once only
    assert [e.kind for e in task.events].count("call_hung_up") == 1
    job = db.scalar(select(Job).where(Job.kind == "call_check", Job.status == "pending"))
    job.run_at = now() - engine.timedelta(seconds=1)
    engine._set_live(task, polled_at=None)
    db.commit()
    worker.process_jobs(db)  # the worker keeps looking until the transcript is there
    assert db.scalar(select(Job).where(Job.kind == "call_check", Job.status == "pending")).dedupe_key.endswith(":check:2")
    engine._set_live(task, polled_at=None)
    line.fetched = FETCHED
    fake.reviews.append(review(heard(ARRIVAL, "estimate", "about 20 minutes", line=2)))
    assert engine.settle_live_call(db, task, user) and engine.needs_reading(task)
    engine.read_live_call(db, task, user)
    assert task.state == "COMPLETED" and task.required_info[0]["value"] == "about 20 minutes"


def test_app_replies_are_refused_on_a_real_call(db, user, fake, line):
    task = ringing(db, user, fake)
    with pytest.raises(engine.EngineError, match="real phone call"):
        engine.recipient_says(db, task, user, task.calls[-1].id, "about 20 minutes", "key-12345")


# ---- the request to Sarvam

def test_the_request_to_sarvam_has_the_documented_shape(monkeypatch):
    for name, value in {"VOICE_API_KEY": "voice-key", "VOICE_ORG_ID": "org1", "VOICE_WORKSPACE_ID": "ws1",
                        "VOICE_APP_ID": "kuroko-caller", "VOICE_APP_VERSION": 3, "VOICE_CONNECTION_ID": "conn1",
                        "VOICE_NUMBER": "+918040000000", "PUBLIC_BASE_URL": "https://kuroko.example",
                        "VOICE_WEBHOOK_SECRET": "s3cret"}.items():
        monkeypatch.setattr(config, name, value)
    sent = {}

    class Reply:
        status_code = 200

        def json(self):
            return {"attempt_id": "att-9"}

    def post(url, **kw):
        sent.update(url=url, **kw)
        return Reply()
    monkeypatch.setattr(httpx, "post", post)
    assert voice.place("call1", "+919876543210", "gu-IN", {"goal": "g"}, "નમસ્તે") == "att-9"
    assert sent["url"] == "https://apps.sarvam.ai/api/outbounds/v1/orgs/org1/workspaces/ws1/outbounds"
    assert sent["headers"] == {"X-API-Key": "voice-key"}
    assert sent["json"] == {
        "app_config": {"app_id": "kuroko-caller", "app_version": 3,
                       "connection_config": {"connection_id": "conn1", "agent_phone_number": "+918040000000"},
                       "agent_variables": {"goal": "g"},
                       "app_overrides": {"initial_language_name": "Gujarati", "initial_bot_message": "નમસ્તે"}},
        "user_config": {"user_phone_number": "+919876543210"},
        "webhook_config": {"url": f"https://kuroko.example/api/voice/result/call1/{voice.signature('call1')}",
                           "metadata": {"call_id": "call1"}}}
    assert "s3cret" not in sent["json"]["webhook_config"]["url"] and "voice-key" not in str(sent["json"])

    Reply.status_code = 422
    Reply.json = lambda self: {"detail": [{"loc": ["body", "app_config", "app_version"], "msg": "Input should be a valid integer"}]}
    with pytest.raises(voice.ProviderError, match="app_version: Input should be a valid integer") as e:
        voice.place("call1", "+919876543210", "gu-IN", {})
    assert not isinstance(e.value, voice.Unconfirmed)

    def refused(details):  # the shape Sarvam's outbound API answers with (seen 29 Dec 2026)
        Reply.json = lambda self: {"error": {"message": "(422) Invalid Parameter", "type": "invalid_parameter",
                                             "code": 422, "data": {"details": details}}}
        with pytest.raises(voice.ProviderError) as e:
            voice.place("call1", "+919876543210", "gu-IN", {})
        return e.value.message
    assert refused("app_config.app_version: Input should be greater than or equal to 1") == \
        "HTTP 422: app_config.app_version: Input should be greater than or equal to 1"
    said = refused("app_config.connection_config.agent_phone_number: Invalid phone number format: `918040000000`")
    assert "SARVAM_VOICE_NUMBER" in said and "918040000000" in said
    assert "the number to call" in refused("user_config.user_phone_number: Invalid phone number format: `+911`")
    Reply.json = lambda self: {"error": {"message": "(422) Invalid Parameter"}}
    with pytest.raises(voice.ProviderError, match=r"HTTP 422: \(422\) Invalid Parameter"):
        voice.place("call1", "+919876543210", "gu-IN", {})
    Reply.json = lambda self: ["not", "an", "object"]
    with pytest.raises(voice.ProviderError, match=r"^sarvam-voice.*HTTP 422$|HTTP 422$"):
        voice.place("call1", "+919876543210", "gu-IN", {})

    def timeout(url, **kw):
        raise httpx.ReadTimeout("slow")
    monkeypatch.setattr(httpx, "post", timeout)
    with pytest.raises(voice.Unconfirmed):  # it may have rung: never treated as a clean failure
        voice.place("call1", "+919876543210", "gu-IN", {})

    Reply.status_code, Reply.json = 200, lambda self: {"attempt_id": "att-9"}
    monkeypatch.setattr(httpx, "post", post)
    monkeypatch.setattr(config, "PUBLIC_BASE_URL", "")  # a laptop: Sarvam cannot reach it, so no address is sent
    voice.place("call1", "+919876543210", "gu-IN", {})
    assert "webhook_config" not in sent["json"]


def test_fetching_a_result_from_sarvam(monkeypatch):
    for name, value in {"VOICE_API_KEY": "voice-key", "VOICE_ORG_ID": "org1", "VOICE_WORKSPACE_ID": "ws1",
                        "VOICE_APP_ID": "kuroko-caller"}.items():
        monkeypatch.setattr(config, name, value)
    base = "https://apps.sarvam.ai/api/analytics/v1/org1/ws1/kuroko-caller"
    placed = now() - engine.timedelta(minutes=2)
    asked, pages = [], {}

    class Reply:
        def __init__(self, status, body):
            self.status_code, self.body = status, body

        def json(self):
            return self.body

    def get(url, params=None, headers=None, timeout=None):
        asked.append((url, params))
        assert headers == {"X-API-Key": "voice-key"}
        page = pages[url.removeprefix(base + "/")]
        return page(params) if callable(page) else Reply(200, page)
    monkeypatch.setattr(httpx, "get", get)

    def attempt(**kw):
        return {"items": [{"attempt_id": "other"}, {"attempt_id": "att-1", "failure_reason": "NO_FAILURE_REASON",
                                                    "duration_in_seconds": 0, **kw}]}
    pages["attempts"] = {"items": []}
    assert voice.fetch_result("att-1", placed) is None  # Sarvam has not listed it yet
    url, params = asked[0]
    assert url == base + "/attempts" and params["limit"] == 50
    assert params["start_datetime"] < params["end_datetime"] and "+" not in params["start_datetime"]
    assert '"field": "attempt_id"' in params["filter_conditions"] and '"value": "att-1"' in params["filter_conditions"]

    pages["attempts"] = attempt(connectivity_status="no_answer")
    assert voice.fetch_result("att-1", placed) == {
        "attempt_id": "att-1", "status": "no_answer", "duration": 0, "interaction_id": None,
        "final_agent_variables": None, "failure_reason": None, "language_name": None, "interaction_transcript": []}
    pages["attempts"] = attempt(connectivity_status="failed", failure_reason="vobiz: number is on the DND list")
    assert voice.fetch_result("att-1", placed)["failure_reason"] == "vobiz: number is on the DND list"

    pages["attempts"] = attempt(connectivity_status="connected", interaction_id="20261227/abc")
    assert voice.fetch_result("att-1", placed) is None  # no end time: they are still talking
    ended = (now() - engine.timedelta(seconds=20)).replace(tzinfo=None).isoformat()  # UTC with no offset
    pages["attempts"] = attempt(connectivity_status="connected", interaction_id="20261227/abc", end_datetime=ended,
                                duration_in_seconds=48.5, language_name="Tamil", agent_variables={"spoken_language": "Tamil"})
    pages["transcripts/20261227/abc"] = {"interaction_id": "20261227/abc", "messages": []}
    assert voice.fetch_result("att-1", placed) == {  # it just ended: the transcript is not written yet
        "attempt_id": "att-1", "status": "connected", "wrapping_up": True, "ended_at": ended + "+00:00"}
    pages["transcripts/20261227/abc"] = {"messages": [
        {"turn_id": 2, "role": "user", "content": "இருபது நிமிடத்தில்.", "language_name": "Tamil"},
        {"turn_id": 1, "role": "assistant", "content": "வணக்கம்", "language_name": "Tamil"}]}
    got = voice.fetch_result("att-1", placed)
    assert got["status"] == "connected" and got["duration"] == 48.5 and got["language_name"] == "Tamil"
    assert got["ended_at"] == ended + "+00:00" and got["final_agent_variables"] == {"spoken_language": "Tamil"}
    assert got["interaction_transcript"] == [{"role": "agent", "text": "வணக்கம்", "language": "Tamil"},
                                             {"role": "user", "text": "இருபது நிமிடத்தில்.", "language": "Tamil"}]

    pages["attempts"] = attempt(connectivity_status="ringing")
    assert voice.fetch_result("att-1", placed) is None  # a status Kuroko does not know: wait
    late = voice.fetch_result("att-1", now() - engine.timedelta(minutes=11))
    assert late["status"] == "failed" and late["failure_reason"] == "Sarvam reported: ringing"

    def no_filter(params):  # a Sarvam that does not know the filter: Kuroko looks through the range itself
        return Reply(422, {"detail": "unknown field"}) if "filter_conditions" in params else \
            Reply(200, attempt(connectivity_status="busy"))
    pages["attempts"] = no_filter
    assert voice.fetch_result("att-1", placed)["status"] == "busy"
    pages["attempts"] = lambda params: Reply(401, {})
    with pytest.raises(voice.ProviderError, match="key was rejected"):
        voice.fetch_result("att-1", placed)


def test_every_kuroko_language_can_start_a_call():
    from app.sarvam import LANGUAGES
    assert set(voice.LANGUAGE_NAMES) == set(LANGUAGES)


def test_the_calling_number_is_put_right_however_it_was_typed():
    for typed in ("+918040000000", "918040000000", "8040000000", "+91 80400 00000", '"+918040000000"',
                  "+91-8040-000000", "08040000000", " +918040000000 "):
        assert config._indian_number(typed) == "+918040000000", typed
    assert config._indian_number("") == ""
    assert config._indian_number("+14155550100") == "+14155550100"  # not Indian: left for Sarvam to judge


def test_the_line_is_real_only_when_every_setting_is_there(monkeypatch):
    names = ["VOICE_API_KEY", "VOICE_ORG_ID", "VOICE_WORKSPACE_ID", "VOICE_APP_ID", "VOICE_CONNECTION_ID",
             "VOICE_NUMBER"]
    monkeypatch.setattr(config, "PUBLIC_BASE_URL", "")  # optional: Kuroko fetches results when Sarvam can't push them
    for n in names:
        monkeypatch.setattr(config, n, "x")
    monkeypatch.setattr(config, "VOICE_APP_VERSION", 1)
    monkeypatch.delenv("TELEPHONY_MODE", raising=False)
    assert config._telephony_mode() == "sarvam"
    monkeypatch.setenv("TELEPHONY_MODE", "simulated")
    assert config._telephony_mode() == "simulated"  # rehearsals can always be forced
    monkeypatch.delenv("TELEPHONY_MODE")
    monkeypatch.setattr(config, "VOICE_NUMBER", "")
    assert config._telephony_mode() == "simulated"


# ---- the address Sarvam reports to

@pytest.fixture
def client(db):
    from app.main import app
    return TestClient(app)


def _calling(client, fake):
    client.post("/api/auth/register", json={"email": "live@x.com", "password": "password123"})
    client.patch("/api/me", json={"language": "gu-IN", "display_name": "Asha", "approve_every_call": True})
    tid = client.post("/api/tasks", json={"request": "Ask the conductor when bus 21G reaches Guindy",
                                          "contact_phone": "+91 98765 43210"}).json()["id"]
    aid = client.get(f"/api/tasks/{tid}").json()["approvals"][-1]["id"]
    t = client.post(f"/api/tasks/{tid}/approvals/{aid}", json={"decision": "approve"}).json()
    assert t["state"] == "CALLING" and t["active_call"] == {"id": t["calls"][0]["id"], "mode": "sarvam", "phase": "calling"}
    return t


def test_the_result_address_takes_only_its_own_signed_calls(client, fake, line):
    t = _calling(client, fake)
    cid = t["calls"][0]["id"]
    good = f"/api/voice/result/{cid}/{voice.signature(cid)}"
    anon = TestClient(client.app)  # Sarvam is not signed in
    assert anon.post(f"/api/voice/result/{cid}/{'0' * 40}", json=connected()).status_code == 404
    assert anon.post(f"/api/voice/result/nope/{voice.signature('nope')}", json=connected()).status_code == 404
    assert anon.post(good, json=connected(attempt_id="someone-else")).json() == {"ok": True, "ignored": True}
    assert client.post(f"/api/tasks/{t['id']}/sim/reply", json={"call_id": cid, "text": "20 minutes",
                                                              "idempotency_key": "k" * 12}).status_code == 409
    assert client.post(f"/api/tasks/{t['id']}/sim/outcome", json={"call_id": cid, "outcome": "busy"}).status_code == 409
    assert client.post(f"/api/tasks/{t['id']}/stand-in/reply").status_code == 409

    fake.reviews.append(review(heard(ARRIVAL, "estimate", "about 20 minutes", line=6)))
    assert anon.post(good, json=connected()).json() == {"ok": True}  # read right after the reply is sent
    done = client.get(f"/api/tasks/{t['id']}").json()
    assert done["state"] == "COMPLETED" and done["active_call"] is None and done["report"]["mode"] == "sarvam"
    assert done["required_info"][0]["value"] == "about 20 minutes" and len(done["turns"]) == 8
    assert anon.post(good, json=connected()).json() == {"ok": True, "ignored": True}  # a repeat changes nothing
    assert len(client.get(f"/api/tasks/{t['id']}").json()["turns"]) == 8


def test_opening_the_task_picks_up_a_finished_call(client, fake, line):
    t = _calling(client, fake)
    assert client.get(f"/api/tasks/{t['id']}").json()["active_call"]["phase"] == "calling"
    line.fetched = dict(FETCHED)
    fake.reviews.append(review(heard(ARRIVAL, "estimate", "about 20 minutes", line=2)))
    from app.db import SessionLocal, Task
    with SessionLocal() as other:  # let the next look ask Sarvam again
        task = other.get(Task, t["id"])
        engine._set_live(task, polled_at=None)
        other.commit()
    done = client.get(f"/api/tasks/{t['id']}").json()
    done = done if done["state"] == "COMPLETED" else client.get(f"/api/tasks/{t['id']}").json()
    assert done["state"] == "COMPLETED" and done["active_call"] is None and done["report"]["mode"] == "sarvam"
    assert done["required_info"][0]["value"] == "about 20 minutes" and len(done["turns"]) == 3


def test_the_result_address_does_not_exist_without_a_phone_line(client, fake, line, monkeypatch):
    t = _calling(client, fake)
    cid = t["calls"][0]["id"]
    monkeypatch.setattr(config, "TELEPHONY_MODE", "simulated")
    assert client.post(f"/api/voice/result/{cid}/{voice.signature(cid)}", json=connected()).status_code == 404


# ---- the report says what happened on the call (the real call of 29 December 2026, shortened)

BOOKED = [
    {"role": "agent", "text": "નમસ્તે, હું Zeel વતી બોલતી એક AI સહાયક છું. શું અત્યારે વાત થઈ શકે?", "language": "Gujarati"},
    {"role": "user", "text": "<uh>, <uh>, and AI, all right.", "language": "UNKNOWN"},
    {"role": "agent", "text": "Are there any appointment slots available tomorrow evening?", "language": "English"},
    {"role": "user", "text": "I can't say right now. It depends on the doctor's availability.", "language": "UNKNOWN"},
    {"role": "agent", "text": "Could you check if there is any slot for tomorrow evening?", "language": "English"},
    {"role": "user", "text": "<uh> Let me check. <uh> Yes, the doctor is in <uh> till 8 p.m. tomorrow.", "language": "UNKNOWN"},
    {"role": "agent", "text": "What specific times are available tomorrow evening?", "language": "English"},
    {"role": "user", "text": "Right now I have 6:30 and 7:15.", "language": "UNKNOWN"},
    {"role": "agent", "text": "Got it. And how can one book one of these slots?", "language": "English"},
    {"role": "user", "text": "I'm writing it in the register right now. Zeel tomorrow 6:30 p.m. it's booked. "
                             "The token number is 12 and please come 10 minutes early.", "language": "UNKNOWN"},
    {"role": "agent", "text": "So 6:30 PM tomorrow, token number 12, ten minutes early. Is that correct?", "language": "English"},
    {"role": "user", "text": "Yes, all correct.", "language": "UNKNOWN"},
    {"role": "agent", "text": "Thank you. Have a great day!", "language": "English"},
]
SLOT, TIMES, HOW = "slot_available", "slot_times", "how_to_book"


def clinic(db, user, fake):
    fake.plan = {**fake.plan, "recipient_language": "gu-IN", "required_information": [
        {"key": SLOT, "description": "whether an appointment is available tomorrow evening"},
        {"key": TIMES, "description": "at what times an appointment is available"},
        {"key": HOW, "description": "how to book the appointment"}]}
    return ringing(db, user, fake)


def test_the_report_of_a_real_call_says_what_happened_on_it(db, user, fake, line, monkeypatch):
    task = clinic(db, user, fake)
    checked = []

    def prism(state, questions):  # scores no answers here; for the notes it finds two of the four in their lines
        if "n0" not in questions:
            return {}
        checked.append((state, questions))
        return {"n0": {"noul": 0.97}, "n1": {"noul": 0.96}, "n2": {"noul": 0.02}}
    monkeypatch.setattr(engine.sarvam, "decide", prism)
    fake.outcomes.append({"done": "They booked 6:30 PM tomorrow for Zeel, token number 12.",
                          "to_know": ["Come 10 minutes early", "Token number is 12", "Bring an identity card", 5]})
    fake.reviews.append(review(
        heard(SLOT, "confirmed", "Yes: 6:30 PM and 7:15 PM", line=8, evidence="Right now I have 6:6:30 and 7:15."),
        heard(TIMES, "confirmed", "6:30 PM and 7:15 PM", line=8, evidence="I have 6:30 and 7:15"),
        heard(HOW, "confirmed", "Booked on this call: 6:30 PM tomorrow, token 12", line=10),
        asks=[{"line": 1, "key": TIMES}, {"line": 3, "key": SLOT}, {"line": 5, "key": SLOT}, {"line": 7, "key": TIMES},
              {"line": 9, "key": HOW}, {"line": 11, "key": HOW}, {"line": 7, "key": "slot_time"}, "junk"],
        asked_again=[7], read_back=11, signals={"readback_confirmed": True}))
    result(db, task, user, connected(BOOKED, duration=96.0, language_name="Gujarati",
                                     final_agent_variables={"spoken_language": "English"}))
    assert task.state == "COMPLETED"

    # the sounds of a pause are not words
    assert task.turns[1].text == "and AI, all right." and "<uh>" not in "".join(t.text for t in task.turns)
    # asked again: the second question about the same thing (line 5), not the one the model listed (line 7)
    assert [t.intent for t in task.turns if t.speaker == "agent"] == ["open", "ask", "clarify", "ask", "ask", "verify", "ask"]
    # What they did and said beyond the questions is kept. The token is not repeated, and the identity card,
    # which Prism does not find in their lines, is dropped.
    assert task.checkpoint["also"] == ["They booked 6:30 PM tomorrow for Zeel, token number 12.", "Come 10 minutes early"]
    assert list(checked[0][1]) == ["n0", "n1", "n2"] and "Bring an identity card" in checked[0][1]["n2"]["instructions"]
    assert "THEM: Yes, all correct." in checked[0][0]["phone_call"]
    assert any(e.kind == "outcome_dropped" and e.detail["notes"] == ["Bring an identity card"] for e in task.events)
    told = fake.summary_facts[-1]
    assert told["also_said"] == task.checkpoint["also"] and told["approximate"] == [] and told["not_answered"] == []
    assert [f["value"] for f in told["confirmed"]] == ["Yes: 6:30 PM and 7:15 PM", "6:30 PM and 7:15 PM",
                                                      "Booked on this call: 6:30 PM tomorrow, token 12"]
    # a quote that is not in their line is replaced by the line; one that is in it stays as it is
    quotes = {i["key"]: i["evidence"] for i in task.required_info}
    assert quotes[SLOT] == "Right now I have 6:30 and 7:15." and quotes[TIMES] == "I have 6:30 and 7:15"

    r = engine.call_report(task)
    assert r["asked_again"] == 1 and r["read_back"] is True
    assert r["language"] == {"start": "gu-IN", "end": "en-IN"}  # it opened in Gujarati and they answered in English
    marks = r["timeline"]["marks"]
    assert [m["kind"] for m in marks].count("language") == 1 and [m["kind"] for m in marks].count("asked_again") == 1
    switch = next(m for m in marks if m["kind"] == "language")
    assert switch["turn"] == task.turns[1].id and switch["note"] == "English" and 0 < switch["at"] < 96


def test_which_lines_asked_again():
    from types import SimpleNamespace as Turn
    talk = [Turn(speaker=s) for s in ("agent", "recipient") * 5]   # assistant lines: 1 3 5 7 9
    keys = {"a", "b"}

    def again(**kw):
        return engine._asked_again(engine.CallReview.model_validate(kw), talk, keys)
    asks = [{"line": 3, "key": "a"}, {"line": 5, "key": "a"}, {"line": 5, "key": "b"}, {"line": 7, "key": "b"}]
    assert again(asks=asks) == {7}               # line 5 also asks something new, so it is not a repeat
    assert again(asks=asks, read_back=7) == set()  # reading the answers back is not asking again
    assert again(asks=[{"line": 1, "key": "a"}, {"line": 3, "key": "a"}]) == set()  # the opening line is no question
    assert again(asks=[{"line": 3, "key": "zzz"}, {"line": 4, "key": "a"}], asked_again=[5, 4, "x"]) == {5}  # fallback
    twice = [{"line": 3, "key": "a"}, {"line": 5, "key": "a"}, {"line": 9, "key": "a"}]
    answer = [{"key": "a", "status": "confirmed", "value": "yes", "line": 8}]
    assert again(asks=twice, updates=answer) == {5}  # line 9 comes after the answer: a new question, not a repeat
    assert again(asks=twice, updates=[{**answer[0], "status": "uncertain"}]) == {5, 9}  # never answered: still pressing
    schema = engine.review_schema(["a", "b"])
    assert [x.key for x in schema.model_validate(
        {"asks": asks + [{"line": 9, "key": "c"}, {"key": "a"}, {"line": 9, "key": None}]}).asks] == \
        ["a", "a", "b", "b"]                     # a misspelt key, no key or a missing line is dropped, not an error


def test_what_they_did_is_kept_when_prism_cannot_check_it_and_lost_quietly_when_the_model_fails(db, user, fake, line):
    task = clinic(db, user, fake)
    fake.outcomes.append({"done": "They booked 6:30 PM tomorrow for Zeel.", "to_know": []})
    fake.reviews.append(review(heard(TIMES, "confirmed", "6:30 PM and 7:15 PM", line=8)))
    result(db, task, user, connected(BOOKED))  # no Prism in the tests: the note stays, as an unscored answer does
    assert task.state == "COMPLETED" and task.checkpoint["also"] == ["They booked 6:30 PM tomorrow for Zeel."]
    assert any(e.kind == "outcome_unchecked" for e in task.events)

    def no_model(system, user_text, schema):
        raise engine.ProviderError("sarvam-105b", "request timed out", retryable=True)
    real = engine.llm.ask_json
    engine.llm.ask_json = no_model
    try:
        assert engine._outcome(db, task, user, list(task.turns)) == []  # the report is written without it
    finally:
        engine.llm.ask_json = real


def test_a_change_of_language_on_a_rehearsal_is_still_marked_where_it_happened(db, user, fake):
    task = make_task(db, user)
    plan(db, task, user)
    call = engine.active_call(task)
    assert call and call.mode == "simulated"
    fake.analyses.append({"updates": [{"key": ARRIVAL, "status": "estimate", "value": "about 20 minutes"}],
                          "also": ["Bus is at platform 4", 7, ""]})
    engine.recipient_says(db, task, user, call.id, "लगभग बीस मिनट में पहुँचेगी, प्लेटफ़ॉर्म चार पर", "k" * 12)
    db.commit()
    assert task.checkpoint["also"] == ["Bus is at platform 4"]
    assert "They also said: Bus is at platform 4." in engine.fallback_summary(task)
    assert engine.call_report(task) is None or engine.call_report(task)["language"]["start"] == "ta-IN"
