import uuid
from datetime import timedelta

import pytest
from sqlalchemy import select

from app import config, engine, worker
from app.db import Approval, Contact, Job, Notification, now
from conftest import make_task, plan


def reply(db, task, user, text, analysis, key=None):
    engine.llm.ask_json.__self__.analyses.append(analysis)  # the FakeLLM bound in the fixture
    engine.recipient_says(db, task, user, engine.active_call(task).id, text, key or uuid.uuid4().hex)
    db.commit()


def upd(key, status, value=None, **kw):
    return {"key": key, "status": status, "value": value, "evidence": value, **kw}


def last_move(fake):
    return fake.composed[-1]["instruction"]


ARRIVAL = "arrival_minutes"


def started(db, user, fake, **kw):
    task = make_task(db, user, **kw)
    plan(db, task, user)
    assert task.state == "CALLING", task.status_detail
    return task


# ---- Feature 1: adaptive conversation

def test_complete_answer_verifies_then_completes(db, user, fake):
    task = started(db, user, fake)
    assert "AI assistant" in last_move(fake) and "Asha" in last_move(fake)
    reply(db, task, user, "ஆமா சொல்லுங்க", {})                              # "yes, go ahead"
    assert task.state == "CALLING" and "Ask for: approximate minutes" in last_move(fake)
    reply(db, task, user, "சுமார் 20 நிமிடம்", {"updates": [upd(ARRIVAL, "estimate", "about 20 minutes")]})
    assert task.state == "VERIFYING" and "about 20 minutes" in last_move(fake)
    reply(db, task, user, "ஆமா", {"signals": {"readback_confirmed": True}})
    assert task.state == "COMPLETED"
    assert task.required_info[0]["status"] == "estimate"
    assert task.calls[-1].status == "completed"
    assert task.result_summary
    assert db.scalar(select(Notification).where(Notification.kind == "answer_received"))


def test_vague_answer_triggers_targeted_follow_up(db, user, fake):
    task = started(db, user, fake)
    reply(db, task, user, "ok", {})
    reply(db, task, user, "பஸ் பக்கத்துல இருக்கு", {"updates": [upd(ARRIVAL, "uncertain", "nearby")]})
    assert task.state == "CLARIFYING"
    assert "not sufficient" in last_move(fake) and "nearby" in last_move(fake)
    assert "Tamil" in fake.composed[-1]["system"]  # spoken in recipient's language


def test_clarifications_are_bounded_and_reported_honestly(db, user, fake):
    task = started(db, user, fake)
    reply(db, task, user, "ok", {})
    for _ in range(config.MAX_CLARIFICATIONS_PER_FACT + 1):
        reply(db, task, user, "theriyala", {"updates": [upd(ARRIVAL, "uncertain", "doesn't know")]})
    assert task.required_info[0]["status"] == "unanswered"
    assert task.state == "NEEDS_HUMAN_HELP"  # nothing learned: no fake success
    assert sum("not sufficient" in c["instruction"] for c in fake.composed) == config.MAX_CLARIFICATIONS_PER_FACT


def test_unanswered_question_is_asked_again_not_skipped(db, user, fake):
    task = started(db, user, fake)
    reply(db, task, user, "ok", {})
    reply(db, task, user, "who is this?", {"recipient_question": "who is calling?"})
    assert task.state == "CLARIFYING"
    assert "who is calling?" in last_move(fake)


def test_contradiction_is_clarified(db, user, fake):
    fake.plan["required_information"].append({"key": "bus_number", "description": "bus registration number"})
    task = started(db, user, fake)
    reply(db, task, user, "ok", {})
    reply(db, task, user, "10 min", {"updates": [upd(ARRIVAL, "confirmed", "10 minutes")]})
    reply(db, task, user, "no wait, 40 minutes",
          {"updates": [upd(ARRIVAL, "confirmed", "40 minutes", contradicts_previous=True)]})
    assert task.state == "CLARIFYING"
    assert "conflicts with earlier answer '10 minutes'" in last_move(fake)


def test_recipient_language_switch(db, user, fake):
    task = started(db, user, fake)
    reply(db, task, user, "Hindi mein boliye", {"recipient_language": "hi-IN"})
    assert task.recipient_language == "hi-IN" and task.recipient_language_confirmed
    assert "Hindi" in fake.composed[-1]["system"]
    assert task.turns[-1].language == "hi-IN"
    reply(db, task, user, "20 minute", {"updates": [upd(ARRIVAL, "estimate", "about 20 minutes")]})
    reply(db, task, user, "haan", {"signals": {"readback_confirmed": True}})
    assert "Gujarati" in fake.summaries[-1]  # result in requester's language
    assert db.get(Contact, task.contact_id).language == "hi-IN"  # remembered


def test_unknown_keys_from_model_are_ignored(db, user, fake):
    task = started(db, user, fake)
    reply(db, task, user, "ok", {"updates": [upd("made_up_key", "confirmed", "x")]})
    assert [i["key"] for i in task.required_info] == [ARRIVAL]


