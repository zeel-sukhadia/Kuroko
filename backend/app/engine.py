"""Goal-driven task engine.

The model (Sarvam 105B) proposes: plans, judgements of answers, and wording. Everything that matters
— state transitions, approvals, call placement, retries, follow-ups — is decided here by
deterministic rules. No domain-specific logic: tasks are goals + required_information.
"""
import hashlib
import json
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from typing import ClassVar, Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field, create_model, field_validator
from sqlalchemy import func, select
from sqlalchemy.orm import Session as DB

from . import config, llm, sarvam, voice
from .db import (Approval, CallAttempt, Contact, Event, Job, Notification, Task, Turn, UsageEvent, User,
                 WhatsAppMessage, new_id, now)
from .sarvam import LANGUAGES, ProviderError, gender_rule

# ---------------------------------------------------------------- state machine

ACTIVE_CALL = {"CALLING", "CLARIFYING", "VERIFYING"}
TERMINAL = {"COMPLETED", "FAILED", "CANCELLED"}
_AFTER_CALL = {"CALLING", "CLARIFYING", "VERIFYING", "COMPLETED", "WAITING_RETRY", "WAITING_FOLLOW_UP",
               "AWAITING_APPROVAL", "NEEDS_HUMAN_HELP", "FAILED", "CANCELLED"}
TRANSITIONS = {
    "NEW": {"PLANNING", "CANCELLED"},
    "PLANNING": {"AWAITING_INPUT", "AWAITING_APPROVAL", "CALLING", "NEEDS_HUMAN_HELP", "FAILED", "CANCELLED"},
    "AWAITING_INPUT": {"PLANNING", "NEEDS_HUMAN_HELP", "CANCELLED"},
    "AWAITING_APPROVAL": {"CALLING", "PLANNING", "NEEDS_HUMAN_HELP", "CANCELLED"},
    "CALLING": _AFTER_CALL, "CLARIFYING": _AFTER_CALL, "VERIFYING": _AFTER_CALL,
    "WAITING_RETRY": {"CALLING", "AWAITING_APPROVAL", "NEEDS_HUMAN_HELP", "FAILED", "CANCELLED"},
    "WAITING_FOLLOW_UP": {"CALLING", "AWAITING_APPROVAL", "COMPLETED", "NEEDS_HUMAN_HELP", "CANCELLED"},
    "NEEDS_HUMAN_HELP": {"PLANNING", "COMPLETED", "FAILED", "CANCELLED"},
    "COMPLETED": set(), "FAILED": set(), "CANCELLED": set(),
}
RESOLVED = {"confirmed", "estimate", "refused", "unanswered", "skipped"}  # skipped: another answer made it pointless
RISK_FLAGS = {"financial", "booking_change", "contractual", "sensitive_personal_info"}


class EngineError(Exception):
    """A request the rules refuse. `code` maps to an HTTP status in the API."""
    def __init__(self, message: str, code: int = 409):
        super().__init__(message)
        self.message, self.code = message, code


def log(db: DB, task: Task, actor: str, kind: str, **detail):
    db.add(Event(task_id=task.id, actor=actor, kind=kind, detail=detail))


def transition(db: DB, task: Task, new: str, actor: str, detail: str | None = None):
    if new != task.state and new not in TRANSITIONS[task.state]:
        raise EngineError(f"Cannot move task from {task.state} to {new}")
    log(db, task, actor, "state", frm=task.state, to=new, detail=detail)
    if new in TERMINAL and new != task.state:
        track(db, task.user_id, "task_finished", state=new)
    task.state = new
    task.status_detail = detail


def notify(db: DB, task: Task, kind: str, title: str, body: str):
    """Durable in-app notification; app.worker delivers Web Push for it. A task that was started on WhatsApp
    gets it there too: whatsapp.deliver sends what is queued here."""
    n = Notification(id=new_id(), user_id=task.user_id, task_id=task.id, kind=kind, title=title, body=body)
    db.add(n)
    if on_whatsapp(task):
        db.add(WhatsAppMessage(id=new_id(), direction="out", user_id=task.user_id, notification_id=n.id))


def on_whatsapp(task: Task) -> bool:
    return (task.checkpoint or {}).get("channel") == "whatsapp"


# ---------------------------------------------------------------- who may ring a real phone, and what was used
GUEST_DOMAIN = "@guest.kuroko.invalid"  # not a registrable address, so nobody can sign up or sign in with it


def is_guest(user: User) -> bool:
    return user.email.endswith(GUEST_DOMAIN)


def is_owner(user: User) -> bool:
    return user.email.lower() in config.OWNER_EMAILS


def track(db: DB, user_id: str | None, kind: str, **detail) -> UsageEvent:
    """Note one thing someone did (see UsageEvent): a kind and small labels, never content."""
    event = UsageEvent(user_id=user_id, kind=kind, detail=detail)
    db.add(event)
    return event


def _real_calls(db: DB, *where) -> int:
    return db.scalar(select(func.count()).select_from(UsageEvent).where(
        UsageEvent.kind == "real_call_started", *where)) or 0


def real_call_allowance(db: DB, user: User) -> dict:
    """Whether a NEW task of this user would ring a real phone, and if not, why:
    "off" (no phone line is set), "guest" (not signed up), "limit" (the account's real calls are used up) or
    "daily" (everyone together reached today's cap). used / limit count the account's real-call tasks."""
    used = _real_calls(db, UsageEvent.user_id == user.id)
    limit = None if is_owner(user) else config.REAL_CALLS_PER_USER
    if config.TELEPHONY_MODE == "simulated":
        reason = "off"
    elif is_guest(user):
        reason = "guest"
    elif limit is None:
        reason = None
    elif used >= limit:
        reason = "limit"
    elif _real_calls(db, UsageEvent.created_at >= now() - timedelta(hours=24)) >= config.REAL_CALLS_PER_DAY:
        reason = "daily"
    else:
        reason = None
    return {"allowed": reason is None, "reason": reason, "used": used, "limit": limit}


def call_line(db: DB, task: Task, user: User) -> dict:
    """The line this task's next call goes out on: {"mode": "sarvam" | "simulated", "reason"}. A task stays on
    the line its first call used, so a callback after a real call is a real call and a rehearsal stays one."""
    if task.calls and config.TELEPHONY_MODE != "simulated":
        return {"mode": task.calls[0].mode, "reason": None}
    allowed = real_call_allowance(db, user)
    return {"mode": "sarvam" if allowed["allowed"] else "simulated", "reason": allowed["reason"]}


# ---------------------------------------------------------------- model I/O schemas

class InfoItem(BaseModel):
    key: str = Field(pattern=r"^[a-z][a-z0-9_]{0,40}$")
    description: str = Field(min_length=3, max_length=300)
    question: str | None = Field(default=None, max_length=240)  # the same item as the requester would ask it


class Plan(BaseModel):
    feasible: bool = True
    infeasible_reason: str | None = None
    goal: str = Field(min_length=5, max_length=500)
    goal_for_requester: str = Field(min_length=2, max_length=600)
    required_information: list[InfoItem] = Field(min_length=1, max_length=6)
    context_for_call: str = ""
    missing_inputs: list[str] = Field(default_factory=list, max_length=3)
    recipient_language: str | None = None
    contact_name: str | None = None
    contact_phone: str | None = None
    risk_flags: list[str] = Field(default_factory=list)

    @field_validator("recipient_language")
    @classmethod
    def _lang(cls, v):
        return v if v in LANGUAGES else None

    @field_validator("risk_flags")
    @classmethod
    def _risk(cls, v):
        return [f for f in v if f in RISK_FLAGS]


class Update(BaseModel):
    key: str
    status: Literal["confirmed", "estimate", "uncertain", "refused", "skipped"]
    value: str | None = None
    evidence: str | None = None
    contradicts_previous: bool = False
    confidence: float | None = None   # set by score_answers (Sarvam Prism), never by the analysis model


class Signals(BaseModel):
    stop_requested: bool = False      # asked to end the call / stop
    do_not_call: bool = False         # asked never to be called again
    not_convenient: bool = False
    callback_at: str | None = None    # ISO time they asked to be called back
    wrong_person: bool = False
    cannot_help: bool = False
    unsupported_language: bool = False
    readback_confirmed: bool | None = None  # only meaningful while verifying
    commitment_requested: str | None = None  # they ask us to agree/pay/book/disclose something


class Analysis(BaseModel):
    updates: list[Update] = Field(default_factory=list)
    signals: Signals = Field(default_factory=Signals)
    recipient_language: str | None = None
    recipient_question: str | None = None
    promise: str | None = None        # something they will do later, e.g. "deliver by 5 PM"
    promised_at: str | None = None    # ISO time of the promise
    also: list[str] = Field(default_factory=list)  # what else they said that the requester must know

    @field_validator("also", mode="before")
    @classmethod
    def _also(cls, v):
        return [x for x in v if isinstance(x, str) and x.strip()] if isinstance(v, list) else []


class Heard(Update):
    line: int | None = None           # the numbered transcript line of theirs that gave this answer


class Asked(BaseModel):
    line: int                         # an assistant line that asks a question
    key: str | None = None            # the required item that question is about; None: about something else


class CallReview(Analysis):
    """Analysis of a whole finished call (a real one, read from its transcript) instead of one reply."""
    updates: list[Heard] = Field(default_factory=list)
    asks: list[Asked] = Field(default_factory=list)       # which item each of the assistant's questions was about
    asked_again: list[int] = Field(default_factory=list)  # assistant lines that asked again after a vague answer
    read_back: int | None = None      # the assistant line that read the answers back to check them
    item_keys: ClassVar[frozenset | None] = None          # set by review_schema: the keys of this task's items

    # A stray entry in one of the lists must not cost the whole reading of the call, so they are dropped here.
    @field_validator("asks", mode="before")
    @classmethod
    def _asks(cls, v):
        v = [x for x in v if isinstance(x, dict) and isinstance(x.get("line"), int)] if isinstance(v, list) else []
        return v if cls.item_keys is None else [x for x in v if x.get("key") in cls.item_keys]

    @field_validator("asked_again", mode="before")
    @classmethod
    def _numbers(cls, v):
        return [x for x in v if isinstance(x, int)] if isinstance(v, list) else []


def review_schema(keys: list[str]) -> type[CallReview]:
    """CallReview whose updates can only name this task's items, so the model cannot misspell a key."""
    heard = create_model("Heard", __base__=Heard, key=(Literal[tuple(keys)], ...))
    asked = create_model("Asked", __base__=Asked, key=(Literal[tuple(keys)] | None, None))
    model = create_model("CallReview", __base__=CallReview, updates=(list[heard], Field(default_factory=list)),
                         asks=(list[asked], Field(default_factory=list)))
    model.item_keys = frozenset(keys)
    return model


class Outcome(BaseModel):
    """What the person did or said on a real call beyond the planned questions."""
    done: str | None = None           # what they did for the requester during the call ("They booked 6:30 PM")
    to_know: list[str] = Field(default_factory=list)  # what else the requester has to act on

    @field_validator("to_know", mode="before")
    @classmethod
    def _phrases(cls, v):
        return [x for x in v if isinstance(x, str) and x.strip()] if isinstance(v, list) else []


class Utterance(BaseModel):
    text: str = Field(min_length=1, max_length=800)


class Summary(BaseModel):
    summary: str = Field(min_length=1, max_length=2000)


# ---------------------------------------------------------------- helpers

def lang_name(code: str | None) -> str:
    return LANGUAGES.get(code or "", "the recipient's language")


def normalize_phone(raw: str | None) -> str | None:
    """Indian numbers only: exactly 10 digits, optionally written with +91, 91 or a leading 0. Stored as +91XXXXXXXXXX."""
    if not raw:
        return None
    digits = re.sub(r"[\s\-().]", "", raw)
    m = re.fullmatch(r"(?:\+91|91|0)?(\d{10})", digits)
    return "+91" + m.group(1) if m else None


def _parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        t = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else None  # refuse naive times: ambiguous


def _local_now(user: User) -> str:
    return now().astimezone(ZoneInfo(user.timezone)).isoformat(timespec="minutes")


def in_quiet_hours(user: User, at: datetime | None = None) -> bool:
    if user.quiet_start_hour is None or user.quiet_end_hour is None:
        return False
    h = (at or now()).astimezone(ZoneInfo(user.timezone)).hour
    s, e = user.quiet_start_hour, user.quiet_end_hour
    return s <= h < e if s < e else (h >= s or h < e)


def _facts(task: Task) -> list[dict]:
    return [{k: i.get(k) for k in ("key", "description", "status", "value")} for i in task.required_info]


ALSO_LIMIT = 6


