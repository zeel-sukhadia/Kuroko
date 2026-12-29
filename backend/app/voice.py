"""Real phone calls through Sarvam Voice Agents. Checked against docs.sarvam.ai (Dec 2026):
- Instant Outbound: POST {base}/v1/orgs/{org_id}/workspaces/{workspace_id}/outbounds, header X-API-Key. The body
  names the agent (app_id, app_version), the line to call from (connection_id, agent_phone_number), the number to
  call, the agent's variables and an address for the result. It returns {"attempt_id": "..."}.
- When the attempt ends, Sarvam POSTs the outcome to that address: status connected | no_answer | busy | failed,
  duration, failure_reason, final_agent_variables and interaction_transcript [{role: agent | user, en_text}].
  The address is optional, and Sarvam's own advice is never to depend on it alone.
- Data Fetch: GET {data}/v1/{org_id}/{workspace_id}/{app_id}/attempts lists attempts in a time range (answers are
  cached for 60 seconds), and .../transcripts/{interaction_id} returns the messages of a connected one. Kuroko
  asks these while a call is out, so a result arrives even when Sarvam cannot reach this backend.

Sarvam's agent holds the conversation; Kuroko plans it beforehand and reads the transcript afterwards. The agent
(voice, instructions, variables) is set up once in the Voice Agents dashboard: see docs/real-calls.md.
"""
import hashlib
import hmac
import json
from datetime import datetime, timedelta, timezone

import httpx

from . import config
from .sarvam import ProviderError

PROVIDER = "sarvam-voice"
# The names the API accepts for the language a call starts in.
LANGUAGE_NAMES = {
    "en-IN": "English", "hi-IN": "Hindi", "gu-IN": "Gujarati", "ta-IN": "Tamil", "te-IN": "Telugu",
    "kn-IN": "Kannada", "ml-IN": "Malayalam", "mr-IN": "Marathi", "bn-IN": "Bengali", "pa-IN": "Punjabi",
    "od-IN": "Odia",
}
LANGUAGE_CODES = {name.lower(): code for code, name in LANGUAGE_NAMES.items()}


class Unconfirmed(ProviderError):
    """The request got no reply, so the phone may or may not be ringing. Never retried: that could ring twice."""


def signature(call_id: str) -> str:
    """Proof that a result came to the address Kuroko handed to Sarvam for this one call."""
    key = (config.VOICE_WEBHOOK_SECRET or config.VOICE_API_KEY).encode()
    return hmac.new(key, call_id.encode(), hashlib.sha256).hexdigest()[:40]


def result_url(call_id: str) -> str:
    return f"{config.PUBLIC_BASE_URL}/api/voice/result/{call_id}/{signature(call_id)}"


def _error_message(r: httpx.Response) -> str:
    if r.status_code in (401, 403):
        return "the Voice Agents API key was rejected (check SARVAM_VOICE_API_KEY)"
    if r.status_code == 402:
        return "no Sarvam credits left for calls"
    if r.status_code == 429:
        return "too many calls at once for this Sarvam plan"
    try:
        body = r.json()
    except ValueError:
        body = None
    body = body if isinstance(body, dict) else {}
    # Sarvam answers {"error": {"message", "data": {"details"}}}; "detail" is the shape of its older replies.
    error = body.get("error") if isinstance(body.get("error"), dict) else {}
    data = error.get("data") if isinstance(error.get("data"), dict) else {}
    detail = data.get("details") or body.get("detail") or error.get("message")
    if isinstance(detail, list) and detail and isinstance(detail[0], dict):
        detail = "; ".join(f"{'.'.join(str(p) for p in d.get('loc', []))}: {d.get('msg')}" for d in detail[:3])
    detail = str(detail)[:300] if detail else ""
    if "agent_phone_number" in detail:
        return ("Sarvam did not accept the number Kuroko calls from. Write SARVAM_VOICE_NUMBER as +91 and the "
                f"ten digits ({detail})")
    if "user_phone_number" in detail:
        return f"Sarvam did not accept the number to call. Check it is right ({detail})"
    return f"HTTP {r.status_code}" + (f": {detail}" if detail else "")


def place(call_id: str, phone: str, language: str | None, variables: dict, opening: str | None = None) -> str:
    """Ring `phone` now. Returns Sarvam's attempt id. One request, no retry."""
    app = {
        "app_id": config.VOICE_APP_ID, "app_version": config.VOICE_APP_VERSION,
        "connection_config": {"connection_id": config.VOICE_CONNECTION_ID, "agent_phone_number": config.VOICE_NUMBER},
        "agent_variables": variables,
    }
    overrides = {"initial_language_name": LANGUAGE_NAMES.get(language or ""), "initial_bot_message": opening}
    overrides = {k: v for k, v in overrides.items() if v}
    if overrides:
        app["app_overrides"] = overrides
    body = {"app_config": app, "user_config": {"user_phone_number": phone}}
    if config.PUBLIC_BASE_URL:  # Sarvam can reach this backend: have the result pushed here as well
        body["webhook_config"] = {"url": result_url(call_id), "metadata": {"call_id": call_id}}
    url = (f"{config.VOICE_BASE_URL}/v1/orgs/{config.VOICE_ORG_ID}/workspaces/{config.VOICE_WORKSPACE_ID}"
           "/outbounds")
    try:
        r = httpx.post(url, json=body, headers={"X-API-Key": config.VOICE_API_KEY}, timeout=20)
    except httpx.ConnectError as e:
        raise ProviderError(PROVIDER, f"cannot reach Sarvam ({type(e).__name__})", retryable=True)
    except httpx.HTTPError as e:  # sent, but no answer came back
        raise Unconfirmed(PROVIDER, f"no reply from Sarvam ({type(e).__name__})", retryable=False)
    if r.status_code != 200:
        raise ProviderError(PROVIDER, _error_message(r), status=r.status_code)
    try:
        attempt = r.json()["attempt_id"]
    except (ValueError, KeyError, TypeError):
        raise Unconfirmed(PROVIDER, "malformed response", retryable=False)
    return str(attempt)


