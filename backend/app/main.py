"""HTTP API. Every task/contact route is scoped to the authenticated user."""
import base64
import hashlib
import hmac
import json
import logging
import secrets
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import BackgroundTasks, Body, Depends, FastAPI, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.responses import JSONResponse
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import delete, select
from sqlalchemy.orm import Session as DB
from sqlalchemy.orm import object_session
from sqlalchemy.orm.exc import StaleDataError

from . import config, engine, insights, llm, sarvam, voice, whatsapp, worker
from .db import (Approval, CallAttempt, Contact, Notification, PushSubscription, Session, SessionLocal, Task, User,
                 init_db, now)
from .sarvam import LANGUAGES, ProviderError

log = logging.getLogger("api")
app = FastAPI(title="Kuroko: multilingual AI calling agent")
init_db()
if config.LLM_MODE == "mock":
    log.warning("LLM_MODE=mock: model output is SIMULATED; Sarvam 105B is not called")

COOKIE = "session"


def get_db():
    with SessionLocal() as db:
        yield db


@app.exception_handler(engine.EngineError)
def _engine_error(_, e: engine.EngineError):
    return JSONResponse({"detail": e.message}, status_code=e.code)


@app.exception_handler(ProviderError)
def _provider_error(_, e: ProviderError):
    log.warning("provider error: %s", e)
    return JSONResponse({"detail": f"{e.provider} unavailable: {e.message}", "retryable": e.retryable},
                        status_code=503)


@app.exception_handler(StaleDataError)
def _stale(_, e):
    return JSONResponse({"detail": "The task changed at the same time; refresh and try again."}, status_code=409)


# ---------------------------------------------------------------- auth

def hash_password(pw: str) -> str:
    salt = secrets.token_bytes(16)
    return salt.hex() + ":" + hashlib.scrypt(pw.encode(), salt=salt, n=2 ** 14, r=8, p=1).hex()


def check_password(pw: str, stored: str) -> bool:
    salt, digest = stored.split(":")
    calc = hashlib.scrypt(pw.encode(), salt=bytes.fromhex(salt), n=2 ** 14, r=8, p=1).hex()
    return hmac.compare_digest(calc, digest)


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def current_user(request: Request, db: DB = Depends(get_db)) -> User:
    token = request.cookies.get(COOKIE)
    if not token:
        auth = request.headers.get("Authorization")
        if auth and auth.startswith("Bearer "):
            token = auth[7:].strip()
    s = db.get(Session, _token_hash(token)) if token else None
    if not s or s.expires_at < now():
        raise HTTPException(401, "Not signed in")
    return db.get(User, s.user_id)


def _start_session(db: DB, user: User, response: Response) -> str:
    token = secrets.token_urlsafe(32)
    db.add(Session(token_hash=_token_hash(token), user_id=user.id,
                   expires_at=now() + timedelta(days=config.SESSION_DAYS)))
    db.commit()
    response.set_cookie(COOKIE, token, httponly=True, samesite="lax", secure=config.COOKIE_SECURE,
                        max_age=config.SESSION_DAYS * 86400, path="/")
    return token


class Credentials(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=200)
    display_name: str = Field(default="", max_length=100)


@app.post("/api/auth/register")
def register(body: Credentials, response: Response, db: DB = Depends(get_db)):
    email = body.email.lower()
    if db.scalar(select(User).where(User.email == email)):
        raise HTTPException(409, "An account with this email already exists")
    user = User(email=email, password_hash=hash_password(body.password), display_name=body.display_name.strip())
    db.add(user)
    db.flush()
    engine.track(db, user.id, "signed_up")
    token = _start_session(db, user, response)
    out = me_out(user)
    out["token"] = token
    return out


GUEST_DOMAIN = engine.GUEST_DOMAIN


@app.post("/api/auth/guest")
def guest(response: Response, db: DB = Depends(get_db)):
    """A throwaway account so anyone can try the app without signing up. Its password is random and never shown."""
    user = User(email=f"guest-{secrets.token_hex(8)}{GUEST_DOMAIN}",
                password_hash=hash_password(secrets.token_urlsafe(24)))
    db.add(user)
    db.flush()
    engine.track(db, user.id, "guest_started")
    token = _start_session(db, user, response)
    out = me_out(user)
    out["token"] = token
    return out


