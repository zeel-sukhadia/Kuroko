"""Sarvam 105B: model routing, strict schemas, repair, health, and the labelled mock driving a real task. No network."""
import json
import uuid

import pytest

from app import config, engine, llm, sarvam
from app.engine import Analysis, Plan, Summary, Utterance
from conftest import make_task, plan
from test_sarvam import Resp, api  # noqa: F401 (fixture)

PLAN = {"goal": "Ask the time", "goal_for_requester": "समय पूछें",
        "required_information": [{"key": "eta", "description": "minutes"}]}


def reply(content, finish="stop"):
    return Resp(200, {"choices": [{"message": {"content": content}, "finish_reason": finish}]})


def test_planning_uses_the_reasoning_model_with_a_strict_schema(api):
    api.replies = [reply(json.dumps(PLAN))]
    assert llm.ask_json("s", "u", Plan).required_information[0].key == "eta"
    c = api.calls[0]
    assert c["url"] == "https://api.sarvam.ai/v2/chat/completions" and c["headers"] == {"api-subscription-key": "k"}
    assert c["json"]["model"] == "sarvam-105b" and c["json"]["reasoning_effort"] == "medium"
    fmt = c["json"]["response_format"]
    assert fmt["type"] == "json_schema" and fmt["json_schema"]["strict"] is True
    assert c["json"]["messages"] == [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}]


@pytest.mark.parametrize("schema,body", [(Utterance, {"text": "வணக்கம்"}), (Summary, {"summary": "ok"})])
def test_wording_uses_the_conversation_model_without_reasoning(api, schema, body):
    api.replies = [reply(json.dumps(body))]
    llm.ask_json("s", "u", schema)
    assert api.calls[0]["json"]["model"] == "sarvam-105b-conversations"
    assert "reasoning_effort" not in api.calls[0]["json"]


def test_strict_schema_is_self_contained():
    s = llm.strict_schema(Analysis)
    text = json.dumps(s)
    assert "$ref" not in text and "$defs" not in text and '"default"' not in text

    def walk(n):
        if isinstance(n, dict):
            if n.get("type") == "object":
                assert n["additionalProperties"] is False and n["required"] == list(n["properties"])
            for v in n.values():
                walk(v)
        elif isinstance(n, list):
            for v in n:
                walk(v)
    walk(s)
    update = s["properties"]["updates"]["items"]
    assert update["properties"]["status"]["enum"] == ["confirmed", "estimate", "uncertain", "refused", "skipped"]


def test_invalid_json_gets_one_repair_round(api):
    api.replies = [reply('<think>hmm {"no": 1}</think> not json'), reply(f"```json\n{json.dumps(PLAN)}\n```")]
    assert llm.ask_json("s", "u", Plan).goal == "Ask the time"
    assert "not valid JSON" in api.calls[1]["json"]["messages"][-1]["content"]


def test_invalid_twice_fails_loudly(api):
    api.replies = [reply('{"goal": 1}')]
    with pytest.raises(sarvam.ProviderError, match="invalid structured output"):
        llm.ask_json("s", "u", Plan)
    assert len(api.calls) == 2


@pytest.mark.parametrize("r,match", [(reply('{"goal"', "length"), "cut off"), (Resp(200, {"choices": []}), "malformed"),
                                     (Resp(403, {}), "key was rejected")])
def test_never_returns_a_guess(api, r, match):
    api.replies = [r]
    with pytest.raises(sarvam.ProviderError, match=match):
        llm.ask_json("s", "u", Plan)


def test_a_cut_off_reply_is_asked_for_once_more(api):
    api.replies = [reply('{"goal"', "length"), reply(json.dumps(PLAN))]
    assert llm.ask_json("s", "u", Plan).goal == "Ask the time"
    assert len(api.calls) == 2 and api.calls[0]["json"] == api.calls[1]["json"]  # the same question, not a repair


def test_cut_off_twice_fails_loudly(api):
    api.replies = [reply('{"goal"', "length")]
    with pytest.raises(sarvam.ProviderError, match="cut off") as e:
        llm.ask_json("s", "u", Plan)
    assert len(api.calls) == 2 and e.value.retryable


def test_plan_drops_unsupported_language_and_unknown_risk():
    p = Plan.model_validate({**PLAN, "recipient_language": "fr-FR", "risk_flags": ["financial", "rocket"]})
    assert p.recipient_language is None and p.risk_flags == ["financial"]


def test_health_reports_the_reason(api):
    api.replies = [reply("OK")]
    assert llm.health()["model_available"]
    api.replies = [Resp(402, {})]
    h = llm.health()
    assert not h["model_available"] and "credits" in h["detail"]


def test_mock_drives_vague_then_estimate_then_verified(db, user, monkeypatch):
    monkeypatch.setattr(config, "LLM_MODE", "mock")
    task = make_task(db, user, recipient_language="ta-IN")  # the mock can't infer language, so we give it
    plan(db, task, user)
    assert task.state == "CALLING" and task.goal.startswith(llm.MOCK_TAG)

    def say(text):
        engine.recipient_says(db, task, user, engine.active_call(task).id, text, uuid.uuid4().hex)
        db.commit()
    say("yes go ahead")
    say("the bus is nearby")
    assert task.state == "CLARIFYING"
    say("about 15 minutes")
    assert task.state == "VERIFYING" and task.required_info[0]["status"] == "estimate"
    say("yes correct")
    assert task.state == "COMPLETED" and task.result_summary.startswith(llm.MOCK_TAG)
    assert all(t.text.startswith(llm.MOCK_TAG) for t in task.turns if t.speaker == "agent")