# ---- Feature 2: memory, recovery, duplicates

def test_disconnect_resumes_without_repeating_answered_items(db, user, fake):
    fake.plan["required_information"].append({"key": "bus_number", "description": "bus registration number"})
    task = started(db, user, fake)
    reply(db, task, user, "ok", {})
    reply(db, task, user, "15 min", {"updates": [upd(ARRIVAL, "confirmed", "15 minutes")]})
    engine.call_outcome(db, task, user, engine.active_call(task).id, "disconnected")
    db.commit()
    assert task.state == "WAITING_RETRY" and task.required_info[0]["status"] == "confirmed"
    engine.retry(db, task, user)
    db.commit()
    assert task.state == "CALLING" and len(task.calls) == 2
    assert "calling back" in last_move(fake)
    reply(db, task, user, "ok", {})
    assert "registration number" in last_move(fake)  # skips the answered arrival question


def test_state_survives_new_session(db, user, fake):
    task = started(db, user, fake)
    tid = task.id
    db.close()
    from app.db import SessionLocal, Task
    with SessionLocal() as db2:
        t = db2.get(Task, tid)
        assert t.state == "CALLING" and engine.active_call(t) and t.turns[0].intent == "open"


def test_same_reply_key_processed_once(db, user, fake):
    task = started(db, user, fake)
    fake.analyses.append({})
    engine.recipient_says(db, task, user, engine.active_call(task).id, "ok", "key-12345")
    db.commit()
    n = len(task.turns)
    engine.recipient_says(db, task, user, engine.active_call(task).id, "ok", "key-12345")
    assert len(task.turns) == n


def test_model_failure_mid_turn_keeps_reply_and_retry_recovers(db, user, fake):
    task = started(db, user, fake)
    fake.fail_next = 1
    with pytest.raises(engine.ProviderError):
        engine.recipient_says(db, task, user, engine.active_call(task).id, "ok", "key-abcdef")
    db.rollback()
    assert task.checkpoint.get("pending_turn") == "key-abcdef"
    assert task.turns[-1].speaker == "recipient"
    fake.analyses.append({})
    engine.recipient_says(db, task, user, engine.active_call(task).id, "ok", "key-abcdef")
    db.commit()
    assert task.turns[-1].speaker == "agent" and "pending_turn" not in task.checkpoint
    assert sum(t.speaker == "recipient" for t in task.turns) == 1


def test_no_second_call_while_one_active(db, user, fake):
    task = started(db, user, fake)
    with pytest.raises(engine.EngineError):
        engine.place_call(db, task, user, "retry", None, "other-key")


def test_place_call_idempotent(db, user, fake):
    task = make_task(db, user)
    engine.begin_planning(db, task)
    task.goal = "g"
    c1 = engine.place_call(db, task, user, "first", None, "k1")
    assert engine.place_call(db, task, user, "first", None, "k1") is c1


def test_bounded_redials(db, user, fake):
    task = started(db, user, fake)
    for i in range(config.MAX_CALL_ATTEMPTS):
        engine.call_outcome(db, task, user, engine.active_call(task).id, "no_answer")
        if i < config.MAX_CALL_ATTEMPTS - 1:
            engine.retry(db, task, user)
    assert task.state == "NEEDS_HUMAN_HELP"
    with pytest.raises(engine.EngineError):
        engine.retry(db, task, user)


# ---- Feature 4: approvals

def test_approval_required_and_enforced(db, user, fake):
    user.approve_every_call = True
    task = make_task(db, user)
    plan(db, task, user)
    assert task.state == "AWAITING_APPROVAL" and not task.calls
    with pytest.raises(engine.EngineError) as e:  # backend refuses to dial without approval
        engine.place_call(db, task, user, "first", None, "sneaky")
    assert e.value.code == 403
    a = task.approvals[-1]
    engine.decide_approval(db, task, user, a, "approve")
    assert task.state == "CALLING" and a.status == "used"
    with pytest.raises(engine.EngineError):  # single use
        engine.decide_approval(db, task, user, a, "approve")


def test_unknown_number_needs_approval(db, user, fake):
    task = make_task(db, user, saved=False)
    plan(db, task, user)
    assert task.state == "AWAITING_APPROVAL"
    assert any("saved contacts" in r for r in task.approvals[-1].reasons)


def test_ambiguous_contact_asks_requester(db, user, fake):
    db.add_all([Contact(user_id=user.id, name="Ravi", phone="+919000000001"),
                Contact(user_id=user.id, name="Ravi", phone="+919000000002")])
    task = make_task(db, user, phone=None)
    engine.resolve_contact(db, task, "Ravi", None)
    plan(db, task, user)
    assert task.state == "AWAITING_INPUT" and "contact_choice" in task.missing_inputs