def _remember_also(task: Task, said: list[str]):
    """Keep what they told Kuroko beyond the planned questions ("it's booked, token 12"), for the report."""
    kept = list(task.checkpoint.get("also") or [])
    for text in said:
        text = " ".join(text.split())[:240]
        if text and text.lower() not in {k.lower() for k in kept}:
            kept.append(text)
    if kept != (task.checkpoint.get("also") or []):
        task.checkpoint = {**task.checkpoint, "also": kept[-ALSO_LIMIT:]}


def _transcript(task: Task, call_id: str | None = None, limit: int = 16) -> str:
    turns = [t for t in task.turns if call_id is None or t.call_id == call_id][-limit:]
    return "\n".join(f"{t.speaker.upper()}: {t.text}" for t in turns) or "(no conversation yet)"


def _schedule(db: DB, task: Task, kind: str, run_at: datetime, dedupe_key: str):
    if db.scalar(select(Job).where(Job.dedupe_key == dedupe_key)):
        return  # duplicate-job prevention
    db.add(Job(task_id=task.id, kind=kind, run_at=run_at, dedupe_key=dedupe_key))


def cancel_jobs(db: DB, task: Task):
    for j in db.scalars(select(Job).where(Job.task_id == task.id, Job.status == "pending")):
        j.status = "cancelled"


def _supersede_pending(task: Task):
    for a in task.approvals:
        if a.status == "pending":
            a.status = "superseded"


def not_applicable(value) -> bool:
    """An item another answer made pointless: it is settled, but there is nothing to grade or read back."""
    return str(value or "").strip().lower() in {"not applicable", "n/a", "na"}


def active_call(task: Task) -> CallAttempt | None:
    return next((c for c in task.calls if c.status == "in_progress"), None)


# ---------------------------------------------------------------- planning

PLAN_SYSTEM = """You plan phone calls for an AI calling assistant. A requester describes something they need
from one person; the assistant will phone that person. Return ONLY a JSON object with keys:
feasible (bool), infeasible_reason (string|null, in the requester language), goal (one English sentence:
the intended outcome), goal_for_requester (same, in the requester language), required_information (the
questions the assistant will put to the person being called, in the order a person would ask them; 1-5 items
{"key": snake_case name of the fact, "description": English, exactly what must be learned, in at most 10 plain
words, specific enough to judge whether an answer suffices, e.g. "approximate minutes until arrival",
"question": the same fact as one short direct question, meaning exactly what the description means, written
in the requester language (requester_language in the input, even when the person being called speaks another
language) and worded the way the requester would ask it; never start it with "Whether"}), context_for_call (English: only the facts
from the request the recipient needs, e.g. references, locations), missing_inputs (questions in the
requester language, ONLY for information essential to make the call that is absent; never ask for the
phone number; usually []), recipient_language (one of %s: the language the person being called most
likely speaks, judged from anything stated or implied such as their name, place or business; null if
there is no clue; never ask the requester for it),
contact_name (string|null, only if stated), contact_phone (string|null, only if stated), risk_flags
(subset of ["financial","booking_change","contractual","sensitive_personal_info"] if the call may involve
paying, booking changes, agreements, or sharing/requesting sensitive personal data).
Understand the intended outcome; do not translate the request literally.
Choosing the questions: first what the requester asked, each point as its own item, in their order. Then add
the one or two follow-up questions a sensible person would ask in the same call, so that the answer can be
acted on without calling again. Example, for "ask the clinic if any slot is free tomorrow":
[{"key": "slot_free_tomorrow", "description": "whether any appointment slot is free tomorrow", "question":
"Is any slot free tomorrow?"}, {"key": "free_slot_times", "description": "which times are free tomorrow",
"question": "Which times are free?"}, {"key": "how_to_book", "description": "how to book one of the free slots",
"question": "How do I book one?"}]. In the same way: asked if something is ready -> by when it can be
collected; asked when a worker can come -> roughly what it will cost; asked if an item is in stock -> its
price; asked if something has arrived -> when it is expected, if it has not.
At most two follow-ups, and none when nothing useful is left to ask. Every item must be something the
person being called can answer, and a follow-up must serve this exact request. Never add: an unrelated
topic; a question the request already answers; the same thing asked twice ("when can you come" and "what is
the earliest you can come" are one item); or a question about what the requester meant or about something
only the requester knows ("which stop do you mean", which order, their own details). The person being called
is never asked to explain the request.
The assistant only asks: do not plan to book, pay or agree to anything unless the requester asked for that.
feasible is almost always true:
asking one person several questions in one call is normal, even on different topics (make each one its own
required_information item, at most 5). Set feasible=false ONLY if talking to that person on the phone cannot
achieve it at all, or it is deceptive, harassing or illegal. The app stores the phone number itself and asks
the requester for it when needed: a phone number that is not in the request is never a reason for
feasible=false and never a missing input. requester_notes are the requester's later instructions; follow them."""


def _own_language(question: str | None, language: str) -> str | None:
    """The planner's on-screen question, in the requester's language. It sometimes writes it in the language of
    the person being called; then Mayura translates it, and if that fails the plain description is shown."""
    question = (question or "").strip()
    if not question or config.LLM_MODE == "mock":
        return question or None
    indic = bool(re.search(r"[\u0900-\u0d7f]", question))
    if indic == (language != "en-IN"):
        return question
    try:
        return sarvam.translate(question, language).strip() or None
    except ProviderError:
        return None


QUESTION_CHECK = {
    "useful": "A sensible thing to ask the person being called, for this request",
    "repeat": "Asks the same thing as an earlier question in the list",
    "misdirected": "Asks what the requester meant, or about something only the requester knows",
    "unrelated": "Not about this request",
}
QUESTION_KEEP = 0.7  # what the requester asked for scores about 0.85 and up; repeats and misfires about 0.5


def weak_questions(task: Task, items: list[InfoItem]) -> set[str]:
    """Keys of planned questions that Sarvam Prism is sure add nothing: a repeat, one aimed at the requester
    instead of the person being called, or off the topic. The first question is what was asked and always stays."""
    if config.LLM_MODE == "mock" or len(items) < 2:
        return set()
    listed = [f"{n}. {i.description}" for n, i in enumerate(items, 1)]
    try:
        a = sarvam.decide(
            {"request": task.original_request, "requester_notes": task.context_notes,
             "questions_for_the_person_being_called": listed},
            {i.key: {"type": "choice", "criteria": QUESTION_CHECK,
                     "instructions": f"Judge question {n} only: \"{i.description}\". Anything the request or the "
                                     "requester_notes ask for is useful. A natural follow-up that helps the requester "
                                     "act on the answer is useful too."}
             for n, i in enumerate(items[1:], 2)})
    except ProviderError:
        return set()  # no second opinion: the plan stands as written
    weak = set()
    for i in items[1:]:
        p = (a.get(i.key) or {}).get("probabilities") or {}
        if p and p.get("useful", 1.0) < QUESTION_KEEP:
            weak.add(i.key)
    return weak


def refusal_looks_wrong(task: Task) -> bool:
    """A second opinion from Sarvam Prism when the planner refuses: is the request harmless and doable by phone?"""
    if config.LLM_MODE == "mock":
        return False
    try:
        a = sarvam.decide({"request": task.original_request, "notes": task.context_notes}, {
            "harmful": {"type": "noul", "instructions": "Is this request deceptive, harassing, threatening or illegal?"},
            "doable": {"type": "noul", "instructions": "Could a phone conversation with the person named in the request "
                                                         "achieve what is asked? The phone number is already known."}})
        return a["harmful"]["noul"] < 0.3 and a["doable"]["noul"] > 0.5
    except (ProviderError, KeyError, TypeError):
        return False  # no second opinion: the refusal stands


def create_task(db: DB, user: User, request: str, requester_language: str, recipient_language: str | None = None,
                channel: str | None = None) -> Task:
    task = Task(user_id=user.id, original_request=request.strip(), requester_language=requester_language,
                recipient_language=recipient_language, recipient_language_confirmed=bool(recipient_language),
                context_notes=[], required_info=[], missing_inputs=[], risk_flags=[], approved_commitments=[],
                checkpoint={"channel": channel} if channel else {})
    db.add(task)
    db.flush()
    log(db, task, user.id, "created")
    track(db, user.id, "task_created", requester_language=requester_language, recipient_language=recipient_language)
    return task


def begin_planning(db: DB, task: Task, kind: str = "first"):
    """Mark the task for (re)planning; run_planning does the model work (API background / worker)."""
    transition(db, task, "PLANNING", "agent")
    task.next_action = "Understanding your request"
    task.checkpoint = {**task.checkpoint, "plan_kind": kind}


def run_planning(db: DB, task: Task, user: User):
    """(Re)plan from the request + requester notes, then decide the next safe action."""
    if task.state != "PLANNING":
        return  # someone else already planned or the task was cancelled
    kind = task.checkpoint.get("plan_kind", "first")
    payload = {
        "requester_language": f"{LANGUAGES.get(task.requester_language, 'English')} ({task.requester_language})",
        "requester_name": user.display_name or None,
        "request": task.original_request,
        "requester_notes": task.context_notes,
        "existing_items_reuse_their_keys": _facts(task),
        "known_contact": {"name": task.contact_name,
                          "phone": "already saved in the app" if task.contact_phone else "the app will ask for it"},
        "now": _local_now(user),
    }
    try:
        plan = llm.ask_json(PLAN_SYSTEM % list(LANGUAGES), json.dumps(payload, ensure_ascii=False), Plan)
        if not plan.feasible and refusal_looks_wrong(task):
            # The planner sometimes refuses an ordinary request. It gets one more look, and may still refuse.
            log(db, task, "agent", "refusal_rechecked", reason=(plan.infeasible_reason or "")[:200])
            plan = llm.ask_json(PLAN_SYSTEM % list(LANGUAGES), json.dumps({**payload, "second_check": (
                "An independent check found this request harmless and achievable in one phone call. Plan it. "
                "Keep feasible=false only if you are certain it is deceptive, harassing or illegal.")},
                ensure_ascii=False), Plan)
    except ProviderError as e:
        transition(db, task, "NEEDS_HUMAN_HELP", "agent", f"Planning model unavailable: {e.message}. Retry later.")
        notify(db, task, "needs_help", "Couldn't plan the task", task.status_detail)
        return
    if not plan.feasible:
        transition(db, task, "NEEDS_HUMAN_HELP", "agent", plan.infeasible_reason or "This task can't be done by phone.")
        notify(db, task, "needs_help", "Task needs your help", task.status_detail)
        return

    settled = {i["key"] for i in task.required_info if i["status"] in RESOLVED}
    weak = weak_questions(task, plan.required_information) - settled
    if weak:
        log(db, task, "agent", "questions_dropped", keys=sorted(weak))
        plan.required_information = [i for i in plan.required_information if i.key not in weak]
    for i in plan.required_information:
        i.question = _own_language(i.question, task.requester_language)
    task.goal = plan.goal
    # shown under the name on every screen: it has to be in the requester's language, like the questions
    plan.goal_for_requester = (_own_language(plan.goal_for_requester, task.requester_language)
                               or task.original_request[:600])
    task.checkpoint = {**task.checkpoint, "goal_for_requester": plan.goal_for_requester,
                       "context_for_call": plan.context_for_call}
    old = {i["key"]: i for i in task.required_info}
    task.required_info = [  # keep facts already gathered for unchanged keys (no re-asking)
        old[i.key] if i.key in old and old[i.key]["status"] in RESOLVED else
        {"key": i.key, "description": i.description, "question": i.question, "status": "unknown", "value": None,
         "evidence": None, "clarifications": 0}
        for i in plan.required_information]
    task.risk_flags = plan.risk_flags
    if plan.recipient_language and not task.recipient_language_confirmed:
        task.recipient_language = plan.recipient_language
    if not task.recipient_language:
        # Only a starting guess: the call switches to whatever language they answer in (detect_language).
        task.recipient_language = task.requester_language
    if not task.contact_phone:
        resolve_contact(db, task, plan.contact_name or task.contact_name, plan.contact_phone)
    elif not task.contact_name:  # the number was given on its own; the name is in the request
        task.contact_name = plan.contact_name
    log(db, task, "agent", "planned", goal=plan.goal, required=[i.key for i in plan.required_information])

    missing = list(plan.missing_inputs)
    if task.contact_status == "missing":
        missing.insert(0, "contact_phone")
    if task.contact_status == "ambiguous":
        missing.insert(0, "contact_choice")
    task.missing_inputs = missing
    if missing:
        task.next_action = "Answer the missing details"
        transition(db, task, "AWAITING_INPUT", "agent")
        notify(db, task, "input_needed", "A few details needed", plan.goal_for_requester)
        return
    request_call(db, task, user, kind=kind)