# ---------------------------------------------------------------- fetching a result
ENDED = ("no_answer", "busy", "failed")
TRANSCRIPT_WAIT = timedelta(seconds=120)  # after a call ends, how long an empty transcript is given to fill
UNKNOWN_WAIT = timedelta(minutes=10)      # how long a status Kuroko does not know may stand before it counts as failed


def _get(path: str, params: dict | None = None) -> dict:
    url = f"{config.VOICE_DATA_URL}/v1/{config.VOICE_ORG_ID}/{config.VOICE_WORKSPACE_ID}/{config.VOICE_APP_ID}/{path}"
    try:
        r = httpx.get(url, params=params, headers={"X-API-Key": config.VOICE_API_KEY}, timeout=20)
    except httpx.HTTPError as e:
        raise ProviderError(PROVIDER, f"cannot reach Sarvam ({type(e).__name__})", retryable=True)
    if r.status_code != 200:
        raise ProviderError(PROVIDER, _error_message(r), status=r.status_code)
    try:
        data = r.json()
    except ValueError:
        data = None
    if not isinstance(data, dict):
        raise ProviderError(PROVIDER, "malformed response", retryable=True)
    return data


def _utc(value) -> datetime | None:
    """Sarvam writes its times in UTC without an offset."""
    try:
        t = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def fetch_result(attempt_id: str, placed_at: datetime) -> dict | None:
    """Ask Sarvam how an attempt went. Returns it in the shape of a pushed result (see the top of this file),
    with each line as {role, text, language} and the exact end time, or None while the call is still out.
    A call that has ended but whose transcript Sarvam has not written yet comes back as
    {"wrapping_up": True, "ended_at"}: no result to read yet, but the screen can stop saying "on the phone"."""
    current = datetime.now(timezone.utc)
    placed_at = placed_at if placed_at.tzinfo else placed_at.replace(tzinfo=timezone.utc)
    window = {"start_datetime": (placed_at - timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M:%S"),
              "end_datetime": (current + timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M:%S")}
    only = json.dumps([{"id": "1", "field": "attempt_id", "operator": "equals", "value": attempt_id}])
    try:
        data = _get("attempts", {**window, "limit": 50, "filter_conditions": only})
    except ProviderError as e:
        if e.status != 422:
            raise
        data = _get("attempts", {**window, "limit": 200})  # the filter was not accepted: look through the range
    item = next((i for i in data.get("items") or [] if isinstance(i, dict) and i.get("attempt_id") == attempt_id),
                None)
    if not item:
        return None
    status = str(item.get("connectivity_status") or "").strip().lower()
    reason = item.get("failure_reason")
    out = {"attempt_id": attempt_id, "status": status, "duration": item.get("duration_in_seconds"),
           "interaction_id": item.get("interaction_id"), "final_agent_variables": item.get("agent_variables"),
           "failure_reason": None if reason in (None, "", "NO_FAILURE_REASON") else str(reason),
           "language_name": item.get("language_name"), "interaction_transcript": []}
    if status == "connected":
        ended = _utc(item.get("end_datetime"))
        if not ended:
            return None  # still talking
        messages = []
        if item.get("interaction_id"):
            messages = _get(f"transcripts/{item['interaction_id']}").get("messages") or []
        messages = [m for m in messages if isinstance(m, dict)]
        if not messages and current - ended < TRANSCRIPT_WAIT:  # it ended a moment ago; the transcript is not written yet
            return {"attempt_id": attempt_id, "status": status, "wrapping_up": True, "ended_at": ended.isoformat()}
        messages.sort(key=lambda m: m.get("turn_id") if isinstance(m.get("turn_id"), int) else 0)
        out["ended_at"] = ended.isoformat()
        out["interaction_transcript"] = [
            {"role": "agent" if m.get("role") in ("assistant", "agent") else "user", "text": m.get("content"),
             "language": m.get("language_name")} for m in messages]
        return out
    if status in ENDED:
        return out
    if current - placed_at > UNKNOWN_WAIT:
        return {**out, "status": "failed", "failure_reason": out["failure_reason"]
                or f"Sarvam reported: {status or 'no status'}"}
    return None