def test_missing_phone_asks_only_for_it(db, user, fake):
    task = make_task(db, user, phone=None)
    plan(db, task, user)
    assert task.state == "AWAITING_INPUT" and task.missing_inputs == ["contact_phone"]
    with pytest.raises(engine.EngineError):
        engine.provide_inputs(db, task, user, None, None, "Conductor", "12", None)
    engine.provide_inputs(db, task, user, None, None, "Conductor", "+91 98765 43210", None)
    engine.run_planning(db, task, user)
    assert task.state == "AWAITING_APPROVAL"  # new number => approval


def test_reject_pauses_safely(db, user, fake):
    user.approve_every_call = True
    task = make_task(db, user)
    plan(db, task, user)
    engine.decide_approval(db, task, user, task.approvals[-1], "reject")
    assert task.state == "NEEDS_HUMAN_HELP" and not task.calls


def test_edit_replans_and_requires_fresh_approval(db, user, fake):
    user.approve_every_call = False
    fake.plan["risk_flags"] = ["financial"]
    task = make_task(db, user)
    plan(db, task, user)
    first = task.approvals[-1]
    engine.decide_approval(db, task, user, first, "edit", instruction="Also ask if seat 12 is free")
    assert task.state == "PLANNING" and first.status == "superseded"
    engine.run_planning(db, task, user)
    assert task.state == "AWAITING_APPROVAL" and task.approvals[-1].id != first.id
    assert any("changed the plan" in r for r in task.approvals[-1].reasons)


def test_approval_bound_to_action(db, user, fake):
    user.approve_every_call = True
    task = make_task(db, user)
    plan(db, task, user)
    a = task.approvals[-1]
    task.contact_phone = "+919111111111"  # materially different action
    with pytest.raises(engine.EngineError):
        engine.decide_approval(db, task, user, a, "approve")
    assert not task.calls


def test_commitment_request_pauses_for_approval(db, user, fake):
    task = started(db, user, fake)
    reply(db, task, user, "Pay 200 rupees extra and I'll hold the bus",
          {"signals": {"commitment_requested": "pay 200 rupees extra"}})
    assert task.state == "AWAITING_APPROVAL" and task.calls[-1].status == "ended"
    assert "check with the requester" in last_move(fake)
    engine.decide_approval(db, task, user, task.approvals[-1], "approve")
    assert task.approved_commitments == ["pay 200 rupees extra"] and task.state == "CALLING"


def test_do_not_call_is_respected(db, user, fake):
    task = started(db, user, fake)
    reply(db, task, user, "Don't call me again", {"signals": {"do_not_call": True}})
    assert task.state == "NEEDS_HUMAN_HELP"
    assert db.get(Contact, task.contact_id).opted_out
    task.state = "WAITING_RETRY"
    with pytest.raises(engine.EngineError) as e:
        engine.place_call(db, task, user, "retry", None, "again")
    assert e.value.code == 403


def test_cancel_stops_call_and_jobs(db, user, fake):
    task = started(db, user, fake)
    engine.cancel(db, task, user)
    assert task.state == "CANCELLED" and task.calls[-1].status == "ended"
    with pytest.raises(engine.EngineError):
        engine.cancel(db, task, user)


def test_take_over(db, user, fake):
    task = started(db, user, fake)
    engine.take_over(db, task, user)
    assert task.state == "NEEDS_HUMAN_HELP" and task.manual_takeover and not engine.active_call(task)


# ---- Feature 3: follow-ups and notifications

def _promise_flow(db, user, fake):
    task = started(db, user, fake)
    reply(db, task, user, "ok", {})
    at = (now() + timedelta(hours=2)).isoformat()
    reply(db, task, user, "20 min; I'll message the driver, he'll reach by then",
          {"updates": [upd(ARRIVAL, "estimate", "about 20 minutes")], "promise": "bus at Guindy", "promised_at": at})
    reply(db, task, user, "yes", {"signals": {"readback_confirmed": True}})
    assert task.state == "WAITING_FOLLOW_UP"
    return task


def test_promise_schedules_one_follow_up_job(db, user, fake):
    task = _promise_flow(db, user, fake)
    jobs = db.scalars(select(Job).where(Job.task_id == task.id)).all()
    assert len(jobs) == 1 and jobs[0].kind == "follow_up_due"
    engine._schedule_follow_up(db, task)  # duplicate attempt
    db.commit()
    assert len(db.scalars(select(Job).where(Job.task_id == task.id)).all()) == 1


def test_due_follow_up_asks_user_when_not_authorized(db, user, fake):
    task = _promise_flow(db, user, fake)
    job = db.scalar(select(Job).where(Job.task_id == task.id))
    job.run_at = now() - timedelta(seconds=1)
    db.commit()
    worker.process_jobs(db)
    assert task.state == "WAITING_FOLLOW_UP" and not engine.active_call(task)
    assert db.scalar(select(Notification).where(Notification.kind == "follow_up_due"))
    engine.follow_up_decision(db, task, user, "call")
    assert task.state == "CALLING"
    assert task.required_info[-1]["key"] == "follow_up_1"