@app.post("/api/auth/login")
def login(body: Credentials, response: Response, db: DB = Depends(get_db)):
    user = db.scalar(select(User).where(User.email == body.email.lower()))
    if not user or not check_password(body.password, user.password_hash):
        raise HTTPException(401, "Wrong email or password")
    engine.track(db, user.id, "signed_in")
    token = _start_session(db, user, response)
    out = me_out(user)
    out["token"] = token
    return out


@app.post("/api/auth/upgrade")
def upgrade(body: Credentials, user: User = Depends(current_user), db: DB = Depends(get_db)):
    """A guest becomes an account and keeps everything they did. An account can ring a real phone."""
    if not engine.is_guest(user):
        raise HTTPException(409, "You already have an account")
    email = body.email.lower()
    if db.scalar(select(User).where(User.email == email)):
        raise HTTPException(409, "An account with this email already exists")
    user.email, user.password_hash = email, hash_password(body.password)
    if body.display_name.strip():
        user.display_name = body.display_name.strip()
    engine.track(db, user.id, "signed_up", from_guest=True)
    db.commit()
    return me_out(user)


@app.post("/api/auth/logout")
def logout(request: Request, response: Response, db: DB = Depends(get_db)):
    token = request.cookies.get(COOKIE)
    if not token:
        auth = request.headers.get("Authorization")
        if auth and auth.startswith("Bearer "):
            token = auth[7:].strip()
    if token:
        db.execute(delete(Session).where(Session.token_hash == _token_hash(token)))
        db.commit()
    response.delete_cookie(COOKIE, path="/")
    return {"ok": True}


# ---------------------------------------------------------------- preferences

def me_out(u: User) -> dict:
    return {"id": u.id, "email": u.email, "display_name": u.display_name, "language": u.language,
            "approve_every_call": u.approve_every_call, "allow_auto_redial": u.allow_auto_redial,
            "timezone": u.timezone, "quiet_start_hour": u.quiet_start_hour, "quiet_end_hour": u.quiet_end_hour,
            "guest": engine.is_guest(u), "owner": engine.is_owner(u),
            "real_calls": engine.real_call_allowance(object_session(u), u)}


class Prefs(BaseModel):
    display_name: str | None = Field(default=None, max_length=100)
    language: str | None = None
    approve_every_call: bool | None = None
    allow_auto_redial: bool | None = None
    timezone: str | None = None
    quiet_start_hour: int | None = Field(default=None, ge=0, le=23)
    quiet_end_hour: int | None = Field(default=None, ge=0, le=23)


@app.get("/api/me")
def me(user: User = Depends(current_user)):
    return me_out(user)


@app.patch("/api/me")
def update_me(body: Prefs, user: User = Depends(current_user), db: DB = Depends(get_db)):
    data = body.model_dump(exclude_unset=True)
    if data.get("language") and data["language"] not in LANGUAGES:
        raise HTTPException(422, "Unsupported language")
    if data.get("timezone"):
        try:
            ZoneInfo(data["timezone"])
        except (ZoneInfoNotFoundError, ValueError):
            raise HTTPException(422, "Unknown timezone")
    for k, v in data.items():
        setattr(user, k, v)
    db.commit()
    return me_out(user)


@app.get("/api/meta")
def meta():
    return {"languages": LANGUAGES, "telephony_mode": config.TELEPHONY_MODE,
            "real_calls_per_user": config.REAL_CALLS_PER_USER,  # shown on the welcome screen, before sign-up
            "vapid_public_key": config.VAPID_PUBLIC_KEY or None,
            "sarvam_ready": bool(config.SARVAM_API_KEY), "llm_mode": config.LLM_MODE,
            "models": {"stt": sarvam.STT_MODEL, "tts": sarvam.TTS_MODEL, "translate": sarvam.TRANSLATE_MODEL,
                       "decide": sarvam.DECISION_MODEL,
                       "llm": llm.MODEL, "talk": llm.TALK_MODEL}}


@app.get("/api/llm/health")
def llm_health(user: User = Depends(current_user)):
    """Live check of Sarvam 105B: key accepted, credits left, model answering."""
    return llm.health()


# ---------------------------------------------------------------- contacts

class ContactIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    phone: str
    language: str | None = None


def contact_out(c: Contact) -> dict:
    return {"id": c.id, "name": c.name, "phone": c.phone, "language": c.language, "opted_out": c.opted_out}


def own_contact(db: DB, user: User, cid: str) -> Contact:
    c = db.get(Contact, cid)
    if not c or c.user_id != user.id:
        raise HTTPException(404, "Contact not found")
    return c