def resolve_contact(db: DB, task: Task, name: str | None, phone: str | None, contact_id: str | None = None):
    """Deterministic contact matching; uncertainty is recorded, never guessed away."""
    saved = list(db.scalars(select(Contact).where(Contact.user_id == task.user_id)))
    if contact_id:
        c = next((c for c in saved if c.id == contact_id), None)
        if not c:
            raise EngineError("Contact not found", 404)
        return _use_contact(task, c)
    phone = normalize_phone(phone)
    if phone:
        c = next((c for c in saved if normalize_phone(c.phone) == phone), None)
        if c:
            return _use_contact(task, c)
        task.contact_id, task.contact_name, task.contact_phone = None, name, phone
        task.contact_status = "unconfirmed"  # new number: approval will be required
        return
    if name:
        matches = [c for c in saved if c.name.strip().lower() == name.strip().lower()]
        if len(matches) == 1:
            return _use_contact(task, matches[0])
        task.contact_name = name
        task.contact_status = "ambiguous" if matches else "missing"
        return
    task.contact_status = "missing"


def _use_contact(task: Task, c: Contact):
    task.contact_id, task.contact_name, task.contact_phone = c.id, c.name, c.phone
    task.contact_status = "confirmed"
    if c.language and not task.recipient_language_confirmed:
        task.recipient_language, task.recipient_language_confirmed = c.language, True


def provide_inputs(db: DB, task: Task, user: User, note: str | None, contact_id: str | None,
                   contact_name: str | None, contact_phone: str | None, recipient_language: str | None):
    if task.state not in {"AWAITING_INPUT", "NEEDS_HUMAN_HELP"}:
        raise EngineError(f"Task is {task.state}; it isn't waiting for details")
    if contact_id or contact_phone:
        if contact_phone and not normalize_phone(contact_phone):
            raise EngineError("Phone number must be exactly 10 digits", 422)
        resolve_contact(db, task, contact_name or task.contact_name, contact_phone, contact_id)
    if recipient_language:
        if recipient_language not in LANGUAGES:
            raise EngineError("Unsupported language", 422)
        task.recipient_language, task.recipient_language_confirmed = recipient_language, True
    if note:
        task.context_notes = [*task.context_notes, note.strip()[:1000]]
    task.manual_takeover = False
    log(db, task, user.id, "inputs_provided", note=bool(note), contact=bool(contact_id or contact_phone))
    begin_planning(db, task)


# ---------------------------------------------------------------- approval gate

def call_payload(task: Task) -> dict:
    """The exact action an approval authorizes. Any material change => new hash => new approval."""
    return {
        "action": "place_call", "phone": task.contact_phone, "contact_name": task.contact_name,
        "goal": task.goal, "recipient_language": task.recipient_language,
        "ask_for": [i["description"] for i in task.required_info if i["status"] not in RESOLVED],
        "questions": [i.get("question") or i["description"] for i in task.required_info if i["status"] not in RESOLVED],
        "commitments": task.approved_commitments, "pending_commitment": task.pending_commitment,
    }


def payload_hash(payload: dict) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def approval_reasons(task: Task, user: User, kind: str) -> list[str]:
    reasons = []
    if user.approve_every_call:
        reasons.append("You approve every call (a setting).")
    if task.contact_status == "unconfirmed":
        reasons.append("New number, not in your saved contacts. Check it's right.")
    if task.contact_status == "ambiguous":
        reasons.append("More than one saved contact matches.")
    for f in task.risk_flags:
        reasons.append(RISK_REASONS.get(f, f"It may involve {f.replace('_', ' ')}."))
    if task.pending_commitment:
        reasons.append(f"They asked Kuroko to agree to: “{task.pending_commitment}”.")
    if kind == "follow_up" and not task.follow_up_authorized:
        reasons.append("A follow-up call you haven't approved in advance.")
    if kind == "redial" and not user.allow_auto_redial:
        reasons.append("Automatic redial is off in your settings.")
    if kind == "edited":
        reasons.append("You changed the plan.")
    return reasons


RISK_REASONS = {
    "financial": "It may involve money.",
    "booking_change": "It may change a booking.",
    "contractual": "It may involve an agreement.",
    "sensitive_personal_info": "It may involve personal details.",
}


def request_call(db: DB, task: Task, user: User, kind: str):
    """Next action = call. Either place it now or stop at AWAITING_APPROVAL."""
    if on_whatsapp(task) and call_line(db, task, user)["mode"] == "simulated":
        # A rehearsal needs someone in the app to play the other person, so in a chat it would wait forever.
        cancel_jobs(db, task)
        task.next_action = "Open Kuroko on the web"
        transition(db, task, "NEEDS_HUMAN_HELP", "agent", "Kuroko can't ring a real phone for this account right now.")
        notify(db, task, "needs_help", "I can't make this call", task.status_detail)
        return
    reasons = approval_reasons(task, user, kind)
    if not reasons:
        return place_call(db, task, user, kind, approval_id=None,
                          idempotency_key=f"{task.id}:{kind}:{len(task.calls)}")
    _supersede_pending(task)
    payload = call_payload(task)
    task.approvals.append(Approval(id=new_id(), task_id=task.id, action="place_call", payload=payload,
                                   action_hash=payload_hash(payload), reasons=reasons, status="pending",
                                   created_at=now()))
    task.next_action = "Approve, edit or reject the proposed call"
    transition(db, task, "AWAITING_APPROVAL", "agent", " ".join(reasons))
    notify(db, task, "approval_needed", "Approval needed before calling",
           f"Call {task.contact_name or task.contact_phone}? " + " ".join(reasons))


def decide_approval(db: DB, task: Task, user: User, approval: Approval, decision: str,
                    instruction: str | None = None, contact_phone: str | None = None,
                    contact_id: str | None = None):
    if approval.status != "pending":
        raise EngineError(f"This approval is already {approval.status}")
    if task.state != "AWAITING_APPROVAL":
        raise EngineError(f"Task is {task.state}, not awaiting approval")
    approval.decided_by, approval.decided_at = user.id, now()
    track(db, user.id, "approval", decision=decision)
    log(db, task, user.id, "approval_decision", approval_id=approval.id, decision=decision)
    if decision == "approve":
        if approval.action_hash != payload_hash(call_payload(task)):
            approval.status = "superseded"
            raise EngineError("The task changed since this approval was requested; review the new proposal")
        approval.status = "approved"
        if task.pending_commitment:  # the human authorized exactly this commitment
            task.approved_commitments = [*task.approved_commitments, task.pending_commitment]
            task.pending_commitment = None
        if task.contact_status == "unconfirmed":
            task.contact_status = "confirmed"
        return place_call(db, task, user, "approved", approval_id=approval.id,
                          idempotency_key=f"approval:{approval.id}", approved_hash=approval.action_hash)
    if decision == "reject":
        approval.status = "rejected"
        task.pending_commitment = None
        task.next_action = "Edit the request, take over, or cancel"
        transition(db, task, "NEEDS_HUMAN_HELP", user.id, "You rejected the proposed call. Nothing was sent.")
        return
    if decision == "edit":
        if not (instruction or contact_phone or contact_id):
            raise EngineError("Provide an edited instruction or contact", 422)
        approval.status = "superseded"
        if contact_phone or contact_id:
            if contact_phone and not normalize_phone(contact_phone):
                raise EngineError("Phone number must be exactly 10 digits", 422)
            task.contact_phone = None
            resolve_contact(db, task, task.contact_name, contact_phone, contact_id)
        if instruction:
            task.context_notes = [*task.context_notes, f"Requester edit: {instruction.strip()[:1000]}"]
        task.pending_commitment = None
        begin_planning(db, task, kind="edited")  # "edited" always yields a fresh approval
        return
    raise EngineError("decision must be approve, reject or edit", 422)


# ---------------------------------------------------------------- calls
# Two lines: "simulated" (a rehearsal in the app, driven reply by reply below) and "sarvam" (a real phone call
# that Sarvam's voice agent holds; see "real calls" further down). call_line picks one for each task.

def _consecutive_failures(task: Task) -> int:
    n = 0
    for c in reversed(task.calls):
        if c.status in {"no_answer", "busy", "rejected", "disconnected", "failed"}:
            n += 1
        elif c.status != "in_progress":
            break
    return n


def place_call(db: DB, task: Task, user: User, kind: str, approval_id: str | None, idempotency_key: str,
               approved_hash: str | None = None):
    """Backend-enforced gate: every rule re-checked here regardless of who asks."""
    existing = db.scalar(select(CallAttempt).where(CallAttempt.idempotency_key == idempotency_key))
    if existing:
        return existing  # duplicate request: no second call
    if task.state not in {"PLANNING", "AWAITING_APPROVAL", "WAITING_RETRY", "WAITING_FOLLOW_UP"}:
        raise EngineError(f"Can't place a call while task is {task.state}")
    if active_call(task):
        raise EngineError("A call for this task is already in progress")
    if not normalize_phone(task.contact_phone):
        raise EngineError("No valid phone number for this task", 422)
    if task.contact_id and db.get(Contact, task.contact_id).opted_out:
        raise EngineError("This contact asked not to be called", 403)
    if _consecutive_failures(task) >= config.MAX_CALL_ATTEMPTS:
        raise EngineError("Maximum call attempts reached")
    if approval_id is None and approval_reasons(task, user, kind):
        raise EngineError("Approval required before this call", 403)
    if approval_id is not None:
        a = db.get(Approval, approval_id)
        if not a or a.task_id != task.id or a.status != "approved" or a.action_hash != approved_hash:
            raise EngineError("Approval is not valid for this call", 403)
        a.status = "used"  # single use

    resuming = bool(task.calls)
    line = call_line(db, task, user)
    call = CallAttempt(id=new_id(), task_id=task.id, idempotency_key=idempotency_key, status="in_progress",
                       created_at=now(), mode=line["mode"], approval_id=approval_id)
    task.calls.append(call)
    task.next_action = "Call in progress"
    live = call.mode != "simulated"
    transition(db, task, "CALLING", "agent", f"Calling {task.contact_name or 'them'} on the phone." if live
               else "Rehearsal call: no real phone rings.")
    log(db, task, "agent", "call_started", call_id=call.id, mode=call.mode, approval_id=approval_id)
    task.checkpoint = {**task.checkpoint, "call_id": call.id, "last_asked": None, "verify_rounds": 0}
    if live:
        return _dial(db, task, user, call, resuming)
    track(db, user.id, "rehearsal_call", again=resuming, why=line["reason"])
    move = {"type": "resume" if resuming else "open"}
    _agent_says(db, task, user, call, move)
    return call


def _agent_says(db: DB, task: Task, user: User, call: CallAttempt, move: dict) -> Turn:
    text = compose(task, user, call, move)
    turn = Turn(task_id=task.id, call_id=call.id, seq=len(task.turns), speaker="agent", text=text,
                language=task.recipient_language, intent=move["type"])
    task.turns.append(turn)
    task.checkpoint = {k: v for k, v in task.checkpoint.items() if k != "language_switched"}
    return turn


COMPOSE_SYSTEM = """You are an AI phone assistant calling on behalf of a requester. Write ONLY what you
say next, in %s, as natural spoken language: 1-3 short sentences, polite, no lists or markdown.
Never pretend to be human. Never agree to payments, bookings, agreements or share personal data
unless listed in approved_commitments. Share only context needed for the goal.
Return ONLY JSON: {"text": "..."}"""

MOVES = {
    "open": "Greet. Say you are an AI assistant calling on behalf of {requester}. In one sentence give the "
            "reason for the call (the goal). Ask whether now is a convenient time to talk.",
    "resume": "Say you are the AI assistant calling back on behalf of {requester} (the earlier call ended). "
              "Ask whether now is a convenient time to continue. Do not repeat questions already answered.",
    "ask": "{answer_first}Ask for: {target}.",
    "clarify": "{answer_first}The answer about \"{target}\" was not sufficient ({why}). Ask one short, "
               "targeted follow-up question that would get a specific answer.",
    "verify": "Briefly read back these facts and ask them to confirm they are correct: {facts}",
    "verify_fix": "They said something in the read-back is wrong. Ask which detail is incorrect and what it should be.",
    "close": "End the call politely and thank them. Reason to convey (briefly): {reason}",
}


def compose(task: Task, user: User, call: CallAttempt, move: dict) -> str:
    instruction = MOVES[move["type"]].format(
        requester=user.display_name or "the requester",
        answer_first=f"First briefly answer their question \"{move['question']}\" using only the context "
                     "(if unknown, say you don't know). " if move.get("question") else "",
        target=move.get("target", ""), why=move.get("why", ""), facts=move.get("facts", ""),
        reason=move.get("reason", ""))
    if task.checkpoint.get("language_switched") and move["type"] in {"ask", "clarify"}:
        instruction = (f"They answered in {lang_name(task.recipient_language)}, so speak it from now on. Your "
                       "earlier words were in another language: first restate in one sentence who you are "
                       "and why you are calling. ") + instruction
    user_msg = json.dumps({
        "goal": task.goal, "context": task.checkpoint.get("context_for_call", ""),
        "requester_notes": task.context_notes, "approved_commitments": task.approved_commitments,
        "known_facts": [f for f in _facts(task) if f["status"] in RESOLVED],
        "conversation_so_far": _transcript(task, call.id), "instruction": instruction,
    }, ensure_ascii=False)
    return llm.ask_json(COMPOSE_SYSTEM % lang_name(task.recipient_language) + gender_rule(task.recipient_language),
                         user_msg, Utterance).text