def test_due_follow_up_calls_when_pre_authorized(db, user, fake):
    task = _promise_flow(db, user, fake)
    task.follow_up_authorized = True
    job = db.scalar(select(Job).where(Job.task_id == task.id))
    job.run_at = now() - timedelta(seconds=1)
    db.commit()
    worker.process_jobs(db)
    assert task.state == "CALLING"
    worker.process_jobs(db)  # already done: no second call
    assert len(task.calls) == 2


def test_cancelled_follow_up_never_fires(db, user, fake):
    task = _promise_flow(db, user, fake)
    engine.follow_up_decision(db, task, user, "dismiss")
    db.commit()
    job = db.scalar(select(Job).where(Job.task_id == task.id))
    assert job.status == "cancelled" and task.state == "COMPLETED"


def test_auto_redial_respects_quiet_hours(db, user, fake):
    user.allow_auto_redial = True
    task = started(db, user, fake)
    engine.call_outcome(db, task, user, engine.active_call(task).id, "busy")
    db.commit()
    job = db.scalar(select(Job).where(Job.kind == "redial"))
    job.run_at = now() - timedelta(seconds=1)
    from zoneinfo import ZoneInfo
    hour = now().astimezone(ZoneInfo(user.timezone)).hour
    user.quiet_start_hour, user.quiet_end_hour = hour, (hour + 1) % 24
    db.commit()
    worker.process_jobs(db)
    assert task.state == "WAITING_RETRY" and job.status == "pending"  # deferred, not dropped
    user.quiet_start_hour = user.quiet_end_hour = None
    job.run_at = now() - timedelta(seconds=1)
    db.commit()
    worker.process_jobs(db)
    assert task.state == "CALLING" and len(task.calls) == 2


# ---- failures

def test_planning_model_unavailable_needs_help(db, user, fake):
    fake.fail_next = 1
    task = make_task(db, user)
    plan(db, task, user)
    assert task.state == "NEEDS_HUMAN_HELP" and "unavailable" in task.status_detail


def test_infeasible_task_is_explained(db, user, fake):
    fake.plan.update(feasible=False, infeasible_reason="ફોન દ્વારા શક્ય નથી")
    task = make_task(db, user)
    plan(db, task, user)
    assert task.state == "NEEDS_HUMAN_HELP" and task.status_detail == "ફોન દ્વારા શક્ય નથી"


def test_fallback_summary_labels_estimates(db, user, fake):
    task = make_task(db, user)
    task.required_info = [{"key": "a", "description": "arrival", "status": "estimate", "value": "about 20 min"},
                          {"key": "b", "description": "platform", "status": "unanswered", "value": None}]
    s = engine.fallback_summary(task)
    assert "Rehearsal" in s and "Estimate — about 20 min" in s and "platform: Not answered" in s


def test_invalid_transition_rejected(db, user, fake):
    task = make_task(db, user)
    with pytest.raises(engine.EngineError):
        engine.transition(db, task, "COMPLETED", "x")


def test_phone_must_be_exactly_10_digits():
    from app.engine import normalize_phone
    for ok in ["9876543210", "98765 43210", "+91 98765 43210", "919876543210", "09876543210"]:
        assert normalize_phone(ok) == "+919876543210", ok
    for bad in ["987654321", "98765432101", "+1 2025550123", "+4498765432101", "98765abcde"]:
        assert normalize_phone(bad) is None, bad


# ---------------------------------------------------------------- the other person's language is detected

def test_language_is_never_asked_and_starts_from_a_guess(db, user, fake):
    fake.plan["recipient_language"] = None  # nothing in the request hints at their language
    task = make_task(db, user)
    plan(db, task, user)
    assert task.state == "CALLING" and task.missing_inputs == []  # straight to the call, no question
    assert task.recipient_language == user.language and not task.recipient_language_confirmed
    assert "language they prefer" not in last_move(fake)  # the opening doesn't quiz them either


def test_reply_in_another_script_switches_the_call(db, user, fake):
    task = started(db, user, fake)  # the call opened in Tamil
    reply(db, task, user, "હા બોલો, શું કામ છે?", {})
    assert task.recipient_language == "gu-IN" and task.recipient_language_confirmed
    assert task.turns[-2].language == "gu-IN" and task.turns[-1].language == "gu-IN"
    assert "Gujarati" in fake.composed[-1]["system"]
    assert "restate in one sentence who you are" in last_move(fake)
    assert "language_switched" not in task.checkpoint  # said once, not on every later line