@app.get("/api/contacts")
def list_contacts(user: User = Depends(current_user), db: DB = Depends(get_db)):
    return [contact_out(c) for c in db.scalars(select(Contact).where(Contact.user_id == user.id).order_by(Contact.name))]


@app.post("/api/contacts")
def add_contact(body: ContactIn, user: User = Depends(current_user), db: DB = Depends(get_db)):
    phone = engine.normalize_phone(body.phone)
    if not phone:
        raise HTTPException(422, "Phone number must be exactly 10 digits")
    if body.language and body.language not in LANGUAGES:
        raise HTTPException(422, "Unsupported language")
    c = Contact(user_id=user.id, name=body.name.strip(), phone=phone, language=body.language)
    db.add(c)
    db.commit()
    return contact_out(c)


@app.delete("/api/contacts/{cid}")
def delete_contact(cid: str, user: User = Depends(current_user), db: DB = Depends(get_db)):
    db.delete(own_contact(db, user, cid))
    db.commit()
    return {"ok": True}


# ---------------------------------------------------------------- tasks

def own_task(db: DB, user: User, tid: str) -> Task:
    t = db.get(Task, tid)
    if not t or t.user_id != user.id:
        raise HTTPException(404, "Task not found")
    return t


def task_out(t: Task, full: bool = True) -> dict:
    out = {"id": t.id, "state": t.state, "goal": t.goal, "original_request": t.original_request,
           "goal_for_requester": t.checkpoint.get("goal_for_requester"),
           "contact": {"name": t.contact_name, "phone": t.contact_phone, "status": t.contact_status,
                       "id": t.contact_id},
           "requester_language": t.requester_language, "recipient_language": t.recipient_language,
           "recipient_language_confirmed": t.recipient_language_confirmed,
           "next_action": t.next_action, "status_detail": t.status_detail, "result_summary": t.result_summary,
           "follow_up_at": t.follow_up_at, "follow_up_reason": t.follow_up_reason,
           "follow_up_authorized": t.follow_up_authorized, "follow_up_due": bool(t.checkpoint.get("follow_up_due")),
           "manual_takeover": t.manual_takeover, "created_at": t.created_at, "updated_at": t.updated_at}
    if not full:
        return out
    active = engine.active_call(t)
    db = object_session(t)
    return {**out,
            "next_call": engine.call_line(db, t, db.get(User, t.user_id)),  # real phone or rehearsal, and why
            "required_info": [{k: i.get(k) for k in ("key", "description", "question", "status", "value", "evidence", "confidence")}
                              for i in t.required_info],
            "missing_inputs": t.missing_inputs, "risk_flags": t.risk_flags,
            "pending_turn": bool(t.checkpoint.get("pending_turn")), "report": engine.call_report(t),
            "also": t.checkpoint.get("also") or [],
            "active_call": {"id": active.id, "mode": active.mode, "phase": engine.live_phase(t)} if active else None,
            "calls": [{"id": c.id, "mode": c.mode, "status": c.status, "created_at": c.created_at,
                       "ended_at": c.ended_at, "failure_reason": c.failure_reason} for c in t.calls],
            "turns": [{"id": x.id, "call_id": x.call_id, "speaker": x.speaker, "text": x.text,
                       "language": x.language, "intent": x.intent, "created_at": x.created_at} for x in t.turns],
            "approvals": [{"id": a.id, "status": a.status, "payload": a.payload, "reasons": a.reasons,
                           "decided_at": a.decided_at, "created_at": a.created_at} for a in t.approvals],
            "events": [{"actor": e.actor, "kind": e.kind, "detail": e.detail, "at": e.created_at}
                       for e in t.events[-40:]]}


class TaskIn(BaseModel):
    request: str = Field(min_length=5, max_length=3000)
    contact_id: str | None = None
    contact_name: str | None = Field(default=None, max_length=120)
    contact_phone: str | None = None
    recipient_language: str | None = None
    requester_language: str | None = None  # defaults to the account language


def _trigger_planning(db: DB, task: Task, user: User, bg: BackgroundTasks | None = None):
    if config.SYNC_PLANNING:
        try:
            engine.run_planning(db, task, user)
            db.commit()
            whatsapp.deliver(db, user.id)
        except Exception:
            db.rollback()
            log.exception("planning failed for %s", task.id)
    elif bg:
        bg.add_task(_plan_in_background, task.id)