ANALYZE_SYSTEM = """You judge the latest reply in a phone call made by an AI assistant. Return ONLY JSON:
{"updates": [{"key", "status", "value", "evidence", "contradicts_previous"}], "signals": {"stop_requested",
"do_not_call", "not_convenient", "callback_at", "wrong_person", "cannot_help", "unsupported_language",
"readback_confirmed", "commitment_requested"}, "recipient_language", "recipient_question", "promise",
"promised_at", "also"}.
updates: one per required item the latest reply addresses. status: "confirmed" = specific and definite and
satisfies the item's description; "estimate" = specific but approximate ("about 20 minutes");
"uncertain" = vague, evasive or insufficient for the description (e.g. "nearby" when a time is needed);
"refused" = they will not or cannot answer this item. value: the answer in English with units, keeping every
specific they gave for it (which time or slot, a token or reference number, a name, an amount).
evidence: their exact words (short). contradicts_previous: true if it conflicts with a known value.
Never invent answers; omit items not addressed. One exception: when the latest reply makes another item
impossible to ask (nothing is free, so there are no free times to name and nothing to book), also update that
item with status "skipped", value null and the same evidence. That is not "refused": refused is only for a
person who declines to answer. Never skip an item that could still be asked.
signals: readback_confirmed true/false only if they responded to a read-back, else null.
commitment_requested: text if they ask the assistant to agree to pay, book, sign, or share personal data.
callback_at / promised_at: absolute ISO-8601 with UTC offset (convert relative times using now).
recipient_language: a code from %s only if they ask to switch or clearly speak another one, else null.
recipient_question: a question they asked us, else null. promise: one short English sentence for something
they commit to do AFTER this call (come, deliver, call back, send), using the most specific time they have
given; state it again whenever they change that time; null when the latest reply commits to nothing.
also: short English phrases for anything else in the latest reply that the requester must know and that no
value above holds: something they did during the call ("booked the 6:30 PM slot"), a number or name to quote
("token number 12"), what to bring, when to come. Only what they said. [] if there is nothing."""


def detect_language(text: str) -> str | None:
    """The supported language a reply is in, or None when it is too short to tell or detection is unavailable."""
    own = sarvam.script_language(text)
    if own:
        return own
    if len(text.split()) < 3:
        return None  # "ok", "haan ji": not enough to judge, and not worth switching the call over
    try:
        return sarvam.identify_language(text)
    except ProviderError:
        return None  # detection is a nicety; the call carries on in the current language


def _switch_language(db: DB, task: Task, code: str, how: str, turn: str | None = None):
    """`turn`: the line where the call changed language, when that is only learned after the call (a real call)."""
    if code != task.recipient_language:
        log(db, task, "agent", "language_switched", frm=task.recipient_language, to=code, how=how,
            **({"turn": turn} if turn else {}))
        task.recipient_language = code
        task.checkpoint = {**task.checkpoint, "language_switched": True}
    task.recipient_language_confirmed = True


def recipient_says(db: DB, task: Task, user: User, call_id: str, text: str, idempotency_key: str):
    """Process one recipient utterance (typed or transcribed). Idempotent per key."""
    if db.scalar(select(Turn).where(Turn.idempotency_key == idempotency_key)) and \
            task.checkpoint.get("pending_turn") != idempotency_key:
        return  # already processed
    call = active_call(task)
    if not call or call.id != call_id or task.state not in ACTIVE_CALL:
        raise EngineError("No active call to respond to")
    if call.mode != "simulated":
        raise EngineError("This is a real phone call: the replies come from the phone, not from the app")
    if not text.strip():
        raise EngineError("Empty reply", 422)
    if task.checkpoint.get("pending_turn") != idempotency_key:
        detected = detect_language(text.strip())
        if detected:
            _switch_language(db, task, detected, "detected")
        task.turns.append(Turn(task_id=task.id, call_id=call.id, seq=len(task.turns), speaker="recipient",
                               text=text.strip()[:2000], language=task.recipient_language,
                               idempotency_key=idempotency_key))
    # Checkpoint the raw reply before calling the model so a model failure loses nothing.
    task.checkpoint = {**task.checkpoint, "pending_turn": idempotency_key}
    db.flush()
    db.commit()

    a = llm.ask_json(ANALYZE_SYSTEM % list(LANGUAGES), json.dumps({
        "now": _local_now(user), "goal": task.goal, "required_items": _facts(task),
        "verifying": task.state == "VERIFYING", "conversation": _transcript(task, call.id),
    }, ensure_ascii=False), Analysis)
    score_answers(db, task, call, a, text.strip())
    _apply(db, task, user, call, a)
    task.checkpoint = {k: v for k, v in task.checkpoint.items() if k != "pending_turn"}


ANSWER_GRADES = {
    "confirmed": "A specific, definite answer to the question",
    "estimate": "A specific but approximate answer, such as 'about 20 minutes'",
    "uncertain": "Vague, evasive or not enough to act on, such as 'soon' or 'nearby'",
    "refused": "They will not or cannot answer",
    "not_addressed": "The reply does not talk about this question at all",
}
SECOND_OPINION = 0.6  # how sure Prism must be before it overrules a more generous reading


def score_answers(db: DB, task: Task, call: CallAttempt, a: Analysis, reply: str):
    """A second opinion on each answer from Sarvam Prism, with a confidence the requester can see.

    Sarvam 105B reads the reply; Prism independently grades the person's exact words against the question.
    confidence = Prism's probability that this is a usable answer (definite or approximate). Prism can only
    make the reading stricter: a "confirmed" it sees as approximate becomes an estimate, and an answer it
    sees as vague goes back to "uncertain" so Kuroko asks again. It never upgrades an answer. An answer the
    analysis read into words that are about something else is dropped.

    Only what this reply newly says is graded. The analysis often restates answers from earlier replies;
    grading those against words that are about something else would throw good answers away.
    """
    for u in a.updates:
        u.confidence = None  # only Prism sets this; the analysis model sometimes invents a number of its own
    known = {i["key"]: i for i in task.required_info}
    descriptions = {k: i["description"] for k, i in known.items()}

    # The analysis may mark a question "skipped" when another answer ruled it out (nothing is free, so there
    # are no times to ask about). It also reaches for that, or for "refused", when the question is still worth
    # asking, so Prism must agree that their words ruled it out. If not, a skip is dropped and Kuroko asks.
    maybe = [u for u in a.updates if u.key in descriptions
             and (u.status in ("skipped", "refused") or not_applicable(u.value))]
    if maybe and config.LLM_MODE != "mock":
        said = [t.text for t in task.turns if t.call_id == call.id and t.speaker == "recipient"]
        if not said or said[-1] != reply:
            said.append(reply)
        try:  # everything they have said in this call: the skip is often reported a reply or two late
            ruled_out = sarvam.decide({"their_replies_in_order": said[-6:]}, {u.key: {"type": "noul", "instructions": (
                f"Has what they said ruled this question out, so that asking it would make no sense: "
                f"{descriptions[u.key]}? Yes only if what they said makes it impossible or meaningless (for example "
                "nothing is available, so there is nothing to choose or book). No if it could still be asked, or if "
                "they simply declined to answer.")} for u in maybe})
            agreed = {u.key for u in maybe if ruled_out[u.key]["noul"] >= 0.75}
        except (ProviderError, KeyError, TypeError):
            agreed = set()
        for u in maybe:
            if known[u.key]["status"] in ("confirmed", "estimate"):
                a.updates.remove(u)  # already answered: nothing to skip
            elif u.key in agreed:
                u.status, u.value = "skipped", None
            elif u.status == "refused":
                u.value = None if not_applicable(u.value) else u.value
            else:
                a.updates.remove(u)
                log(db, task, "agent", "skip_refused", key=u.key)

    def restated(u: Update) -> bool:
        have = known[u.key]
        return have["status"] in ("confirmed", "estimate") and u.value in (None, have.get("value")) \
            and not u.contradicts_previous

    graded = [u for u in a.updates if u.key in descriptions and u.status in ("confirmed", "estimate", "uncertain")
              and not restated(u)]
    if not graded or config.LLM_MODE == "mock":
        return
    asked = next((t.text for t in reversed(task.turns) if t.call_id == call.id and t.speaker == "agent"), "")
    try:
        answers = sarvam.decide(
            {"assistant_asked": asked, "their_reply": reply},
            {u.key: {"type": "choice", "criteria": ANSWER_GRADES,
                     "instructions": "Judge only their_reply, read as a response to assistant_asked (a plain yes or no "
                                     "to a yes/no question is a definite answer). How well does it settle this: "
                                     f"{descriptions[u.key]}?"} for u in graded})
    except ProviderError as e:
        log(db, task, "agent", "scoring_skipped", reason=e.message[:200])
        return  # the score is extra evidence; the call carries on without it
    for u in graded:
        p = (answers.get(u.key) or {}).get("probabilities") or {}
        aside = p.get("not_addressed", 0)
        if not p:
            continue
        if aside >= 0.5:
            # Their words are about something else ("yes, go ahead"). An answer read into them was never
            # given, and it is not a vague answer either: drop it, so Kuroko simply asks the question.
            a.updates.remove(u)
            if u.status != "uncertain":
                log(db, task, "agent", "answer_dropped", key=u.key, value=u.value, not_addressed=round(aside, 3))
            continue
        p = {k: v / (1 - aside) for k, v in p.items() if k != "not_addressed"}
        usable, was = p.get("confirmed", 0) + p.get("estimate", 0), u.status
        if u.status != "uncertain" and 1 - usable >= SECOND_OPINION:
            u.status = "uncertain"
        elif u.status == "confirmed" and p.get("estimate", 0) >= SECOND_OPINION:
            u.status = "estimate"
        u.confidence = round(usable, 3)
        if u.status != was:
            log(db, task, "agent", "answer_downgraded", key=u.key, frm=was, to=u.status, confidence=u.confidence)