def test_romanized_reply_is_identified_by_sarvam(db, user, fake, monkeypatch):
    task = started(db, user, fake)
    asked = []
    monkeypatch.setattr(engine.sarvam, "identify_language", lambda text: asked.append(text) or "hi-IN")
    reply(db, task, user, "haan ji", {})  # too short to judge: no request, no switch
    assert asked == [] and task.recipient_language == "ta-IN"
    reply(db, task, user, "Haan boliye, kya kaam hai?", {})
    assert asked == ["Haan boliye, kya kaam hai?"] and task.recipient_language == "hi-IN"


def test_call_carries_on_when_detection_is_unavailable(db, user, fake):
    task = started(db, user, fake)  # no Sarvam key in tests, so identification fails
    reply(db, task, user, "Haan boliye, kya kaam hai?", {})
    assert task.recipient_language == "ta-IN" and task.state in engine.ACTIVE_CALL


# ---------------------------------------------------------------- call report

def test_no_report_before_a_call_has_ended(db, user, fake):
    task = started(db, user, fake)
    assert engine.call_report(task) is None


def test_call_report_counts_what_happened(db, user, fake):
    task = started(db, user, fake)
    reply(db, task, user, "பஸ் பக்கத்துல இருக்கு", {"updates": [upd(ARRIVAL, "uncertain", "nearby")]})
    reply(db, task, user, "சுமார் 15 நிமிஷம்", {"updates": [upd(ARRIVAL, "estimate", "about 15 minutes")]})
    reply(db, task, user, "ஆமா", {"signals": {"readback_confirmed": True}})
    assert task.state == "COMPLETED"
    r = engine.call_report(task)
    assert (r["calls"], r["connected"], r["last_status"]) == (1, 1, "completed")
    assert r["answers"] == {"total": 1, "confirmed": 0, "estimate": 1, "open": 0, "skipped": 0}
    assert r["asked_again"] == 1 and r["read_back"] is True
    assert r["lines"] == {"kuroko": 4, "them": 3}  # opening, follow-up, read-back, goodbye
    assert r["language"] == {"start": "ta-IN", "end": "ta-IN"} and r["seconds"] >= 0


def test_call_report_for_a_call_that_never_connected(db, user, fake):
    task = started(db, user, fake)
    engine.call_outcome(db, task, user, engine.active_call(task).id, "no_answer")
    db.commit()
    r = engine.call_report(task)
    assert (r["calls"], r["connected"], r["seconds"], r["read_back"]) == (1, 0, 0, None)
    assert r["answers"]["open"] == 1



def test_a_wrong_refusal_gets_one_second_look(db, user, fake, monkeypatch):
    """The planner refuses an ordinary request; Prism finds it harmless and doable, so it is planned again."""
    answers = [{"feasible": False, "infeasible_reason": "The phone number is not provided."}, {"feasible": True}]
    seen = []
    real = fake.ask_json

    def flaky(system, prompt, schema):
        if schema is engine.Plan:
            seen.append(prompt)
            fake.plan.update(answers.pop(0))
        return real(system, prompt, schema)
    monkeypatch.setattr(engine.llm, "ask_json", flaky)
    monkeypatch.setattr(engine.sarvam, "decide", lambda state, q: {"harmful": {"noul": 0.04}, "doable": {"noul": 0.96}})
    task = make_task(db, user)
    plan(db, task, user)
    assert task.state == "CALLING" and len(seen) == 2 and "second_check" in seen[1]
    assert any(e.kind == "refusal_rechecked" for e in task.events)


def test_a_harmful_request_stays_refused(db, user, fake, monkeypatch):
    fake.plan.update(feasible=False, infeasible_reason="Threatening someone is not something Kuroko does.")
    monkeypatch.setattr(engine.sarvam, "decide", lambda state, q: {"harmful": {"noul": 0.93}, "doable": {"noul": 0.9}})
    task = make_task(db, user)
    plan(db, task, user)
    assert task.state == "NEEDS_HUMAN_HELP" and "Threatening" in task.status_detail
    assert not any(e.kind == "refusal_rechecked" for e in task.events)

# ---------------------------------------------------------------- answer confidence (Sarvam Prism)

def prism(monkeypatch, **probabilities):
    """Make Sarvam Prism grade every question with the given probabilities; returns the calls it received."""
    calls = []

    def decide(state, questions):
        calls.append((state, questions))
        return {k: {"type": "choice", "probabilities": dict(probabilities)} for k in questions}
    monkeypatch.setattr(engine.sarvam, "decide", decide)
    return calls


def test_prism_scores_each_answer_with_a_confidence(db, user, fake, monkeypatch):
    calls = prism(monkeypatch, confirmed=0.05, estimate=0.86, uncertain=0.07, refused=0.02)
    task = started(db, user, fake)
    reply(db, task, user, "சுமார் 15 நிமிஷம்", {"updates": [upd(ARRIVAL, "estimate", "about 15 minutes")]})
    state, questions = calls[0]
    assert state["their_reply"] == "சுமார் 15 நிமிஷம்" and state["assistant_asked"]  # their exact words, not a paraphrase
    assert set(questions[ARRIVAL]["criteria"]) == {"confirmed", "estimate", "uncertain", "refused", "not_addressed"}
    item = task.required_info[0]
    assert item["status"] == "estimate" and item["confidence"] == 0.91