def _plan_in_background(task_id: str):
    with SessionLocal() as db:
        task = db.get(Task, task_id)
        try:
            engine.run_planning(db, task, db.get(User, task.user_id))
            db.commit()
            whatsapp.deliver(db, task.user_id)
        except Exception:
            db.rollback()
            log.exception("planning failed for %s", task_id)  # worker retries stuck PLANNING tasks


@app.get("/api/tasks")
def list_tasks(user: User = Depends(current_user), db: DB = Depends(get_db)):
    tasks = db.scalars(select(Task).where(Task.user_id == user.id).order_by(Task.updated_at.desc()).limit(100))
    return [task_out(t, full=False) for t in tasks]


@app.post("/api/tasks")
def create_task(body: TaskIn, bg: BackgroundTasks, user: User = Depends(current_user), db: DB = Depends(get_db)):
    requester_language = body.requester_language or user.language
    if not requester_language:
        raise HTTPException(422, "Choose your preferred language first")
    if requester_language not in LANGUAGES:
        raise HTTPException(422, "Unsupported language")
    if body.recipient_language and body.recipient_language not in LANGUAGES:
        raise HTTPException(422, "Unsupported recipient language")
    if body.contact_phone and not engine.normalize_phone(body.contact_phone):
        raise HTTPException(422, "Phone number must be exactly 10 digits")
    task = engine.create_task(db, user, body.request, requester_language, body.recipient_language)
    if body.contact_id or body.contact_phone or body.contact_name:
        engine.resolve_contact(db, task, body.contact_name, body.contact_phone, body.contact_id)
    engine.begin_planning(db, task)
    db.commit()
    _trigger_planning(db, task, user, bg)
    return task_out(task)


@app.get("/api/tasks/{tid}")
def get_task(tid: str, bg: BackgroundTasks, user: User = Depends(current_user), db: DB = Depends(get_db)):
    task = own_task(db, user, tid)
    if engine.settle_live_call(db, task, user):  # a real call: has it ended, is its result overdue or unread?
        db.commit()
        _start_reading(bg, task)
        _tell_whatsapp(bg, user.id)
    return task_out(task)


@app.delete("/api/tasks/{tid}")
def delete_task(tid: str, user: User = Depends(current_user), db: DB = Depends(get_db)):
    task = own_task(db, user, tid)
    if engine.active_call(task):
        raise HTTPException(409, "Stop the call before deleting the task")
    db.delete(task)  # cascades turns, calls, approvals, events, jobs
    db.commit()
    return {"ok": True}


class InputsIn(BaseModel):
    note: str | None = Field(default=None, max_length=1000)
    contact_id: str | None = None
    contact_name: str | None = Field(default=None, max_length=120)
    contact_phone: str | None = None
    recipient_language: str | None = None


@app.post("/api/tasks/{tid}/inputs")
def task_inputs(tid: str, body: InputsIn, bg: BackgroundTasks, user: User = Depends(current_user),
                db: DB = Depends(get_db)):
    task = own_task(db, user, tid)
    if body.contact_id:
        own_contact(db, user, body.contact_id)
    engine.provide_inputs(db, task, user, body.note, body.contact_id, body.contact_name,
                          body.contact_phone, body.recipient_language)
    db.commit()
    _trigger_planning(db, task, user, bg)
    return task_out(task)


class DecisionIn(BaseModel):
    decision: Literal["approve", "reject", "edit"]
    instruction: str | None = Field(default=None, max_length=1000)
    contact_phone: str | None = None
    contact_id: str | None = None


@app.post("/api/tasks/{tid}/approvals/{aid}")
def decide(tid: str, aid: str, body: DecisionIn, bg: BackgroundTasks, user: User = Depends(current_user),
           db: DB = Depends(get_db)):
    task = own_task(db, user, tid)
    approval = db.get(Approval, aid)
    if not approval or approval.task_id != task.id:
        raise HTTPException(404, "Approval not found")
    if body.contact_id:
        own_contact(db, user, body.contact_id)
    engine.decide_approval(db, task, user, approval, body.decision, body.instruction,
                           body.contact_phone, body.contact_id)
    db.commit()
    if task.state == "PLANNING":
        _trigger_planning(db, task, user, bg)
    return task_out(task)


@app.post("/api/tasks/{tid}/retry")
def retry(tid: str, user: User = Depends(current_user), db: DB = Depends(get_db)):
    task = own_task(db, user, tid)
    engine.retry(db, task, user)
    db.commit()
    return task_out(task)