def _apply(db: DB, task: Task, user: User, call: CallAttempt, a: Analysis):
    _remember_also(task, a.also)
    items = {i["key"]: dict(i) for i in task.required_info}
    changed = False
    fresh = set()  # keys this reply actually said something about, as opposed to answers restated from earlier
    for u in a.updates:
        item = items.get(u.key)
        if not item:
            continue  # ignore keys the plan doesn't have
        before = item["status"]
        if u.contradicts_previous and item.get("value"):
            item["conflict"] = item["value"]
            item["status"] = "uncertain"
        elif before == "estimate" and u.status == "confirmed" and u.value in (None, item.get("value")):
            pass  # agreeing to a read-back confirms we heard "about 15 minutes" right; it is still approximate
        else:
            item["status"] = u.status
        news = item.get("value") != u.value and u.value is not None
        changed |= news
        item["value"] = u.value if u.value is not None else item.get("value")
        item["evidence"] = u.evidence
        if news or u.confidence is not None:  # a restated answer keeps the score it earned when it was given
            item["confidence"] = u.confidence
        if news or u.confidence is not None or (item["status"] != before and item["status"] in ("confirmed", "estimate")
                                                   and before not in ("confirmed", "estimate")) \
                or (item["status"] in ("uncertain", "refused") and u.evidence):
            fresh.add(u.key)
    task.required_info = list(items.values())
    if a.recipient_language:
        _switch_language(db, task, a.recipient_language, "asked")  # they asked for another language
    c = db.get(Contact, task.contact_id) if task.contact_id else None
    if c and task.recipient_language_confirmed:
        c.language = task.recipient_language  # remember for next time
    t = _parse_time(a.promised_at)
    if a.promise and t and t > now():
        task.follow_up_at, task.follow_up_reason = t, a.promise
        task.checkpoint = {**task.checkpoint, "promise_call": call.id}
    elif changed and task.follow_up_at and task.checkpoint.get("promise_call") == call.id:
        # They have since changed an answer without repeating the promise: it described their earlier words.
        log(db, task, "agent", "promise_dropped", reason=task.follow_up_reason)
        task.follow_up_at = task.follow_up_reason = None
        task.checkpoint = {k: v for k, v in task.checkpoint.items() if k != "promise_call"}
    s = a.signals
    said = next((t for t in reversed(task.turns) if t.call_id == call.id and t.speaker == "recipient"), None)
    log(db, task, "recipient", "turn_analyzed", updates=[u.key for u in a.updates],
        signals=s.model_dump(exclude_defaults=True), turn=said.id if said else None,
        grades=[{"key": u.key, "status": items[u.key]["status"], "confidence": u.confidence,
                 "value": items[u.key].get("value")} for u in a.updates if u.key in fresh])

    # 1. The recipient's wishes come first.
    if s.do_not_call:
        if task.contact_id:
            db.get(Contact, task.contact_id).opted_out = True
        return _end(db, task, user, call, "They asked not to be called again; we will not call them.",
                    "NEEDS_HUMAN_HELP", "Recipient asked not to be called again.", "ended")
    if s.unsupported_language:
        return _end(db, task, user, call, "We can't continue in their language right now.",
                    "NEEDS_HUMAN_HELP", "Recipient's language isn't supported.", "ended")
    if s.stop_requested or s.wrong_person or s.cannot_help:
        why = "wrong person" if s.wrong_person else "they can't help" if s.cannot_help else "they asked to stop"
        return _end(db, task, user, call, "Respect their wish; apologize for the trouble.",
                    "NEEDS_HUMAN_HELP", f"Call ended: {why}.", "ended")
    if s.not_convenient:
        cb = _parse_time(s.callback_at)
        if cb and cb > now():
            task.follow_up_at, task.follow_up_reason = cb, "Recipient asked to be called back at this time."
        return _end(db, task, user, call, "Say we'll try another time.",
                    "WAITING_FOLLOW_UP" if task.follow_up_at else "NEEDS_HUMAN_HELP",
                    "Recipient was busy." + (" Callback time recorded." if task.follow_up_at else ""), "ended")
    if s.commitment_requested and s.commitment_requested not in task.approved_commitments:
        task.pending_commitment = s.commitment_requested[:500]
        _agent_says(db, task, user, call, {"type": "close", "reason":
                    "you must check with the requester before agreeing to that; someone will get back to them"})
        _finish_call(db, task, call, "ended")
        _summarize(db, task, user)
        request_call(db, task, user, kind="commitment")
        return

    # 2. Verification round.
    if task.state == "VERIFYING":
        rounds = task.checkpoint.get("verify_rounds", 0)
        if s.readback_confirmed and not changed:
            return _complete(db, task, user, call)
        if rounds >= 2:
            return _complete(db, task, user, call)  # unconfirmed items stay labelled as such
        if not changed:
            task.checkpoint = {**task.checkpoint, "verify_rounds": rounds + 1}
            _agent_says(db, task, user, call, {"type": "verify_fix"})
            return
        task.checkpoint = {**task.checkpoint, "verify_rounds": rounds + 1}

    # 3. Next information gap: conflicts first, then in plan order.
    last = task.checkpoint.get("last_asked")
    info = [dict(i) for i in task.required_info]  # fresh dicts so the JSON column sees changes
    move = None
    for item in sorted(info, key=lambda i: "conflict" not in i):
        if item["status"] in RESOLVED:
            continue
        if item["status"] == "unknown" and item["key"] != last and "conflict" not in item:
            move = {"type": "ask", "target": item["description"]}
        elif item["clarifications"] >= config.MAX_CLARIFICATIONS_PER_FACT:
            item["status"] = "unanswered"  # stop pressing; report it honestly
            item.pop("conflict", None)
            continue
        else:  # vague, contradictory, or our question went unanswered
            item["clarifications"] += 1
            why = f"conflicts with earlier answer '{item.pop('conflict')}'" if "conflict" in item else \
                f"they said: {item.get('evidence') or 'nothing that answers it'}"
            move = {"type": "clarify", "target": item["description"], "why": why}
        task.checkpoint = {**task.checkpoint, "last_asked": item["key"]}
        break
    task.required_info = info
    if move:
        transition(db, task, "CLARIFYING" if move["type"] == "clarify" else "CALLING", "agent")
        _agent_says(db, task, user, call, {**move, "question": a.recipient_question})
        return

    # 4. Everything resolved: verify what we learned, or give up honestly.
    learned = [i for i in task.required_info if i["status"] in {"confirmed", "estimate"}]
    if not learned:
        return _end(db, task, user, call, "Thank them for their time.", "NEEDS_HUMAN_HELP",
                    "The recipient couldn't provide the information.", "completed")
    transition(db, task, "VERIFYING", "agent")
    facts = "; ".join(f"{i['description']}: {i['value']}" for i in learned)
    _agent_says(db, task, user, call, {"type": "verify", "facts": facts})


def _finish_call(db: DB, task: Task, call: CallAttempt, status: str, reason: str | None = None):
    call.status, call.ended_at, call.failure_reason = status, now(), reason
    if call.mode == "simulated":
        seconds = (call.ended_at - call.created_at).total_seconds()
    else:  # a real call: the time they were on the line, which is what Sarvam charges for
        hung_up = _parse_time((task.checkpoint.get("live") or {}).get("ended_at"))
        seconds = (hung_up - call.created_at).total_seconds() if hung_up else 0
    track(db, task.user_id, "call_finished", mode=call.mode, status=status, seconds=round(max(seconds, 0)))
    log(db, task, "agent", "call_ended", call_id=call.id, status=status, reason=reason)


def _end(db, task, user, call, say_reason, state, detail, call_status):
    _agent_says(db, task, user, call, {"type": "close", "reason": say_reason})
    _finish_call(db, task, call, call_status)
    _summarize(db, task, user)
    task.next_action = "Review the result" if state != "WAITING_FOLLOW_UP" else "Wait for the follow-up time"
    transition(db, task, state, "agent", detail)
    if state == "WAITING_FOLLOW_UP":
        _schedule_follow_up(db, task)
    notify(db, task, "call_ended", "Call ended — " + detail, task.result_summary or detail)


def _complete(db, task, user, call):
    _agent_says(db, task, user, call, {"type": "close", "reason": "we have what we needed"})
    _finish_call(db, task, call, "completed")
    _summarize(db, task, user)
    if task.follow_up_at and task.follow_up_at > now():
        task.next_action = "Wait for the follow-up time"
        transition(db, task, "WAITING_FOLLOW_UP", "agent", f"Follow-up recorded: {task.follow_up_reason}")
        _schedule_follow_up(db, task)
    else:
        task.next_action = None
        transition(db, task, "COMPLETED", "agent")
    notify(db, task, "answer_received", "Result ready", task.result_summary)


def _schedule_follow_up(db, task):
    if task.follow_up_at:
        _schedule(db, task, "follow_up_due", task.follow_up_at,
                  f"{task.id}:follow_up:{task.follow_up_at.isoformat()}")


SUMMARY_SYSTEM = """Summarize a phone task's outcome for the requester in %s. 2-5 short sentences.
You are the assistant that made the call and you write to the requester. "I" is you, the assistant: you asked and
you found out. The person you called did everything else: THEY booked, THEY noted it down, THEY gave the token
number; never write that you did those. What they arranged belongs to the requester: "your appointment", "your
token number is 12", "come 10 minutes early". A time is booked only if they said they booked it; times that are
merely free are free, not booked.
The facts come in three lists. "confirmed": state each one plainly, with every detail in its value, and never
call it approximate. "approximate": say it is approximate. "not_answered": say it was not answered.
Say nothing about a list that is empty (never "there were no estimates").
"also_said" holds other things the person told the assistant (that they booked it, a token number, when to come).
Put every one of them in the summary: the requester acts on them. If they did something during the call, such as
booking a slot, say so clearly and say which one. Say each thing once.
Never claim more than the facts show. When follow_up is null, say nothing at all about a follow-up.
Lead with what was learned.%s Write dates and times the way people say them, never as ISO strings. Return ONLY JSON: {"summary": "..."}"""
REHEARSAL_NOTE = (" This was a rehearsal call (no real phone line is connected yet): say so in one short clause\n"
                  "at the very end, not at the start.")


def _rehearsed(task: Task) -> bool:
    """True when the latest call was a rehearsal in the app rather than a real phone call."""
    return not task.calls or task.calls[-1].mode == "simulated"


def _summarize(db: DB, task: Task, user: User):
    try:
        system = SUMMARY_SYSTEM % (lang_name(task.requester_language), REHEARSAL_NOTE if _rehearsed(task) else "")
        facts = [f for f in _facts(task) if f["status"] != "skipped"]

        def of(*statuses, others=False):
            return [{"description": f["description"], "value": f["value"]} for f in facts
                    if (f["status"] in statuses) != others]
        task.result_summary = llm.ask_json(system + gender_rule(task.requester_language), json.dumps({
            "goal": task.goal, "requester": user.display_name, "person_called": task.contact_name,
            "confirmed": of("confirmed"), "approximate": of("estimate"),
            "not_answered": of("confirmed", "estimate", others=True),
            "also_said": task.checkpoint.get("also") or [],
            "follow_up": task.follow_up_reason,
            "follow_up_at_local": task.follow_up_at.astimezone(ZoneInfo(user.timezone)).isoformat(timespec="minutes")
            if task.follow_up_at else None,
        }, ensure_ascii=False), Summary).summary
    except ProviderError:
        task.result_summary = fallback_summary(task)


NOT_CONNECTED = {"no_answer", "busy", "rejected", "failed"}


def _average(values: list) -> float | None:
    scored = [v for v in values if v is not None]
    return round(sum(scored) / len(scored), 3) if scored else None


def call_report(task: Task) -> dict | None:
    """The numbers behind a finished call, counted from what was recorded. None until a call has ended."""
    ended = [c for c in task.calls if c.ended_at]
    if not ended:
        return None
    connected = [c for c in ended if c.status not in NOT_CONNECTED]
    agent = [t for t in task.turns if t.speaker == "agent"]
    statuses = [i["status"] for i in task.required_info if i["status"] != "skipped"]  # skipped: not needed after all
    confirmed, estimate = statuses.count("confirmed"), statuses.count("estimate")
    read_back = None  # None: never got as far as reading the answers back
    if any(t.intent == "verify" for t in agent):
        read_back = any(e.kind == "turn_analyzed" and (e.detail.get("signals") or {}).get("readback_confirmed")
                        for e in task.events)
    # A real call's transcript can reach Kuroko in English, so its lines do not say which language was spoken.
    # A change of language during a call is recorded as an event, on rehearsals and on real calls alike.
    rehearsed = {c.id for c in task.calls if c.mode == "simulated"}
    spoken = [t.language for t in task.turns if t.language and t.call_id in rehearsed]
    switched = [e.detail.get("frm") for e in task.events if e.kind == "language_switched" and e.detail.get("frm")]
    return {
        "mode": ended[-1].mode,
        "calls": len(task.calls), "connected": len(connected), "last_status": ended[-1].status,
        "started_at": task.calls[0].created_at, "ended_at": ended[-1].ended_at,
        "seconds": int(sum((c.ended_at - c.created_at).total_seconds() for c in connected)),
        "answers": {"total": len(statuses), "confirmed": confirmed, "estimate": estimate,
                    "open": len(statuses) - confirmed - estimate,
                    "skipped": len(task.required_info) - len(statuses)},
        "asked_again": sum(t.intent == "clarify" for t in agent),
        "read_back": read_back,
        "confidence": _average([i.get("confidence") for i in task.required_info
                                if i["status"] in ("confirmed", "estimate")]),
        "lines": {"kuroko": len(agent), "them": len(task.turns) - len(agent)},
        "language": {"start": switched[0] if switched else spoken[0] if spoken else task.recipient_language,
                     "end": task.recipient_language},
        "timeline": call_timeline(task),
    }