def test_prism_sends_a_vague_answer_back_to_be_asked_again(db, user, fake, monkeypatch):
    prism(monkeypatch, confirmed=0.04, estimate=0.06, uncertain=0.85, refused=0.05)
    task = started(db, user, fake)
    # Sarvam 105B was generous; Prism reads "nearby" as too vague to act on.
    reply(db, task, user, "பஸ் பக்கத்துல இருக்கு", {"updates": [upd(ARRIVAL, "estimate", "nearby")]})
    item = task.required_info[0]
    assert item["status"] == "uncertain" and item["confidence"] == 0.1
    assert task.state == "CLARIFYING" and task.turns[-1].intent == "clarify"
    assert any(e.kind == "answer_downgraded" for e in task.events)


def test_prism_never_upgrades_and_the_call_carries_on_without_it(db, user, fake, monkeypatch):
    prism(monkeypatch, confirmed=0.97, estimate=0.01, uncertain=0.01, refused=0.01)
    task = started(db, user, fake)
    reply(db, task, user, "about 15 minutes", {"updates": [upd(ARRIVAL, "estimate", "about 15 minutes")]})
    assert task.required_info[0]["status"] == "estimate"  # stays an estimate however sure Prism is

    def down(state, questions):
        raise engine.ProviderError("prism", "request timed out", retryable=True)
    monkeypatch.setattr(engine.sarvam, "decide", down)
    other = started(db, user, fake)
    reply(db, other, user, "about 15 minutes", {"updates": [upd(ARRIVAL, "estimate", "about 15 minutes")]})
    item = other.required_info[0]
    assert item["status"] == "estimate" and item["confidence"] is None and other.state == "VERIFYING"
    assert any(e.kind == "scoring_skipped" for e in other.events)


def test_call_timeline_grades_each_exchange_and_marks_the_moments(db, user, fake, monkeypatch):
    prism(monkeypatch, confirmed=0.04, estimate=0.06, uncertain=0.85, refused=0.05)
    task = started(db, user, fake)
    reply(db, task, user, "பஸ் பக்கத்துல இருக்கு", {"updates": [upd(ARRIVAL, "uncertain", "nearby")]})
    prism(monkeypatch, confirmed=0.1, estimate=0.85, uncertain=0.04, refused=0.01)
    reply(db, task, user, "சுமார் 15 நிமிஷம்", {"updates": [upd(ARRIVAL, "estimate", "about 15 minutes")]})
    reply(db, task, user, "ஆமா", {"signals": {"readback_confirmed": True}})
    assert task.state == "COMPLETED"
    line = engine.call_report(task)["timeline"]
    assert [p["grade"] for p in line["parts"]] == ["unclear", "approximate", "talk", "talk"]
    assert line["parts"][0]["confidence"] == 0.1 and line["parts"][1]["confidence"] == 0.95
    assert sorted(m["kind"] for m in line["marks"]) == ["answer", "asked_again", "read_back"]
    answer = next(m for m in line["marks"] if m["kind"] == "answer")
    assert answer["note"].endswith("about 15 minutes") and answer["turn"] == task.turns[3].id
    assert all(0 <= p["at"] <= p["to"] <= line["seconds"] for p in line["parts"])
    assert {p["turn"] for p in line["parts"]} <= {t.id for t in task.turns}


def test_prism_grades_only_what_the_reply_newly_says(db, user, fake, monkeypatch):
    """The analysis restates an earlier answer; it must not be re-graded against a reply about something else."""
    fake.plan["required_information"].append({"key": "fare", "description": "the ticket fare in rupees"})
    prism(monkeypatch, confirmed=0.9, estimate=0.07, uncertain=0.02, refused=0.01)
    task = started(db, user, fake)
    reply(db, task, user, "The fare is 40 rupees", {"updates": [upd("fare", "confirmed", "40 rupees")]})
    assert task.required_info[1]["confidence"] == 0.97
    calls = prism(monkeypatch, confirmed=0.02, estimate=0.03, uncertain=0.9, refused=0.05)  # "that says nothing"
    reply(db, task, user, "பஸ் பக்கத்துல இருக்கு", {"updates": [upd("fare", "confirmed", "40 rupees"),
                                                              upd(ARRIVAL, "uncertain", "nearby")]})
    assert list(calls[0][1]) == [ARRIVAL]  # only the new answer went to Prism
    fare = task.required_info[1]
    assert fare["status"] == "confirmed" and fare["confidence"] == 0.97