class FollowUpIn(BaseModel):
    decision: Literal["call", "dismiss"]


@app.post("/api/tasks/{tid}/follow-up")
def follow_up(tid: str, body: FollowUpIn, user: User = Depends(current_user), db: DB = Depends(get_db)):
    task = own_task(db, user, tid)
    engine.follow_up_decision(db, task, user, body.decision)
    db.commit()
    return task_out(task)


class AuthorizeIn(BaseModel):
    authorized: bool


@app.post("/api/tasks/{tid}/follow-up-authorization")
def authorize_follow_up(tid: str, body: AuthorizeIn, user: User = Depends(current_user), db: DB = Depends(get_db)):
    task = own_task(db, user, tid)
    if task.state != "WAITING_FOLLOW_UP":
        raise HTTPException(409, "No follow-up is scheduled")
    task.follow_up_authorized = body.authorized
    engine.log(db, task, user.id, "follow_up_authorization", authorized=body.authorized)
    db.commit()
    return task_out(task)


@app.post("/api/tasks/{tid}/cancel")
def cancel(tid: str, user: User = Depends(current_user), db: DB = Depends(get_db)):
    task = own_task(db, user, tid)
    engine.cancel(db, task, user)
    db.commit()
    return task_out(task)


@app.post("/api/tasks/{tid}/takeover")
def takeover(tid: str, user: User = Depends(current_user), db: DB = Depends(get_db)):
    task = own_task(db, user, tid)
    engine.take_over(db, task, user)
    db.commit()
    return task_out(task)


@app.post("/api/tasks/{tid}/resolve")
def resolve(tid: str, user: User = Depends(current_user), db: DB = Depends(get_db)):
    task = own_task(db, user, tid)
    engine.mark_resolved(db, task, user)
    db.commit()
    return task_out(task)


# ---------------------------------------------------------------- simulated call console
# The recipient's side is typed/spoken by a person at the console. Clearly labelled; never a real call.

class SimReplyIn(BaseModel):
    call_id: str
    text: str = Field(min_length=1, max_length=2000)
    idempotency_key: str = Field(min_length=8, max_length=100)


@app.post("/api/tasks/{tid}/sim/reply")
def sim_reply(tid: str, body: SimReplyIn, user: User = Depends(current_user), db: DB = Depends(get_db)):
    task = own_task(db, user, tid)
    engine.recipient_says(db, task, user, body.call_id, body.text, body.idempotency_key)
    db.commit()
    return task_out(task)


class SimOutcomeIn(BaseModel):
    call_id: str
    outcome: Literal["no_answer", "busy", "rejected", "disconnected", "failed"]


@app.post("/api/tasks/{tid}/sim/outcome")
def sim_outcome(tid: str, body: SimOutcomeIn, user: User = Depends(current_user), db: DB = Depends(get_db)):
    task = own_task(db, user, tid)
    if engine.live_phase(task):
        raise HTTPException(409, "This is a real phone call: its outcome comes from the phone line")
    engine.call_outcome(db, task, user, body.call_id, body.outcome)
    db.commit()
    return task_out(task)


# ---------------------------------------------------------------- real calls: the result from Sarvam Voice Agents
# Sarvam posts here when a call it placed for Kuroko has ended. Nobody is signed in on this route: the address
# itself carries a signature for that one call (voice.result_url), and anything else gets a 404.

def _read_call(task_id: str):
    with SessionLocal() as db:
        task = db.get(Task, task_id)
        try:
            if task and engine.read_live_call(db, task, db.get(User, task.user_id)):
                db.commit()
                whatsapp.deliver(db, task.user_id)
        except Exception:
            db.rollback()
            log.exception("reading the call for %s failed", task_id)  # opening the task tries again


def _start_reading(bg: BackgroundTasks, task: Task):
    """A real call has just ended: read its transcript without holding up the request that noticed."""
    if not engine.needs_reading(task):
        return
    if config.SYNC_PLANNING:
        _read_call(task.id)
    else:
        bg.add_task(_read_call, task.id)


def _deliver_whatsapp(user_id: str):
    with SessionLocal() as db:
        whatsapp.deliver(db, user_id)


def _tell_whatsapp(bg: BackgroundTasks, user_id: str):
    """Send what this request queued for the user's WhatsApp, without holding the request up where possible."""
    if config.SYNC_PLANNING:
        _deliver_whatsapp(user_id)
    else:
        bg.add_task(_deliver_whatsapp, user_id)