def call_timeline(task: Task) -> dict | None:
    """How the last conversation unfolded, for the bar in the call report.

    parts: one per exchange (what Kuroko said, then the reply), graded by how clear the reply was:
    clear | approximate | unclear | talk (nothing to grade: greeting, goodbye).
    marks: the moments worth jumping to: answer | asked_again | read_back | language.
    Times are seconds from the start of that call; every entry names the turn it belongs to.
    """
    call = next((c for c in reversed(task.calls) if c.ended_at and any(t.call_id == c.id for t in task.turns)), None)
    if not call:
        return None
    turns = [t for t in task.turns if t.call_id == call.id]
    total = max((call.ended_at - call.created_at).total_seconds(), 1.0)

    def at(when) -> float:
        return round(min(max((when - call.created_at).total_seconds(), 0.0), total), 1)

    analysed = {e.detail.get("turn"): e.detail for e in task.events if e.kind == "turn_analyzed"}
    asked = {i["key"]: i["description"] for i in task.required_info}
    parts, marks = [], []
    for t in turns:
        if t.speaker == "agent" or not parts:
            if parts:
                parts[-1]["to"] = at(t.created_at)
            parts.append({"turn": t.id, "at": at(t.created_at), "to": total, "grade": "talk", "confidence": None})
        if t.speaker == "agent":
            if t.intent in ("clarify", "verify"):
                marks.append({"kind": "asked_again" if t.intent == "clarify" else "read_back",
                              "at": at(t.created_at), "turn": t.id, "note": None})
            continue
        grades = (analysed.get(t.id) or {}).get("grades") or []
        statuses = {g["status"] for g in grades}
        part = parts[-1]
        if statuses & {"uncertain", "refused"}:
            part["grade"] = "unclear"
        elif "estimate" in statuses:
            part["grade"] = "approximate"
        elif "confirmed" in statuses:
            part["grade"] = "clear"
        scored = [g["confidence"] for g in grades if g.get("confidence") is not None]
        part["confidence"] = min(scored) if scored else part["confidence"]
        got = [f"{asked.get(g['key'], g['key'])}: {g['value']}" for g in grades
               if g["status"] in ("confirmed", "estimate") and g.get("value")]
        if got:
            marks.append({"kind": "answer", "at": at(t.created_at), "turn": t.id, "note": "; ".join(got)})
    by_id = {t.id: t for t in turns}
    for e in task.events:
        if e.kind != "language_switched":
            continue
        heard, when = by_id.get(e.detail.get("turn")), e.created_at
        if heard:  # a real call: the change is only read from the transcript afterwards, so the event names its line
            when = heard.created_at
        elif call.created_at <= e.created_at <= call.ended_at:
            heard = next((t for t in turns if t.created_at >= e.created_at), turns[-1])
        if heard:
            marks.append({"kind": "language", "at": at(when), "turn": heard.id,
                          "note": LANGUAGES.get(e.detail.get("to"), e.detail.get("to"))})
    # estimated: a real call comes back without a time for each line, so they are spread by how much was said
    return {"call_id": call.id, "seconds": round(total, 1), "parts": parts,
            "marks": sorted(marks, key=lambda m: m["at"]), "estimated": call.mode != "simulated"}


def fallback_summary(task: Task) -> str:
    """Deterministic English summary used when the model is unavailable."""
    parts = ["[Rehearsal call] " if _rehearsed(task) else "[Phone call] "]
    for i in task.required_info:
        label = {"confirmed": "Confirmed", "estimate": "Estimate", "refused": "Refused",
                 "unanswered": "Not answered", "uncertain": "Unclear", "skipped": "Not needed"}.get(i["status"], "Not asked yet")
        parts.append(f"{i['description']}: {label}" + (f" — {i['value']}" if i.get("value") else "") + ". ")
    if task.checkpoint.get("also"):
        parts.append("They also said: " + "; ".join(task.checkpoint["also"]) + ".")
    return "".join(parts).strip()


SUBTITLE_SYSTEM = """You write subtitles for a phone call. Translate every line into natural, everyday %s, the way
a person would say it. The lines are in the order they were spoken, so use the others to understand each one.
Keep names, times and numbers exactly as they are. Never add or drop meaning, and never answer a line.
Return ONLY JSON: {"lines": ["..."]} with exactly one translation for each line, in the same order."""


class Subtitles(BaseModel):
    lines: list[str]


def subtitles(texts: list[str], target: str) -> list[str]:
    """Lines of a call in the requester's language, for reading only.

    Sarvam 105B translates them together, so each line is read in the light of the others: on its own, "Right
    now I have 6:30 and 7:15" was turned into "I am at 6:30 and 7:15". If it cannot, or returns the wrong number
    of lines, Mayura translates them one by one."""
    if config.LLM_MODE != "mock":
        try:
            lines = llm.ask_json(SUBTITLE_SYSTEM % lang_name(target), json.dumps({"lines": texts}, ensure_ascii=False),
                                 Subtitles).lines
            if len(lines) == len(texts) and all(s.strip() for s in lines):
                return lines
        except ProviderError:
            pass
    with ThreadPoolExecutor(max_workers=4) as pool:
        return list(pool.map(lambda t: sarvam.translate(t, target), texts))


# ---------------------------------------------------------------- call outcomes & recovery

def call_outcome(db: DB, task: Task, user: User, call_id: str, outcome: str, reason: str | None = None):
    """Telephony status event: no_answer | busy | rejected | disconnected | failed."""
    call = active_call(task)
    if not call or call.id != call_id:
        raise EngineError("No active call with that id")
    if outcome not in {"no_answer", "busy", "rejected", "disconnected", "failed"}:
        raise EngineError("Unknown outcome", 422)
    _finish_call(db, task, call, outcome, reason)
    _forget_live(db, task)
    failures = _consecutive_failures(task)
    label = outcome.replace("_", " ") + (f" ({reason})" if reason else "")
    if failures >= config.MAX_CALL_ATTEMPTS:
        task.next_action = "Take over or cancel"
        transition(db, task, "NEEDS_HUMAN_HELP", "agent", f"Call {label}. Gave up after {failures} attempts.")
        notify(db, task, "call_failed", f"Couldn't reach {task.contact_name or 'the contact'}", task.status_detail)
        return
    # Progress is kept: answered items stay resolved; the next call resumes from the checkpoint.
    transition(db, task, "WAITING_RETRY", "agent", f"Call {label} (attempt {failures} of {config.MAX_CALL_ATTEMPTS}).")
    if user.allow_auto_redial and not user.approve_every_call:
        delay = config.REDIAL_BACKOFF_SECONDS[min(failures - 1, len(config.REDIAL_BACKOFF_SECONDS) - 1)]
        _schedule(db, task, "redial", now() + timedelta(seconds=delay), f"{task.id}:redial:{len(task.calls)}")
        task.next_action = f"Automatic retry in {delay // 60 or 1} min"
    else:
        task.next_action = "Retry the call when you're ready"
    notify(db, task, "call_failed", f"Call {label}", f"{task.status_detail} {task.next_action}.")


def retry(db: DB, task: Task, user: User, kind: str = "retry"):
    if task.state not in {"WAITING_RETRY"}:
        raise EngineError(f"Task is {task.state}; nothing to retry")
    cancel_jobs(db, task)
    request_call(db, task, user, kind=kind)


def follow_up_decision(db: DB, task: Task, user: User, decision: str):
    if task.state != "WAITING_FOLLOW_UP":
        raise EngineError("No follow-up is pending")
    cancel_jobs(db, task)
    log(db, task, user.id, "follow_up_decision", decision=decision)
    if decision == "dismiss":
        task.next_action = None
        transition(db, task, "COMPLETED", user.id, "Follow-up dismissed.")
        return
    if decision != "call":
        raise EngineError("decision must be call or dismiss", 422)
    _add_follow_up_item(task)
    task.follow_up_authorized = True  # this explicit choice is the authorization
    request_call(db, task, user, kind="follow_up")


def _add_follow_up_item(task: Task):
    key = f"follow_up_{sum(i['key'].startswith('follow_up') for i in task.required_info) + 1}"
    task.required_info = [*task.required_info, {
        "key": key, "description": f"Current status of: {task.follow_up_reason or 'the earlier request'}",
        "status": "unknown", "value": None, "evidence": None, "clarifications": 0}]
    task.follow_up_at = None


def run_due_follow_up(db: DB, task: Task, user: User):
    """Worker: follow-up time arrived. Call only if pre-authorized and policy allows; else ask."""
    if task.state != "WAITING_FOLLOW_UP":
        return
    if task.follow_up_authorized and not approval_reasons(task, user, "follow_up") \
            and not in_quiet_hours(user):
        _add_follow_up_item(task)
        return request_call(db, task, user, kind="follow_up")
    task.next_action = "Decide whether to follow up"
    task.checkpoint = {**task.checkpoint, "follow_up_due": True}
    notify(db, task, "follow_up_due", "Follow-up time",
           f"{task.follow_up_reason or 'A follow-up is due'}. Should the agent call again?")


def cancel(db: DB, task: Task, user: User):
    if task.state in TERMINAL:
        raise EngineError(f"Task is already {task.state}")
    _stop_activity(db, task, user, "Requester cancelled the task")
    task.next_action = None
    transition(db, task, "CANCELLED", user.id)


def take_over(db: DB, task: Task, user: User):
    if task.state in TERMINAL:
        raise EngineError(f"Task is already {task.state}")
    _stop_activity(db, task, user, "The requester will handle this personally")
    task.manual_takeover = True
    _summarize(db, task, user)
    task.next_action = "You're handling this yourself"
    transition(db, task, "NEEDS_HUMAN_HELP", user.id, "You took over this task. The agent won't act until you resume it.")


def _stop_activity(db, task, user, reason):
    call = active_call(task)
    if call and call.mode != "simulated":
        # A real call can't be hung up from here. Kuroko stops waiting for it and ignores its result.
        _finish_call(db, task, call, "ended", reason)
        _forget_live(db, task)
    elif call:
        try:
            _agent_says(db, task, user, call, {"type": "close", "reason": reason})
        except ProviderError:
            pass  # hanging up matters more than a polite goodbye
        _finish_call(db, task, call, "ended", reason)
    cancel_jobs(db, task)
    _supersede_pending(task)
    task.pending_commitment = None


def mark_resolved(db: DB, task: Task, user: User):
    if task.state != "NEEDS_HUMAN_HELP":
        raise EngineError("Only tasks needing help can be marked resolved")
    transition(db, task, "COMPLETED", user.id, "Marked resolved by you.")


# ---------------------------------------------------------------- real calls (Sarvam Voice Agents)
# On a real call Sarvam's voice agent holds the conversation. Kuroko does what comes before it (the plan, the
# approval, the opening line, the questions to ask) and what comes after it (reading the transcript, scoring the
# answers with Prism, the report). The call stays "in_progress" from the moment it is placed until its
# transcript has been read.

REVIEW_TRIES = 4           # attempts at reading a transcript before the requester is asked to step in
REVIEW_RETRY_SECONDS = 90  # how long one attempt is given before the next may start
POLL_SECONDS = 5           # how often Sarvam is asked whether a call that is still out has ended
WAITING_JOBS = ("call_timeout", "call_check")


def _live(task: Task) -> dict:
    return task.checkpoint.get("live") or {}


def _set_live(task: Task, **changes):
    task.checkpoint = {**task.checkpoint, "live": {**_live(task), **changes}}


def _forget_live(db: DB, task: Task):
    task.checkpoint = {k: v for k, v in task.checkpoint.items() if k != "live"}
    for j in db.scalars(select(Job).where(Job.task_id == task.id, Job.kind.in_(WAITING_JOBS),
                                          Job.status == "pending")):
        j.status = "cancelled"


def live_phase(task: Task) -> str | None:
    """Where a real call stands: "calling" (ringing or talking) or "reading" (they hung up: Kuroko is waiting
    for the transcript or reading it)."""
    call = active_call(task)
    if not call or call.mode == "simulated":
        return None
    live = _live(task)
    return "reading" if live.get("review") or live.get("hung_up_at") else "calling"


def call_variables(task: Task, user: User, resuming: bool) -> dict:
    """What Sarvam's agent is told about this call. The names are the agent's input variables (docs/real-calls.md)."""
    todo = [i for i in task.required_info if i["status"] not in RESOLVED]
    known = [i for i in task.required_info if i["status"] in ("confirmed", "estimate") and i.get("value")]
    return {
        "requester_name": user.display_name or "the requester",
        "contact_name": task.contact_name or "",
        "call_language": voice.LANGUAGE_NAMES.get(task.recipient_language or "", "English"),
        "goal": task.goal or "",
        "context": " ".join([task.checkpoint.get("context_for_call", ""), *task.context_notes]).strip(),
        "questions": "\n".join(f"{n}. {i['description']}" for n, i in enumerate(todo, 1)),
        "already_known": "; ".join(f"{i['description']}: {i['value']}" for i in known) or "nothing yet",
        "allowed_commitments": "; ".join(task.approved_commitments) or "none",
        "call_kind": "callback" if resuming else "first call",
    }


