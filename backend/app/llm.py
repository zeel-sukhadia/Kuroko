"""Sarvam 105B reasoning: planning, judging answers, wording and summaries.

Two variants of the model do two jobs (LLM_MODE=sarvam):
- sarvam-105b, with reasoning on, plans the task and judges every answer.
- sarvam-105b-conversations, tuned for live dialogue, writes what Kuroko says out loud.
LLM_MODE=mock returns labelled simulated output for offline development.
The model only proposes; app.engine validates every output and makes every decision.
"""
import json
import logging
import re
import time

from pydantic import BaseModel, ValidationError

from . import config
from .sarvam import ProviderError, request

log = logging.getLogger("llm")
MODEL = "sarvam-105b"
TALK_MODEL = "sarvam-105b-conversations"
# Schemas that need thought get the reasoning model at this effort. Everything else is wording: TALK_MODEL.
REASONING = {"Plan": "medium", "Analysis": "low", "CallReview": "low"}
MOCK_TAG = "[Practice mode, not Sarvam 105B]"
# Pydantic still enforces these after the reply arrives; the API is only asked for the JSON shape.
_NOT_SENT = {"title", "default", "pattern", "minLength", "maxLength", "minItems", "maxItems"}


def strict_schema(model: type[BaseModel]) -> dict:
    """Pydantic schema -> strict structured-output schema: refs inlined, every field required, no extras."""
    raw = model.model_json_schema()
    defs = raw.pop("$defs", {})

    def fix(node):
        if isinstance(node, list):
            return [fix(n) for n in node]
        if not isinstance(node, dict):
            return node
        if "$ref" in node:
            return fix(defs[node["$ref"].rsplit("/", 1)[-1]])
        out = {}
        for k, v in node.items():
            if k == "properties":
                out[k] = {name: fix(s) for name, s in v.items()}
            elif k not in _NOT_SENT:
                out[k] = fix(v)
        if out.get("type") == "object":
            out["required"], out["additionalProperties"] = list(out.get("properties", {})), False
        return out
    return fix(raw)


def complete(messages: list[dict], schema: type[BaseModel]) -> str:
    effort = REASONING.get(schema.__name__)
    body = {"model": MODEL if effort else TALK_MODEL, "messages": messages,
            "max_tokens": 8192 if effort else 2048,  # reasoning tokens count towards this limit
            "response_format": {"type": "json_schema", "json_schema": {
                "name": schema.__name__.lower(), "strict": True, "schema": strict_schema(schema)}}}
    if effort:
        body["reasoning_effort"] = effort
    for attempt in (1, 2):
        r = request("sarvam-105b", "POST", "/v2/chat/completions", timeout=config.LLM_TIMEOUT, attempts=2, json=body)
        try:
            choice = r["choices"][0]
            text = choice["message"]["content"]
        except (KeyError, IndexError, TypeError):
            raise ProviderError("sarvam-105b", "malformed response")
        if choice.get("finish_reason") != "length":
            return text or ""
        # The model ran to its token limit, usually by thinking too long. The same question mostly comes back
        # whole the second time, so ask once more before the person on the call sees an error.
        log.warning("%s reply was cut off (attempt %d)", schema.__name__, attempt)
    raise ProviderError("sarvam-105b", "the reply was cut off before it finished", retryable=True)


def _extract_json(text: str) -> dict:
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S)
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < start:
        raise ValueError("no JSON object in model output")
    return json.loads(text[start:end + 1])


def ask_json[T: BaseModel](system: str, user: str, schema: type[T]) -> T:
    """Ask for JSON matching `schema`; one repair round, then fail loudly (never guess)."""
    if config.LLM_MODE == "mock":
        return MockLLM().ask_json(system, user, schema)
    messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    out = complete(messages, schema)
    try:
        return schema.model_validate(_extract_json(out))
    except (ValueError, ValidationError) as e:
        log.warning("model returned invalid %s, asking for a repair: %s", schema.__name__, str(e)[:200])
        messages += [{"role": "assistant", "content": out},
                     {"role": "user", "content": f"That was not valid JSON for the schema ({str(e)[:300]}). "
                                                 "Reply with only the corrected JSON object."}]
        try:
            return schema.model_validate(_extract_json(complete(messages, schema)))
        except (ValueError, ValidationError):
            raise ProviderError("sarvam-105b", "model returned invalid structured output", retryable=True)