@app.post("/api/voice/result/{call_id}/{signature}")
def voice_result(call_id: str, signature: str, bg: BackgroundTasks, payload: dict = Body(...),
                 db: DB = Depends(get_db)):
    if config.TELEPHONY_MODE != "sarvam" or not hmac.compare_digest(signature, voice.signature(call_id)):
        raise HTTPException(404, "Not found")
    call = db.get(CallAttempt, call_id)
    task = db.get(Task, call.task_id) if call and call.mode == "sarvam" else None
    if not task:
        raise HTTPException(404, "Not found")
    live = task.checkpoint.get("live") or {}
    expected = live.get("attempt_id")
    if call.status != "in_progress" or live.get("review") or \
            (expected and payload.get("attempt_id") not in (None, expected)):
        return {"ok": True, "ignored": True}  # a repeat, a call Kuroko stopped waiting for, or another attempt
    engine.live_result(db, task, db.get(User, task.user_id), call, payload)
    db.commit()
    _start_reading(bg, task)
    _tell_whatsapp(bg, task.user_id)
    return {"ok": True}


# ---------------------------------------------------------------- WhatsApp (Meta Cloud API)

@app.get("/api/whatsapp")
def whatsapp_status(user: User = Depends(current_user), db: DB = Depends(get_db)):
    return whatsapp.status(db, user)


@app.post("/api/whatsapp/link")
def whatsapp_link(user: User = Depends(current_user), db: DB = Depends(get_db)):
    """A fresh one-time code, inside a link that opens WhatsApp with the message already typed."""
    if not config.WHATSAPP_ON:
        raise HTTPException(404, "WhatsApp isn't set up on this server")
    if engine.is_guest(user):
        raise HTTPException(403, "Create an account first: guests can't make real calls")
    if not user.language:
        raise HTTPException(422, "Choose your preferred language first")
    out = whatsapp.start_link(db, user)
    db.commit()
    return out


@app.delete("/api/whatsapp/link")
def whatsapp_unlink(user: User = Depends(current_user), db: DB = Depends(get_db)):
    whatsapp.unlink(db, user)
    db.commit()
    return whatsapp.status(db, user)


@app.get("/api/whatsapp/webhook")
def whatsapp_verify(request: Request):
    """Meta checks the address once, when it is saved in their dashboard: repeat the challenge to prove it is ours."""
    q = request.query_params
    if not config.WHATSAPP_ON or q.get("hub.mode") != "subscribe" or not hmac.compare_digest(
            q.get("hub.verify_token", "").encode(), config.WHATSAPP_VERIFY_TOKEN.encode()):
        raise HTTPException(404, "Not found")
    return Response(q.get("hub.challenge", ""), media_type="text/plain")


async def _meta_payload(request: Request) -> dict:
    """What Meta posted, once its signature proves it is from Meta. Anything else gets a 404."""
    raw = await request.body()
    if not config.WHATSAPP_ON or not whatsapp.signed_by_meta(raw, request.headers.get("X-Hub-Signature-256", "")):
        raise HTTPException(404, "Not found")
    return json.loads(raw)


@app.post("/api/whatsapp/webhook")
def whatsapp_webhook(bg: BackgroundTasks, payload: dict = Depends(_meta_payload), db: DB = Depends(get_db)):
    """Messages arrived. The answer is never in this response: planning can take longer than Meta waits, so every
    reply is sent as a message of its own. If Meta gives up and posts the same message again, it is ignored."""
    for phone in whatsapp.receive(db, payload):
        if config.SYNC_PLANNING:
            whatsapp.run_inbox(phone)
        else:
            bg.add_task(whatsapp.run_inbox, phone)
    return {"ok": True}


# ---------------------------------------------------------------- rehearsal stand-in
# No phone line is connected yet, so a call is a rehearsal. Sarvam 105B can play the person being called,
# which lets a rehearsal run hands-free. The agent side is the real engine.

CONTACT_SYSTEM = """You are role-playing the person who answers a phone call, for a product demo. The
caller is an AI assistant. Speak ONLY %s, naturally, 1-2 short spoken sentences, no markdown.
Never switch to another language or mix in English, even if the assistant does.
Be cooperative and polite. Infer who you are from the goal (e.g. a bus conductor, a shop owner).
The FIRST time the assistant asks for the key information, answer vaguely (e.g. "it's nearby",
"soon", "almost there") without any number or specific detail. When it asks again more specifically,
give a specific, plausible answer (e.g. "about 15 minutes"). If it reads facts back to you, confirm
them. If it says goodbye, say goodbye briefly.
Return ONLY JSON: {"text": "<your reply in %s>", "english": "<English translation>"}"""