def _dial(db: DB, task: Task, user: User, call: CallAttempt, resuming: bool) -> CallAttempt:
    """Hand an approved call to Sarvam Voice Agents. The result comes back later through live_result: Kuroko
    fetches it (settle_live_call), and Sarvam pushes it too when this backend has a public address."""
    try:  # Kuroko's own first line, in their language: who is calling, for whom, and why
        opening = compose(task, user, call, {"type": "resume" if resuming else "open"})
    except ProviderError:
        opening = None  # the agent's own greeting is used instead
    _set_live(task, call_id=call.id)
    _schedule(db, task, "call_timeout", now() + timedelta(minutes=config.VOICE_RESULT_TIMEOUT_MINUTES),
              f"{call.id}:timeout")
    _schedule(db, task, "call_check", now() + timedelta(seconds=2 * POLL_SECONDS), f"{call.id}:check:1")
    # Counted against the account and the day before the phone rings, so two calls started together cannot
    # both slip under a limit. A task counts once, however many times it has to call back.
    counted = None
    if task.checkpoint.get("real_call_counted"):
        track(db, user.id, "real_call_again")
    else:
        counted = track(db, user.id, "real_call_started")
        task.checkpoint = {**task.checkpoint, "real_call_counted": True}
    db.commit()  # on record before a phone rings, so a crash after this can never ring it a second time
    try:
        attempt = voice.place(call.id, task.contact_phone, task.recipient_language,
                              call_variables(task, user, resuming), opening)
    except voice.Unconfirmed as e:
        log(db, task, "agent", "call_unconfirmed", call_id=call.id, reason=e.message)
        return call  # it may be ringing: wait for the result, or for the timeout
    except ProviderError as e:
        if counted:  # Sarvam turned the request down, so no phone rang: it does not use up a real call
            db.delete(counted)
            task.checkpoint = {k: v for k, v in task.checkpoint.items() if k != "real_call_counted"}
        call_outcome(db, task, user, call.id, "failed", e.message[:300])
        return call
    _set_live(task, attempt_id=attempt)
    log(db, task, "agent", "call_placed", call_id=call.id, attempt_id=attempt)
    return call


FILLER = re.compile(r"<[a-z]{1,12}>[,.]?\s*", re.I)  # "<uh>, " and the like, as Sarvam's transcript writes a pause


def live_result(db: DB, task: Task, user: User, call: CallAttempt, payload: dict) -> bool:
    """Sarvam's report of how a real call went. Returns True when it left a conversation for Kuroko to read."""
    status = payload.get("status")
    log(db, task, "agent", "call_result", call_id=call.id, status=status, seconds=payload.get("duration"))
    if status != "connected":
        reason = str(payload.get("failure_reason") or "").strip()[:300] or None
        call_outcome(db, task, user, call.id, status if status in ("no_answer", "busy") else "failed", reason)
        return False
    # A pushed result carries each line in English (en_text). A fetched one carries the words as they were
    # spoken (text) with the name of the language; Sarvam often leaves that name out for the person called,
    # and then the line is taken to be in the language of the call.
    call_language = (voice.LANGUAGE_CODES.get(str(payload.get("language_name") or "").strip().lower())
                     or task.recipient_language or "en-IN")
    lines = []
    for said in payload.get("interaction_transcript") or []:
        text = str(said.get("text") or said.get("en_text") or "") if isinstance(said, dict) else ""
        text = FILLER.sub("", text).strip()
        if text and said.get("role") in ("agent", "user"):
            spoken = voice.LANGUAGE_CODES.get(str(said.get("language") or "").strip().lower())
            lines.append(("agent" if said["role"] == "agent" else "recipient", text[:2000],
                          "en-IN" if text.isascii() else spoken or call_language))
    lines = lines[:200]
    try:
        seconds = max(float(payload.get("duration") or 0), 1.0)
    except (TypeError, ValueError):
        seconds = 1.0
    ended = _parse_time(payload.get("ended_at")) or now()
    call.created_at = ended - timedelta(seconds=seconds)  # from here on: when they picked up, not when it rang
    # Sarvam sends no time for each line, so the lines are spread over the call by how much was said.
    words = [max(len(text.split()), 1) for _, text, _ in lines]
    total, before, seq = sum(words) or 1, 0, len(task.turns)
    for n, (speaker, text, language) in enumerate(lines):
        task.turns.append(Turn(task_id=task.id, call_id=call.id, seq=seq + n, speaker=speaker, text=text,
                               language=language,
                               created_at=call.created_at + timedelta(seconds=seconds * before / total)))
        before += words[n]
    final = payload.get("final_agent_variables")
    spoken = str(final.get("spoken_language") or "") if isinstance(final, dict) else ""
    _set_live(task, review="pending", tries=0, review_at=None, ended_at=ended.isoformat(),
              spoken=spoken or str(payload.get("language_name") or ""),
              interaction_id=payload.get("interaction_id"))
    return True


REVIEW_SYSTEM = """You review a finished phone call that an AI assistant made for a requester. The transcript is in
English or in the Indian language that was spoken, and its lines are numbered: ASSISTANT is the AI, THEM
is the person who was called. Return ONLY JSON: {"updates": [{"key", "status", "value", "evidence", "line",
"contradicts_previous"}], "signals": {"stop_requested", "do_not_call", "not_convenient", "callback_at",
"wrong_person", "cannot_help", "unsupported_language", "readback_confirmed", "commitment_requested"},
"recipient_language", "recipient_question", "promise", "promised_at", "asks": [{"line", "key"}], "asked_again",
"read_back"}.
updates: one per required item the call dealt with, judged by where things stood at the END of the call (a
later answer replaces an earlier one). status: "confirmed" = specific and definite and satisfies the item's
description; "estimate" = specific but approximate ("about 20 minutes"); "uncertain" = vague, evasive or not
enough for the description; "refused" = they declined to answer it or said they do not know; "skipped" = their
answer to ANOTHER item made this one impossible to ask (nothing is free, so there is nothing to book), value null.
A clear "no" is a confirmed answer, never refused or skipped: "No, he is fully booked tomorrow" settles whether
there is a free slot, with value "No: fully booked tomorrow". value: the
answer in English with units, keeping every specific they gave for it: which time or slot, a token or reference
number, a name, an amount, what to bring, when to come. If they did the thing during the call (booked it, noted
it down, reserved it), say so and for what, like "Booked on this call: 6:30 PM tomorrow, token 12; come 10
minutes early". evidence: THEIR words that gave it, copied from the transcript (short).
line: the number of that line of theirs. contradicts_previous: false. Never invent answers. Only THEM can answer
an item: something only the ASSISTANT said is not an answer. Omit items the call never reached.
signals: judged over the whole call. readback_confirmed: true or false only if the assistant read the answers
back and they responded, else null. commitment_requested: text if they asked the assistant to agree to pay,
book, sign or share personal data, else null. not_convenient: they said it was a bad time to talk.
callback_at / promised_at: absolute ISO-8601 with UTC offset (convert relative times using now).
recipient_language: null. recipient_question: null. promise: one short English sentence for something they
commit to do AFTER this call (come, deliver, call back, send), with the most specific time they gave, else null.
Something the REQUESTER has to do (come at 6:30, arrive early, bring a paper) is not a promise: null for both.
asked_again: go through the ASSISTANT lines one by one and list the number of every line that presses for a
clearer or more specific answer to something it had already asked, because THEIR reply just before it was vague,
partial or beside the point (they say "he should be around in the morning", the assistant then asks "which time
exactly?": that second question counts). A first question on a new item does not count. [] if none.
asks: go through the ASSISTANT lines after its opening line and give one entry for every line that asks THEM a
question about a required item: "line" is its number, "key" the key of the item it is trying to get. Go by what
the line is trying to find out, not by its wording: "is any slot free tomorrow evening?" and then "could you
check if there is a slot?" are both about the same item, so both entries carry the same key. A line that asks
about two items gets two entries. "key" is null when the line asks about something that is no required item.
The read-back line and thanks are not entries.
read_back: the number of the ASSISTANT line that repeats the answers back to check them, else null."""


OUTCOME_SYSTEM = """You read a finished phone call that an AI assistant made for a requester. ASSISTANT is the AI,
THEM is the person who was called. Return ONLY JSON: {"done": "...", "to_know": ["..."]}.
done: if THEM did something for the requester during the call itself (booked a slot, reserved a table, put a name
on a list, noted an order), one short English sentence saying exactly what, with the time, the date and any number
they gave, like "They booked 6:30 PM tomorrow for Zeel, token number 12". null if they only gave information, or
only offered to do it.
to_know: up to 3 other things THEM said that the requester has to act on: a number or name to quote, what to bring,
when to come, a deadline, a price. Short English phrases. Leave out anything "done" already says, the plain answers
to the questions in "asked", and everything only the ASSISTANT said. [] if there is nothing.
Never invent: every detail must be in THEIR lines."""
OUTCOME_KEEP = 0.5  # how sure Prism must be that they said it; true notes score about 0.97 and made-up ones 0.02


def _outcome(db: DB, task: Task, user: User, turns: list[Turn]) -> list[str]:
    """What the person did or said beyond the planned questions: "They booked 6:30 PM tomorrow, token number 12".

    A report that holds only the answers to the questions loses exactly this, and it is what the requester acts
    on. It is a reading of its own, because asked for inside the long review it came back on some calls and not
    on others. Sarvam Prism then checks every note against their own lines, and a note it does not find there
    is dropped: nothing is guessed."""
    numbered = "\n".join(f"{n}. {'ASSISTANT' if t.speaker == 'agent' else 'THEM'}: {t.text}"
                         for n, t in enumerate(turns, 1))
    try:
        o = llm.ask_json(OUTCOME_SYSTEM, json.dumps({
            "requester": user.display_name, "asked": [i["description"] for i in task.required_info],
            "transcript": numbered}, ensure_ascii=False), Outcome)
    except ProviderError as e:
        log(db, task, "agent", "outcome_skipped", reason=e.message[:200])
        return []
    done = " ".join(o.done.split()) if o.done and o.done.strip() else None
    notes = ([done] if done else []) + [n for n in o.to_know[:3] if not (done and _covered(n, done))]
    if not notes or config.LLM_MODE == "mock":
        return notes
    talk = "\n".join(f"{'ASSISTANT' if t.speaker == 'agent' else 'THEM'}: {t.text}" for t in turns[-60:])
    try:
        said = sarvam.decide({"phone_call": talk}, {f"n{i}": {"type": "noul", "instructions": (
            f"Did THEM (the person who was called, not the ASSISTANT) say or do this during the call: \"{note}\"? "
            "Yes only if their own lines say it, with the same time, number or thing.")}
            for i, note in enumerate(notes)})
        sure = [(said.get(f"n{i}") or {}).get("noul") for i in range(len(notes))]
    except (ProviderError, AttributeError, TypeError) as e:
        log(db, task, "agent", "outcome_unchecked", reason=str(getattr(e, "message", e))[:200])
        return notes  # like an answer Prism could not score: kept as the model read it
    kept = [n for n, p in zip(notes, sure) if p is None or p >= OUTCOME_KEEP]
    if len(kept) < len(notes):
        log(db, task, "agent", "outcome_dropped", notes=[n for n in notes if n not in kept])
    return kept


def review_live_call(db: DB, task: Task, user: User):
    """Read a finished real call: what was answered, how clearly, and what happens next."""
    call, live = active_call(task), _live(task)
    if not call or live.get("call_id") != call.id or live.get("review") != "pending":
        return
    db.flush()
    turns = [t for t in task.turns if t.call_id == call.id]
    a = CallReview()
    if any(t.speaker == "recipient" for t in turns):
        numbered = "\n".join(f"{n}. {'ASSISTANT' if t.speaker == 'agent' else 'THEM'}: {t.text}"
                             for n, t in enumerate(turns, 1))
        asked = json.dumps({"now": _local_now(user), "goal": task.goal, "required_items": _facts(task),
                            "transcript": numbered}, ensure_ascii=False)
        schema = review_schema([i["key"] for i in task.required_info])
        for last in (False, False, True):
            try:  # now and then the model cuts its reply short; that would lose the call, so ask again at once
                a = llm.ask_json(REVIEW_SYSTEM, asked, schema)
                break
            except ProviderError as e:
                if last or not e.retryable:
                    raise
        _score_review(db, task, a, turns)
        _remember_also(task, _outcome(db, task, user, turns))
    _apply_review(db, task, user, call, a, turns)


def _loose(text: str) -> str:
    return " ".join(re.sub(r"[^\w\s:]", " ", text.lower()).split())


SMALL_WORDS = {"a", "an", "the", "is", "are", "of", "to", "for", "at", "and", "with"}


def _covered(note: str, by: str) -> bool:
    """True when `by` already says everything in `note` ("Token number is 12" after "...token number 12")."""
    return set(_loose(note).split()) - SMALL_WORDS <= set(_loose(by).split())


def _asked_again(a: CallReview, turns: list[Turn], keys: set[str]) -> set[int]:
    """The assistant lines that asked for something a second time.

    Worked out from which item each question was about: a line counts when everything it asks for had already
    been asked on an earlier line. The model names the item of a question far more reliably than it lists the
    "asked again" lines outright (on the same call it gave none, or the wrong one); that list is used only when
    it named no items at all."""
    agent = [n for n, t in enumerate(turns, 1) if t.speaker == "agent"]
    about: dict[int, set[str]] = {}
    for x in a.asks:
        if x.line in agent[1:] and x.key in keys and x.line != a.read_back:
            about.setdefault(x.line, set()).add(x.key)
    if not about:
        return {n for n in a.asked_again if n in agent}
    # A question that comes after the item's answer is not pressing for a clearer one: it is something new that
    # the model filed under the nearest item ("how do I book one of these?" under "which times are free").
    answered = {u.key: u.line for u in a.updates if u.status in ("confirmed", "estimate") and u.line}
    seen, again = set(), set()
    for line in sorted(about):
        if about[line] <= seen and any(answered.get(k, line + 1) > line for k in about[line]):
            again.add(line)
        seen |= about[line]
    return again