def test_an_answer_read_into_words_about_something_else_is_dropped(db, user, fake, monkeypatch):
    """The analysis invents an arrival time from "yes, go ahead"; Prism sees the reply never touched it."""
    prism(monkeypatch, confirmed=0.02, estimate=0.03, uncertain=0.1, refused=0.05, not_addressed=0.8)
    task = started(db, user, fake)
    reply(db, task, user, "ஆமா சொல்லுங்க", {"updates": [upd(ARRIVAL, "confirmed", "8 PM today")]})
    item = task.required_info[0]
    assert item["status"] == "unknown" and item["value"] is None
    assert task.state == "CALLING" and task.turns[-1].intent not in ("verify", "clarify")
    assert any(e.kind == "answer_dropped" for e in task.events)


def test_an_answer_is_marked_once_and_an_invented_confidence_is_dropped(db, user, fake):
    """Without Prism there is no score, even when the analysis model adds a "confidence" of its own."""
    task = started(db, user, fake)
    reply(db, task, user, "சுமார் 15 நிமிஷம்", {"updates": [upd(ARRIVAL, "estimate", "about 15 minutes", confidence=0.95)]})
    assert task.required_info[0]["confidence"] is None
    reply(db, task, user, "ஆமா", {"updates": [upd(ARRIVAL, "estimate", "about 15 minutes", confidence=0.4)],
                                 "signals": {"readback_confirmed": True}})
    assert task.state == "COMPLETED"
    report = engine.call_report(task)
    assert report["confidence"] is None
    assert [m["kind"] for m in report["timeline"]["marks"]].count("answer") == 1  # not again when it is restated


def test_a_reply_about_something_else_is_not_a_vague_answer(db, user, fake, monkeypatch):
    """"Yes, go ahead" answers nothing. Kuroko then asks its question; it is not "asking again"."""
    prism(monkeypatch, confirmed=0.02, estimate=0.02, uncertain=0.06, refused=0.02, not_addressed=0.88)
    task = started(db, user, fake)
    reply(db, task, user, "ஆமா சொல்லுங்க", {"updates": [upd(ARRIVAL, "uncertain")]})
    assert task.required_info[0]["status"] == "unknown"
    assert task.state == "CALLING" and task.turns[-1].intent != "clarify"


def test_a_promise_from_an_answer_they_later_changed_is_dropped(db, user, fake):
    """"Sometime tomorrow" becomes "tomorrow at 2": the follow-up taken from the vague version must not survive."""
    task = started(db, user, fake)
    noon = (now() + timedelta(hours=20)).isoformat()
    reply(db, task, user, "I'll come sometime tomorrow", {"updates": [upd(ARRIVAL, "uncertain", "tomorrow")],
                                                       "promise": "will come tomorrow", "promised_at": noon})
    assert task.follow_up_at is not None
    reply(db, task, user, "tomorrow at 2 PM", {"updates": [upd(ARRIVAL, "confirmed", "tomorrow 2 PM")]})
    assert task.follow_up_at is None and any(e.kind == "promise_dropped" for e in task.events)
    reply(db, task, user, "yes", {"signals": {"readback_confirmed": True}})
    assert task.state == "COMPLETED"


def test_a_promise_restated_with_the_new_time_replaces_the_old_one(db, user, fake):
    task = started(db, user, fake)
    noon, two = (now() + timedelta(hours=20)).isoformat(), (now() + timedelta(hours=22)).isoformat()
    reply(db, task, user, "I'll come sometime tomorrow", {"updates": [upd(ARRIVAL, "uncertain", "tomorrow")],
                                                       "promise": "will come tomorrow", "promised_at": noon})
    reply(db, task, user, "tomorrow at 2 PM", {"updates": [upd(ARRIVAL, "confirmed", "tomorrow 2 PM")],
                                             "promise": "will come tomorrow at 2 PM", "promised_at": two})
    reply(db, task, user, "yes", {"signals": {"readback_confirmed": True}})
    assert task.state == "WAITING_FOLLOW_UP" and task.follow_up_reason == "will come tomorrow at 2 PM"
    assert task.follow_up_at.isoformat()[:16] == two[:16]


def test_an_approximate_answer_stays_approximate_after_the_read_back(db, user, fake):
    task = started(db, user, fake)
    reply(db, task, user, "about 15 minutes", {"updates": [upd(ARRIVAL, "estimate", "about 15 minutes")]})
    reply(db, task, user, "yes, correct", {"updates": [upd(ARRIVAL, "confirmed", "about 15 minutes")],
                                           "signals": {"readback_confirmed": True}})
    assert task.state == "COMPLETED" and task.required_info[0]["status"] == "estimate"
    report = engine.call_report(task)
    assert report["answers"]["estimate"] == 1 and report["read_back"] is True
    assert [m["kind"] for m in report["timeline"]["marks"]].count("answer") == 1


THREE_QUESTIONS = [
    {"key": "slot_free", "description": "whether any appointment slot is free tomorrow", "question": "કાલે કોઈ સ્લોટ ખાલી છે?"},
    {"key": "free_times", "description": "which times are free tomorrow", "question": "Which times are free?"},
    {"key": "which_clinic", "description": "which clinic the requester means"},
]