class ContactLine(BaseModel):
    text: str = Field(min_length=1, max_length=600)
    english: str = Field(min_length=1, max_length=600)


@app.post("/api/tasks/{tid}/stand-in/reply")
def stand_in_reply(tid: str, user: User = Depends(current_user), db: DB = Depends(get_db)):
    """The simulated contact's next line (not stored; the client sends it through /sim/reply)."""
    task = own_task(db, user, tid)
    call = engine.active_call(task)
    if not call or call.mode != "simulated":
        raise HTTPException(409, "No rehearsal call is in progress")
    lang = engine.lang_name(task.recipient_language)
    voice = sarvam.CONTACT_VOICES.get(task.recipient_language or "en-IN")
    line = llm.ask_json(CONTACT_SYSTEM % (lang, lang) + sarvam.gender_rule(task.recipient_language, voice), json.dumps({
        "goal": task.goal, "context": task.checkpoint.get("context_for_call", ""),
        "conversation": engine._transcript(task, call.id)}, ensure_ascii=False), ContactLine)
    try:
        lang_code = task.recipient_language or "en-IN"
        audio = base64.b64encode(sarvam.synthesize(line.text, lang_code, voice)).decode()
    except ProviderError as e:
        log.warning("stand-in audio failed: %s", e)
        audio = None  # the rehearsal continues with text only
    engine.track(db, user.id, "stand_in")
    db.commit()
    return {"text": line.text, "english": line.english, "audio_mp3_b64": audio}


class SubtitlesIn(BaseModel):
    texts: list[str] = Field(min_length=1, max_length=10)
    target: str = "en-IN"


@app.post("/api/subtitles")
def subtitles(body: SubtitlesIn, user: User = Depends(current_user)):
    """Subtitles in the requester's language for lines spoken in another one (Sarvam 105B, with Mayura as the
    fallback). Text only, never spoken."""
    if body.target not in LANGUAGES:
        raise HTTPException(422, "Unsupported language")
    return {"subtitles": engine.subtitles(body.texts, body.target)}


# ---------------------------------------------------------------- speech (Saaras / Bulbul)

@app.post("/api/stt")
async def stt(audio: UploadFile = File(...), language: str = Form(...), user: User = Depends(current_user),
              db: DB = Depends(get_db)):
    data = await audio.read()
    if not data:
        raise HTTPException(422, "No audio received")
    if len(data) > 5_000_000:
        raise HTTPException(413, "Recording too long (30 s max)")
    text = sarvam.transcribe(data, audio.filename or "speech.wav", language)
    engine.track(db, user.id, "voice_input", language=language)
    db.commit()
    return {"transcript": text, "empty": not text}


@app.get("/api/tasks/{tid}/turns/{turn_id}/audio")
def turn_audio(tid: str, turn_id: str, user: User = Depends(current_user), db: DB = Depends(get_db)):
    task = own_task(db, user, tid)
    turn = next((x for x in task.turns if x.id == turn_id), None)
    if not turn:
        raise HTTPException(404, "Turn not found")
    audio = sarvam.synthesize(turn.text, turn.language or task.recipient_language)
    engine.track(db, user.id, "listened", what="line")
    db.commit()
    return Response(audio, media_type="audio/mpeg")


# The mascot's hello, one fixed line per language. Fixed, so this is never an open text-to-speech endpoint.
KUROKO_HELLO = {
    "en-IN": "Hello!", "hi-IN": "नमस्ते!", "gu-IN": "નમસ્તે!", "ta-IN": "வணக்கம்!", "te-IN": "నమస్కారం!", "kn-IN": "ನಮಸ್ಕಾರ!",
    "ml-IN": "നമസ്കാരം!", "mr-IN": "नमस्कार!", "bn-IN": "নমস্কার!", "pa-IN": "ਸਤ ਸ੍ਰੀ ਅਕਾਲ!", "od-IN": "ନମସ୍କାର!",
}
_hello_audio: dict[str, bytes] = {}