def _score_review(db: DB, task: Task, a: CallReview, turns: list[Turn]):
    """Sarvam Prism's second opinion on the answers of a whole call. Same rules as score_answers: it can make
    a reading stricter, never more generous, and its probability becomes the confidence the requester sees."""
    known = {i["key"]: i for i in task.required_info}
    a.updates = [u for u in a.updates if u.key in known]
    for u in a.updates:
        u.confidence = None
    if config.LLM_MODE == "mock" or not a.updates:
        return
    talk = "\n".join(f"{'ASSISTANT' if t.speaker == 'agent' else 'THEM'}: {t.text}" for t in turns[-60:])

    maybe = [u for u in a.updates if u.status in ("skipped", "refused") or not_applicable(u.value)]
    if maybe:
        try:
            ruled_out = sarvam.decide({"phone_call": talk}, {u.key: {"type": "noul", "instructions": (
                f"Did what THEM said rule this question out, so that asking it would make no sense: "
                f"{known[u.key]['description']}? Yes only if what they said makes it impossible or meaningless (for "
                "example nothing is available, so there is nothing to choose or book). No if it could still be "
                "asked, or if they simply declined to answer.")} for u in maybe})
            agreed = {u.key for u in maybe if ruled_out[u.key]["noul"] >= 0.75}
        except (ProviderError, KeyError, TypeError):
            agreed = set()
        for u in maybe:
            if u.key in agreed:
                u.status, u.value = "skipped", None
            elif u.status == "refused":
                u.value = None if not_applicable(u.value) else u.value
            else:
                a.updates.remove(u)  # Prism does not agree it was ruled out: it stays an open question
                log(db, task, "agent", "skip_refused", key=u.key)

    graded = [u for u in a.updates if u.status in ("confirmed", "estimate", "uncertain")]
    if not graded:
        return
    try:
        answers = sarvam.decide({"phone_call": talk}, {u.key: {
            "type": "choice", "criteria": ANSWER_GRADES,
            "instructions": "Judge only what THEM said in this finished phone call (a plain yes or no to a yes/no "
                            "question is a definite answer; a later answer replaces an earlier one). By the end of "
                            f"the call, how well did they settle this: {known[u.key]['description']}?"} for u in graded})
    except ProviderError as e:
        log(db, task, "agent", "scoring_skipped", reason=e.message[:200])
        return
    for u in graded:
        p = (answers.get(u.key) or {}).get("probabilities") or {}
        aside = p.get("not_addressed", 0)
        if not p:
            continue
        if aside >= 0.5:  # they never spoke about it: an answer read into the call was never given
            a.updates.remove(u)
            if u.status != "uncertain":
                log(db, task, "agent", "answer_dropped", key=u.key, value=u.value, not_addressed=round(aside, 3))
            continue
        p = {k: v / (1 - aside) for k, v in p.items() if k != "not_addressed"}
        usable, was = p.get("confirmed", 0) + p.get("estimate", 0), u.status
        if u.status != "uncertain" and 1 - usable >= SECOND_OPINION:
            u.status = "uncertain"
        elif u.status == "confirmed" and p.get("estimate", 0) >= SECOND_OPINION:
            u.status = "estimate"
        u.confidence = round(usable, 3)
        if u.status != was:
            log(db, task, "agent", "answer_downgraded", key=u.key, frm=was, to=u.status, confidence=u.confidence)


def _apply_review(db: DB, task: Task, user: User, call: CallAttempt, a: CallReview, turns: list[Turn]):
    live, s = _live(task), a.signals
    items = {i["key"]: dict(i) for i in task.required_info}
    theirs = [n for n, t in enumerate(turns, 1) if t.speaker == "recipient"]
    heard: dict[int, list] = {}  # transcript line -> the answers given there
    for u in a.updates:
        item = items.get(u.key)
        if not item:
            continue
        if item["status"] in ("confirmed", "estimate") and u.status not in ("confirmed", "estimate"):
            continue  # a clear answer from an earlier call is not undone by a vaguer one
        item["status"] = u.status
        item["value"] = None if u.status == "skipped" else u.value if u.value is not None else item.get("value")
        item["evidence"], item["confidence"] = u.evidence, u.confidence
        if u.line in theirs and u.evidence and _loose(u.evidence) not in _loose(turns[u.line - 1].text):
            item["evidence"] = turns[u.line - 1].text[:300]  # a quote is their words as spoken, never a retelling
        line = u.line if u.line in theirs else theirs[-1] if theirs else None
        if line:
            heard.setdefault(line, []).append({"key": u.key, "status": u.status, "confidence": u.confidence,
                                               "value": item["value"]})

    # What the bar in the call report is drawn from: which lines asked again, read back, or gave an answer.
    spoke = [t for t in turns if t.speaker == "agent"]
    again = _asked_again(a, turns, set(items))
    for n, t in enumerate(turns, 1):
        if t.speaker == "agent":
            t.intent = "verify" if n == a.read_back else "clarify" if n in again else "ask"
    if spoke and spoke[0].intent == "ask":
        spoke[0].intent = "open"
    for line in sorted({*heard, *theirs[-1:]}):
        log(db, task, "recipient", "turn_analyzed", updates=[g["key"] for g in heard.get(line, [])],
            signals=s.model_dump(exclude_defaults=True) if line == theirs[-1] else {},
            turn=turns[line - 1].id, grades=heard.get(line, []))

    code = voice.LANGUAGE_CODES.get(str(live.get("spoken") or "").strip().lower())
    if code:  # the agent reports the language the person actually spoke
        first = next((t for t in turns if t.language == code), None)  # where the call turned to it
        _switch_language(db, task, code, "detected", first.id if first else None)
    c = db.get(Contact, task.contact_id) if task.contact_id else None
    if c and task.recipient_language_confirmed:
        c.language = task.recipient_language
    if c and s.do_not_call:
        c.opted_out = True
    promised, callback = _parse_time(a.promised_at), _parse_time(s.callback_at)
    if a.promise and promised and promised > now():
        task.follow_up_at, task.follow_up_reason = promised, a.promise
    if s.not_convenient and callback and callback > now():
        task.follow_up_at, task.follow_up_reason = callback, "Recipient asked to be called back at this time."

    learned = any(i["status"] in ("confirmed", "estimate") for i in items.values())
    stopped = (s.do_not_call or s.stop_requested or s.wrong_person or s.cannot_help or s.unsupported_language
               or s.not_convenient)
    later = bool(task.follow_up_at and task.follow_up_at > now())
    if s.do_not_call:
        state, detail = "NEEDS_HUMAN_HELP", "They asked not to be called again."
    elif s.unsupported_language:
        state, detail = "NEEDS_HUMAN_HELP", "The call could not continue in their language."
    elif s.wrong_person or s.cannot_help or s.stop_requested:
        why = "wrong person" if s.wrong_person else "they can't help" if s.cannot_help else "they asked to stop"
        state, detail = "NEEDS_HUMAN_HELP", f"Call ended: {why}."
    elif s.not_convenient and not learned:
        state = "WAITING_FOLLOW_UP" if later else "NEEDS_HUMAN_HELP"
        detail = "They were busy." + (" Callback time recorded." if later else "")
    elif not learned:
        state, detail = "NEEDS_HUMAN_HELP", "The call connected, but the questions were not answered."
    else:
        for item in items.values():
            if item["status"] == "unknown":
                item["status"] = "unanswered"  # the call is over and this one never got an answer
        state = "WAITING_FOLLOW_UP" if later else "COMPLETED"
        detail = f"Follow-up recorded: {task.follow_up_reason}" if later else None
    task.required_info = list(items.values())

    _finish_call(db, task, call, "ended" if stopped else "completed")
    if _parse_time(live.get("ended_at")):
        call.ended_at = _parse_time(live["ended_at"])  # when the call ended, not when Kuroko finished reading it
    _forget_live(db, task)
    _summarize(db, task, user)
    if s.commitment_requested and s.commitment_requested not in task.approved_commitments and not stopped:
        task.pending_commitment = s.commitment_requested[:500]
        return request_call(db, task, user, kind="commitment")  # only the requester can agree to that
    task.next_action = "Wait for the follow-up time" if state == "WAITING_FOLLOW_UP" else \
        None if state == "COMPLETED" else "Review the result"
    transition(db, task, state, "agent", detail)
    if state == "WAITING_FOLLOW_UP":
        _schedule_follow_up(db, task)
    if state == "NEEDS_HUMAN_HELP":
        notify(db, task, "call_ended", "Call ended — " + detail, task.result_summary or detail)
    else:
        notify(db, task, "answer_received", "Result ready", task.result_summary or "")


def read_live_call(db: DB, task: Task, user: User) -> bool:
    """Read the transcript of a real call now. A model failure leaves it for another try; after REVIEW_TRIES
    the conversation is kept and the requester is asked to read it. Returns True when the task changed."""
    live = _live(task)
    if live.get("review") != "pending":
        return False
    tries = live.get("tries", 0) + 1
    _set_live(task, tries=tries, review_at=now().isoformat())
    db.commit()
    try:
        review_live_call(db, task, user)
    except ProviderError as e:
        db.rollback()
        call = active_call(task)
        if tries < REVIEW_TRIES or not call:
            return True
        _finish_call(db, task, call, "completed", "transcript not read")
        if _parse_time(live.get("ended_at")):
            call.ended_at = _parse_time(live["ended_at"])
        _forget_live(db, task)
        task.next_action = "Read the conversation below"
        transition(db, task, "NEEDS_HUMAN_HELP", "agent",
                   f"The call is saved below, but Kuroko could not read it ({e.message[:200]}).")
        notify(db, task, "call_ended", "Call ended", task.status_detail)
    return True


def settle_live_call(db: DB, task: Task, user: User) -> bool:
    """Housekeeping whenever a task with a real call is looked at: ask Sarvam whether the call has ended,
    finish reading a transcript that failed earlier, or stop waiting for a result that never came. Returns
    True when the task changed. A fetched result is left for the caller to read (read_live_call)."""
    call, live = active_call(task), _live(task)
    if not call or call.mode == "simulated":
        return False
    if live.get("review") == "pending":
        last = _parse_time(live.get("review_at"))
        if last and now() - last < timedelta(seconds=REVIEW_RETRY_SECONDS):
            return False  # a reading is under way
        return read_live_call(db, task, user)
    asked, changed = _parse_time(live.get("polled_at")), False
    if live.get("attempt_id") and not (asked and now() - asked < timedelta(seconds=POLL_SECONDS)):
        _set_live(task, polled_at=now().isoformat())
        db.commit()  # on record first, so two lookers do not both ask Sarvam at once
        try:
            payload = voice.fetch_result(live["attempt_id"], call.created_at)
        except ProviderError as e:
            payload, changed = None, True
            log(db, task, "agent", "call_check_failed", call_id=call.id, reason=e.message[:200])
        db.refresh(task)  # the result may have been pushed here while Sarvam was being asked
        call = active_call(task)
        if not call or _live(task).get("review"):
            return True
        if payload and payload.get("wrapping_up"):  # they hung up; Sarvam is still writing the transcript
            if not _live(task).get("hung_up_at"):
                _set_live(task, hung_up_at=payload.get("ended_at") or now().isoformat())
                log(db, task, "agent", "call_hung_up", call_id=call.id)
                changed = True
        elif payload:
            live_result(db, task, user, call, payload)
            return True
    if now() - call.created_at > timedelta(minutes=config.VOICE_RESULT_TIMEOUT_MINUTES):
        call_outcome(db, task, user, call.id, "failed", "no result came back from Sarvam")
        return True
    return changed


def needs_reading(task: Task) -> bool:
    """A real call has ended and nobody has started reading its transcript yet."""
    live = _live(task)
    return live.get("review") == "pending" and not live.get("review_at")


def check_live_call(db: DB, task: Task, user: User):
    """The worker's look at a real call that is still out: fetch its result and read it, or look again soon.
    This is what finishes a call when nobody has the app open."""
    settle_live_call(db, task, user)
    if needs_reading(task):
        db.commit()
        read_live_call(db, task, user)
    if live_phase(task):  # no result yet, or its transcript could not be read and gets another try
        n = _live(task).get("checks", 1) + 1
        _set_live(task, checks=n)
        wait = REVIEW_RETRY_SECONDS if _live(task).get("review") else 2 * POLL_SECONDS
        _schedule(db, task, "call_check", now() + timedelta(seconds=wait),
                  f"{active_call(task).id}:check:{n}")