def health() -> dict:
    """One tiny completion: is the key accepted, are there credits, does the model answer?"""
    if config.LLM_MODE == "mock":
        return {"mode": "mock", "model": None, "model_available": True,
                "detail": "LLM_MODE=mock: responses are simulated, no model is called"}
    out = {"mode": "sarvam", "model": MODEL, "model_available": False, "detail": None}
    t = time.monotonic()
    try:
        request("sarvam-105b", "POST", "/v2/chat/completions", timeout=20, attempts=1, json={
            "model": TALK_MODEL, "messages": [{"role": "user", "content": "Reply with OK."}], "max_tokens": 5})
    except ProviderError as e:
        return {**out, "detail": e.message}
    return {**out, "model_available": True, "latency_ms": round((time.monotonic() - t) * 1000)}


class MockLLM:
    """Deterministic stand-in so the app runs with no API key. Every output is tagged as simulated.

    Heuristics only: a reply with a number counts as a specific answer, words like "nearby" or "soon"
    count as vague, so the clarify / estimate / verify paths can all be exercised.
    """
    VAGUE = ("nearby", "soon", "later", "sometime", "not sure", "maybe", "few", "a while", "shortly")
    APPROX = ("about", "around", "approx", "roughly", "nearly", "almost", "~")
    REFUSE = ("don't know", "dont know", "no idea", "can't say", "cannot say", "won't tell", "not allowed")

    def ask_json[T: BaseModel](self, system: str, user: str, schema: type[T]) -> T:
        make = getattr(self, "_" + schema.__name__.lower(), None)
        if not make:
            raise ProviderError("mock", "this feature needs the real model: set LLM_MODE=sarvam and SARVAM_API_KEY")
        return schema.model_validate(make(json.loads(user)))

    def _plan(self, p: dict) -> dict:
        req = p["request"]
        phone = re.search(r"\+?\d[\d\s-]{7,}\d", req)
        items = [{"key": i["key"], "description": i["description"]} for i in p.get("existing_items_reuse_their_keys") or []]
        return {"goal": f"{MOCK_TAG} {req}"[:500], "goal_for_requester": f"{MOCK_TAG} {req}"[:600],
                "required_information": items or [{"key": "answer", "description": f"a specific answer to: {req}"[:300]}],
                "context_for_call": req[:500], "contact_phone": phone.group(0) if phone else None}

    def _utterance(self, p: dict) -> dict:
        return {"text": f"{MOCK_TAG} {p['instruction']}"[:800]}

    def _summary(self, p: dict) -> dict:
        facts = "; ".join(f"{f['description']}: {f.get('value') or '-'} ({kind.replace('_', ' ')})"
                          for kind in ("confirmed", "approximate", "not_answered") for f in p.get(kind) or [])
        facts += "".join(f"; also said: {said}" for said in p.get("also_said") or [])
        return {"summary": f"{MOCK_TAG} Practice call. {facts}"[:2000]}

    def _analysis(self, p: dict) -> dict:
        lines = p["conversation"].splitlines()
        reply_i = max((i for i, l in enumerate(lines) if l.startswith("RECIPIENT:")), default=None)
        if reply_i is None:
            return {}
        reply = lines[reply_i].split(":", 1)[1].strip()
        low = reply.lower()
        asked = next((l for l in reversed(lines[:reply_i]) if l.startswith("AGENT:")), "")
        signals = {"stop_requested": "stop" in low or "bye" in low,
                   "do_not_call": "call" in low and any(w in low for w in ("don't", "do not", "never"))}
        if p.get("verifying"):
            signals["readback_confirmed"] = not (low.startswith("no") or "wrong" in low or "incorrect" in low)
            return {"signals": signals}
        open_items = [i for i in p["required_items"] if i.get("status") not in ("confirmed", "estimate", "refused", "unanswered", "skipped")]
        if not open_items or "convenient time" in asked or any(signals.values()):
            return {"signals": signals}  # replying to the opener (or stopping), not answering a fact
        if any(w in low for w in self.REFUSE):
            status, value = "refused", None
        elif re.search(r"\d", low):
            status, value = ("estimate" if any(w in low for w in self.APPROX) else "confirmed"), reply
        elif any(w in low for w in self.VAGUE) or len(low.split()) < 3:
            status, value = "uncertain", None
        else:
            status, value = "confirmed", reply
        return {"signals": signals, "updates": [{"key": open_items[0]["key"], "status": status, "value": value,
                                                 "evidence": reply[:200]}]}