@app.get("/api/kuroko/hello/{language}")
def kuroko_hello(language: str, user: User = Depends(current_user)):
    """Kuroko saying hello in one of its languages (Bulbul). Each line is made once and then reused."""
    if language not in KUROKO_HELLO:
        raise HTTPException(404, "Kuroko doesn't speak that language yet")
    if language not in _hello_audio:
        _hello_audio[language] = sarvam.synthesize(KUROKO_HELLO[language], language)
    return Response(_hello_audio[language], media_type="audio/mpeg", headers={"Cache-Control": "private, max-age=86400"})


@app.get("/api/tasks/{tid}/summary/audio")
def summary_audio(tid: str, user: User = Depends(current_user), db: DB = Depends(get_db)):
    task = own_task(db, user, tid)
    if not task.result_summary:
        raise HTTPException(404, "No summary yet")
    audio = sarvam.synthesize(task.result_summary, task.requester_language)
    engine.track(db, user.id, "listened", what="summary")
    db.commit()
    return Response(audio, media_type="audio/mpeg")


# ---------------------------------------------------------------- usage and the owner's insights

class UsageIn(BaseModel):
    """Something done on the screen that the backend cannot see: a page opened, the mascot played with."""
    kind: Literal["screen", "mascot", "report"]
    name: str = Field(min_length=1, max_length=40, pattern=r"^[a-z0-9_-]+$")


@app.post("/api/usage")
def usage(body: UsageIn, user: User = Depends(current_user), db: DB = Depends(get_db)):
    engine.track(db, user.id, body.kind, name=body.name)
    db.commit()
    return {"ok": True}


@app.get("/api/owner/insights")
def owner_insights(days: int = 14, user: User = Depends(current_user), db: DB = Depends(get_db)):
    if not engine.is_owner(user):
        raise HTTPException(404, "Not found")  # to everyone else this page does not exist
    return insights.build(db, user, min(max(days, 1), 90))


# ---------------------------------------------------------------- the worker, as a scheduled request

@app.api_route("/api/cron/tick", methods=["GET", "POST"])
def cron_tick(request: Request, db: DB = Depends(get_db)):
    """One full pass of the worker, for a host that cannot run it as a process. The caller (Vercel Cron, or any
    scheduler) proves itself with CRON_SECRET; without the secret set, this address does not exist."""
    sent = request.headers.get("authorization", "")
    if not config.CRON_SECRET or not hmac.compare_digest(sent.encode(), f"Bearer {config.CRON_SECRET}".encode()):
        raise HTTPException(404, "Not found")
    return {"ok": True, **worker.tick(db, purge=True)}


# ---------------------------------------------------------------- notifications & push

@app.get("/api/notifications")
def notifications(user: User = Depends(current_user), db: DB = Depends(get_db)):
    if config.JOBS_ON_REQUEST:  # no worker process on this host: this user's due redials and follow-ups run now
        try:
            worker.process_jobs(db, user_id=user.id)
            whatsapp.deliver(db, user.id)
        except Exception:
            db.rollback()
            log.exception("running the due jobs of %s failed", user.id)
    rows = db.scalars(select(Notification).where(Notification.user_id == user.id)
                      .order_by(Notification.created_at.desc()).limit(50))
    return [{"id": n.id, "task_id": n.task_id, "kind": n.kind, "title": n.title, "body": n.body,
             "read": n.read, "created_at": n.created_at} for n in rows]


@app.post("/api/notifications/read")
def mark_read(user: User = Depends(current_user), db: DB = Depends(get_db)):
    for n in db.scalars(select(Notification).where(Notification.user_id == user.id, Notification.read.is_(False))):
        n.read = True
    db.commit()
    return {"ok": True}


class PushIn(BaseModel):
    endpoint: str = Field(max_length=2000)
    keys: dict[str, str]


@app.post("/api/push/subscribe")
def subscribe(body: PushIn, user: User = Depends(current_user), db: DB = Depends(get_db)):
    if not body.endpoint.startswith("https://") or not {"p256dh", "auth"} <= body.keys.keys():
        raise HTTPException(422, "Invalid subscription")
    sub = db.scalar(select(PushSubscription).where(PushSubscription.endpoint == body.endpoint))
    if sub:
        sub.user_id, sub.p256dh, sub.auth = user.id, body.keys["p256dh"], body.keys["auth"]
    else:
        db.add(PushSubscription(user_id=user.id, endpoint=body.endpoint, p256dh=body.keys["p256dh"],
                                auth=body.keys["auth"]))
    db.commit()
    return {"ok": True}