def test_planned_questions_keep_useful_follow_ups_and_drop_weak_ones(db, user, fake, monkeypatch):
    """The plan lists what was asked plus follow-ups. Prism drops one that adds nothing; the first always stays."""
    fake.plan.update(required_information=THREE_QUESTIONS)
    asked = {}

    def decide(state, questions):
        asked.update(questions)
        return {"free_times": {"probabilities": {"useful": 0.9, "repeat": 0.05}},
                "which_clinic": {"probabilities": {"useful": 0.4, "misdirected": 0.5}}}
    monkeypatch.setattr(engine.sarvam, "decide", decide)
    monkeypatch.setattr(engine.sarvam, "translate", lambda text, target: f"[{target}] {text}")
    task = make_task(db, user)
    plan(db, task, user)
    assert [i["key"] for i in task.required_info] == ["slot_free", "free_times"]
    assert "slot_free" not in asked  # what the requester asked is never up for removal
    assert any(e.kind == "questions_dropped" and e.detail["keys"] == ["which_clinic"] for e in task.events)
    # Shown in the requester's language: one already is, the English one goes through Mayura.
    shown = engine.call_payload(task)["questions"]
    assert shown == ["કાલે કોઈ સ્લોટ ખાલી છે?", f"[{user.language}] Which times are free?"]


def test_planned_questions_stand_when_prism_is_unavailable(db, user, fake, monkeypatch):
    fake.plan.update(required_information=THREE_QUESTIONS)

    def down(*a, **k):
        raise engine.ProviderError("prism", "unavailable")
    monkeypatch.setattr(engine.sarvam, "decide", down)
    monkeypatch.setattr(engine.sarvam, "translate", down)
    task = make_task(db, user)
    plan(db, task, user)
    assert [i["key"] for i in task.required_info] == ["slot_free", "free_times", "which_clinic"]
    # No translation either: the plain description is shown instead of a question in the wrong language.
    assert engine.call_payload(task)["questions"][1:] == ["which times are free tomorrow", "which clinic the requester means"]


def _two_question_task(db, user, fake):
    fake.plan.update(required_information=THREE_QUESTIONS[:2])
    task = make_task(db, user)
    plan(db, task, user)
    return task


def test_a_question_ruled_out_by_another_answer_is_skipped_not_refused(db, user, fake, monkeypatch):
    """Nothing is free, so "which times are free" is not asked. Prism agrees their words ruled it out."""
    monkeypatch.setattr(engine.sarvam, "decide", lambda state, q: {
        k: {"noul": 0.95, "choice": "confirmed", "probabilities": {"confirmed": 0.95}} for k in q})
    task = _two_question_task(db, user, fake)
    reply(db, task, user, "No, tomorrow is fully booked.", {"updates": [
        {"key": "slot_free", "status": "confirmed", "value": "no", "evidence": "fully booked"},
        {"key": "free_times", "status": "refused", "evidence": "fully booked"}]})
    info = {i["key"]: i for i in task.required_info}
    assert info["free_times"]["status"] == "skipped" and info["free_times"]["value"] is None
    assert task.state == "VERIFYING"  # straight to the read-back: nothing is left to ask


def test_a_skip_prism_does_not_agree_with_is_dropped_and_the_question_is_asked(db, user, fake, monkeypatch):
    monkeypatch.setattr(engine.sarvam, "decide", lambda state, q: {
        k: {"noul": 0.1, "choice": "confirmed", "probabilities": {"confirmed": 0.95}} for k in q})
    task = _two_question_task(db, user, fake)
    reply(db, task, user, "Yes, a few slots are free.", {"updates": [
        {"key": "slot_free", "status": "confirmed", "value": "yes", "evidence": "yes, a few"},
        {"key": "free_times", "status": "skipped", "evidence": "yes, a few"}]})
    info = {i["key"]: i for i in task.required_info}
    assert info["free_times"]["status"] == "unknown"
    assert task.state == "CALLING" and "Ask for: which times are free tomorrow" in last_move(fake)


def test_the_goal_line_is_put_in_the_requesters_language(db, user, fake, monkeypatch):
    """The planner sometimes writes the one-line goal in the language of the person being called. It is shown
    to the requester on every screen, so it goes through the same check as the on-screen questions."""
    monkeypatch.setattr(engine, "_own_language", lambda text, language: f"<{language}> {text}" if text else None)
    task = make_task(db, user)
    plan(db, task, user)
    assert task.checkpoint["goal_for_requester"].startswith(f"<{task.requester_language}> ")
    monkeypatch.setattr(engine, "_own_language", lambda text, language: None)  # it could not be translated
    other = make_task(db, user)
    plan(db, other, user)
    assert other.checkpoint["goal_for_requester"] == other.original_request  # then: what they typed themselves
