"""Kuroko on WhatsApp, through Meta's Cloud API (docs/whatsapp.md). A second front door to the same engine: it turns a
chat message into the step the website would have taken, and an engine update into a chat message.

- In: Meta posts each message to /api/whatsapp/webhook. It is saved (receive), then acted on (run_inbox).
- Out: replies and updates wait in the WhatsAppMessage table and are sent by deliver.
The engine still makes every decision. Nothing here can place a call that the engine's rules would refuse.
"""
import hashlib
import hmac
import logging
import re
import secrets
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

import httpx
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session as DB
from sqlalchemy.orm.exc import StaleDataError

from . import config, engine
from .db import Notification, SessionLocal, Task, User, WhatsAppLink, WhatsAppMessage, new_id, now
from .sarvam import LANGUAGES, ProviderError

log = logging.getLogger("whatsapp")
CODE_LETTERS = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # nothing that looks like something else
CODE_MINUTES = 10
STUCK = timedelta(minutes=6)   # longer than one request may run (vercel.json: 300 s), so its owner is gone
MAX_TRIES = 3
MAX_CHARS = 4000               # WhatsApp refuses a text over 4,096 characters
GRAPH = "https://graph.facebook.com/v23.0"
SLOW_DOWN = {4, 80007, 130429, 131056}  # Meta's codes for "too many messages just now"
NOT_TEXT = {"audio", "image", "video", "document", "sticker", "location", "contacts"}  # answered with "text only"
WAIT_DAYS = 1                  # how long an unanswered "call again?" still counts as the question a YES answers

YES = {"yes", "y", "yes please", "yep", "yeah", "ok", "okay", "sure", "call", "call now", "go ahead", "haan", "haa",
       "han", "ha", "haan ji", "ji", "ji haan", "👍", "हाँ", "हां", "हा", "जी", "जी हाँ", "होय", "हो", "હા", "હાં", "ஆம்", "ஆமா",
       "సరే", "అవును", "ಹೌದು", "ಸರಿ", "അതെ", "ശരി", "হ্যাঁ", "হ্যা", "ਹਾਂ", "ਹਾਂਜੀ", "ହଁ"}
NO = {"no", "n", "nope", "no thanks", "don't call", "dont call", "nahi", "nahin", "nako", "👎", "नहीं", "नही", "ना", "नाही", "नको",
      "ના", "નહીં", "નહિ", "இல்லை", "வேண்டாம்", "వద్దు", "లేదు", "ಬೇಡ", "ಇಲ್ಲ", "വേണ്ട", "ഇല്ല", "না", "ਨਹੀਂ", "ਨਾ", "ନା", "ନାହିଁ"}
CANCEL = {"cancel", "stop", "cancel it", "cancel call"}
HELLO = {"hi", "hii", "hey", "hello", "help", "start", "menu", "namaste", "namaskar", "hi kuroko", "hello kuroko",
         "नमस्ते", "नमस्कार", "નમસ્તે", "வணக்கம்", "నమస్కారం", "ನಮಸ್ಕಾರ", "നമസ്കാരം", "নমস্কার", "ਸਤ ਸ੍ਰੀ ਅਕਾਲ", "ନମସ୍କାର"}

HOW_TO = ("Tell me who to call, their number and what to find out. For example:\n"
          "_Ask the bus driver on 98765 43210 when he will reach Guindy._")


# ---------------------------------------------------------------- linking a number to an account

def _hash(code: str) -> str:
    return hashlib.sha256(code.encode()).hexdigest()


def _wa_url(text: str) -> str:
    return f"https://wa.me/{config.WHATSAPP_NUMBER.lstrip('+')}?text={quote(text)}"


def status(db: DB, user: User) -> dict:
    link = db.get(WhatsAppLink, user.id)
    phone = link.phone if link else None
    return {"enabled": config.WHATSAPP_ON, "linked": bool(phone),
            "phone": f"••••{phone[-4:]}" if phone and phone.startswith("+") else None,
            "test_number": config.WHATSAPP_NUMBER.startswith("+1555"),  # Meta's: only talks to phones added first
            "chat_url": _wa_url("Hi Kuroko") if config.WHATSAPP_ON else None}


def start_link(db: DB, user: User) -> dict:
    """A one-time code for this account. Whoever sends it from WhatsApp links the number they send it from."""
    code = "".join(secrets.choice(CODE_LETTERS) for _ in range(6))
    link = db.get(WhatsAppLink, user.id)
    if not link:
        link = WhatsAppLink(user_id=user.id)
        db.add(link)
    link.code_hash, link.code_expires_at = _hash(code), now() + timedelta(minutes=CODE_MINUTES)
    return {"link_url": _wa_url(f"Hi Kuroko! Link my account: {code}"),
            "expires_at": link.code_expires_at}


def unlink(db: DB, user: User):
    link = db.get(WhatsAppLink, user.id)
    if link:
        db.delete(link)


def _use_code(db: DB, phone: str, code: str) -> str:
    link = db.scalar(select(WhatsAppLink).where(WhatsAppLink.code_hash == _hash(code)))
    if not link or link.code_expires_at < now():
        return f"That code has expired or was already used. Get a new one at {config.PUBLIC_BASE_URL}"
    other = db.scalar(select(WhatsAppLink).where(WhatsAppLink.phone == phone, WhatsAppLink.user_id != link.user_id))
    if other:
        db.delete(other)  # one number, one account: the newest link wins
        db.flush()
    link.phone, link.linked_at, link.code_hash, link.code_expires_at = phone, now(), None, None
    user = db.get(User, link.user_id)
    engine.track(db, user.id, "whatsapp_linked")
    name = f", {user.display_name}" if user.display_name else ""
    return f"Hi{name}! This number is now connected to your Kuroko account.\n\n{HOW_TO}"


# ---------------------------------------------------------------- messages coming in

def signed_by_meta(raw: bytes, signature: str) -> bool:
    """Meta signs the exact body it posts with the app secret."""
    good = "sha256=" + hmac.new(config.WHATSAPP_APP_SECRET.encode(), raw, hashlib.sha256).hexdigest()
    return hmac.compare_digest(good.encode(), signature.encode())


def receive(db: DB, payload: dict) -> list[str]:
    """Save the new messages in one post from Meta. Returns whose inboxes now have something to act on."""
    senders = []
    for value in (c.get("value") or {} for e in payload.get("entry") or [] for c in e.get("changes") or []):
        if (value.get("metadata") or {}).get("phone_number_id") != config.WHATSAPP_PHONE_NUMBER_ID:
            continue  # another number of the same business account
        for s in value.get("statuses") or []:
            if s.get("status") == "failed":  # accepted by Meta, then not delivered: this is the only place it shows
                log.warning("a message was not delivered: %s",
                            "; ".join(f"{e.get('code')}: {e.get('title')}" for e in s.get("errors") or []))
        for m in value.get("messages") or []:
            sender = _save(db, m)
            if sender and sender not in senders:
                senders.append(sender)
    return senders


def _save(db: DB, m: dict) -> str | None:
    number = str(m.get("from") or "").lstrip("+")
    sender = f"+{number}" if number else m.get("from_user_id")  # no number: they go by a WhatsApp username
    text = str((m.get("text") or {}).get("body") or "").strip()
    if not m.get("id") or not sender or not (text or m.get("type") in NOT_TEXT):
        return None  # a reaction, a deleted message, a system notice
    try:  # when they sent it, not when it got here: Meta keeps retrying a missed message for days
        sent = min(datetime.fromtimestamp(int(m["timestamp"]) + 1, timezone.utc), now())
    except (KeyError, ValueError, OverflowError, OSError):
        sent = now()
    db.add(WhatsAppMessage(id=m["id"], direction="in", phone=sender, body=text[:3000], created_at=sent))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return None  # Meta sent the same message again
    return sender


def run_inbox(phone: str):
    """Act on this number's waiting messages, oldest first, then send the replies."""
    with SessionLocal() as db:
        while msg := _claim_next(db, phone):
            _handle(db, msg.id)
            deliver(db)


def _claim_next(db: DB, phone: str) -> WhatsAppMessage | None:
    """The next message of this number, unless another request is still busy with an earlier one: that request
    picks this one up when it is done. So "ask the driver" and then "98765 43210" are read in order."""
    # ponytail: two messages in the same instant can both be claimed; the task's version lock keeps that safe
    mine = (WhatsAppMessage.direction == "in", WhatsAppMessage.phone == phone)
    if db.scalar(select(WhatsAppMessage.id).where(*mine, WhatsAppMessage.status.in_(("running", "working")),
                                                  WhatsAppMessage.claimed_at > now() - STUCK).limit(1)):
        return None
    for mid in db.scalars(select(WhatsAppMessage.id).where(*mine, WhatsAppMessage.status == "pending")
                          .order_by(WhatsAppMessage.created_at)).all():
        if _claim(db, mid):
            return db.get(WhatsAppMessage, mid)
    return None


def _claim(db: DB, message_id: str) -> bool:
    won = db.execute(update(WhatsAppMessage).where(WhatsAppMessage.id == message_id, WhatsAppMessage.status == "pending")
                     .values(status="running", claimed_at=now(), attempts=WhatsAppMessage.attempts + 1)
                     .execution_options(synchronize_session=False)).rowcount == 1
    db.commit()
    db.expire_all()
    return won


def _handle(db: DB, message_id: str):
    msg = db.get(WhatsAppMessage, message_id)
    try:
        reply = _act(db, msg)
        if reply:
            _queue(db, msg.phone, reply)
        db.commit()
    except StaleDataError:  # the task changed at the same moment, for example on the website
        db.rollback()
        _queue(db, msg.phone, "Something changed while I was reading that. Please send it again.")
    except (engine.EngineError, ProviderError) as e:
        db.rollback()
        _queue(db, msg.phone, e.message)
    except Exception:
        db.rollback()
        log.exception("message %s failed", message_id)
        _queue(db, msg.phone, "Sorry, something went wrong on my side. Please try again.")
    msg = db.get(WhatsAppMessage, message_id)
    msg.status, msg.body = "done", ""
    db.commit()


def _queue(db: DB, phone: str, text: str):
    db.add(WhatsAppMessage(id=new_id(), direction="out", phone=phone, body=text))


def _begin(msg: WhatsAppMessage):
    """From the next commit on, this message has had an effect and must never be run a second time."""
    msg.status = "working"


def _plain(text: str) -> str:
    return re.sub(r"\s+", " ", text.strip(" \n\t.,!?।*_\"'").replace("’", "'")).lower()


def _phone_in(text: str) -> str | None:
    """The one phone number in a message. Read by rule, not by the model: one wrong digit rings a stranger."""
    text = re.sub(r"\+(?!91)\d[\d\s-]*", " ", text)  # another country's number: never read its tail as an Indian one
    found = {engine.normalize_phone(m) for m in re.findall(r"(?<!\d)(?:\+?91[\s-]?|0)?\d(?:[\s-]?\d){9}(?!\d)", text)}
    found.discard(None)
    return found.pop() if len(found) == 1 else None


def _act(db: DB, msg: WhatsAppMessage) -> str | None:
    """Do what one message asks. Returns the reply, or None when an engine update already says it."""
    code = re.search(r"link my account\W*([a-z0-9]{6})\b", msg.body, re.I)
    if code:
        _begin(msg)
        return _use_code(db, msg.phone, code[1].upper())
    link = db.scalar(select(WhatsAppLink).where(WhatsAppLink.phone == msg.phone))
    if not link:
        return ("Hi, I'm Kuroko. I make phone calls for you and bring back the answer. "
                f"To start, sign in and connect WhatsApp: {config.PUBLIC_BASE_URL}")
    user = db.get(User, link.user_id)
    msg.user_id = user.id
    if not msg.body:
        return "I can only read text messages for now. Please type what you need."

    text = _plain(msg.body)
    numbered = re.fullmatch(r"(.+?) (\d)", text)
    word, number = (numbered[1], int(numbered[2])) if numbered and numbered[1] in YES | NO | CANCEL else (text, None)
    tasks = [t for t in db.scalars(select(Task).where(Task.user_id == user.id, Task.state.not_in(engine.TERMINAL))
                                   .order_by(Task.updated_at.desc()).limit(50)) if engine.on_whatsapp(t)]
    waiting = sorted((t for t in tasks if _needs_yes(t)), key=lambda t: t.created_at)
    asking = next((t for t in tasks if t.state == "AWAITING_INPUT"), None)

    if word in CANCEL and asking and not waiting:
        _begin(msg)
        engine.cancel(db, asking, user)
        return "OK, I've dropped that one."
    if word in YES | NO | CANCEL and (waiting or not asking):  # "no" can also be the answer to a question
        if not waiting:
            out = next((t for t in tasks if engine.active_call(t)), None)
            if out and word in CANCEL:
                _begin(msg)
                engine.cancel(db, out, user)
                return f"I can't hang up a call that is already out, but I'll ignore the result of the one to {_who(out)}."
            return f"Nothing is waiting for your OK right now.\n\n{HOW_TO}"
        task = waiting[0] if len(waiting) == 1 and number is None else None
        if number and 1 <= number <= len(link.choices or []):
            task = next((t for t in waiting if t.id == link.choices[number - 1]), None)
        if not task:  # never guess which phone to ring
            link.choices = [t.id for t in waiting[:9]]
            return "Which one?\n" + "\n".join(f"{n}. {_who(t)}: {_goal(t)}" for n, t in enumerate(waiting[:9], 1)) + \
                "\n\nReply *YES 1* or *NO 1*, with the right number."
        link.choices = []
        _begin(msg)
        return _go(db, task, user, msg) if word in YES else _decline(db, task, user)

    proposed = next((t for t in reversed(waiting) if t.state == "AWAITING_APPROVAL"), None)
    if text in HELLO:
        if asking:
            return _ask_details(asking)
        return _approval_card(proposed) if proposed else \
            f"Hi{', ' + user.display_name if user.display_name else ''}! {HOW_TO}"
    if asking and (not proposed or asking.updated_at > proposed.updated_at):
        return _answer(db, asking, user, msg)
    if proposed:  # not a yes or a no: they want the plan changed. The new plan needs a new YES.
        _begin(msg)
        engine.decide_approval(db, proposed, user, _pending(proposed), "edit", msg.body, _phone_in(msg.body))
        return _plan(db, proposed, user)
    return _new_task(db, user, msg)


def _new_task(db: DB, user: User, msg: WhatsAppMessage) -> str | None:
    if len(msg.body) < 5:
        return HOW_TO
    allowed = engine.real_call_allowance(db, user)
    if not allowed["allowed"]:  # say so before planning: a rehearsal can't happen in a chat
        return {"limit": f"You've used your {allowed['limit']} real calls, so I can't ring a phone for you.",
                "daily": "Today's real calls are used up for everyone. Please try again tomorrow."}.get(
            allowed["reason"], "I can't ring real phones right now.") + \
            f"\nYou can still rehearse a call at {config.PUBLIC_BASE_URL}"
    _begin(msg)
    task = engine.create_task(db, user, msg.body, user.language or "en-IN", channel="whatsapp")
    phone = _phone_in(msg.body)
    if phone:
        engine.resolve_contact(db, task, None, phone)
    engine.begin_planning(db, task)
    return _plan(db, task, user)


def _plan(db: DB, task: Task, user: User) -> str | None:
    db.commit()  # on record first: if this request is cut off, the worker plans the task instead
    engine.run_planning(db, task, user)
    return _calling(task) if engine.active_call(task) else None  # otherwise the engine queued what comes next


def _answer(db: DB, task: Task, user: User, msg: WhatsAppMessage) -> str | None:
    phone = _phone_in(msg.body)
    only_number = bool(phone) and not re.search(r"[^\d\s+\-().]", msg.body)
    if not phone and set(task.missing_inputs) <= {"contact_phone", "contact_choice"}:
        return "I still need the phone number: 10 digits, for example 98765 43210. Or reply *CANCEL*."
    _begin(msg)
    engine.provide_inputs(db, task, user, None if only_number else msg.body, None, None, phone, None)
    return _plan(db, task, user)


# ---------------------------------------------------------------- yes and no

def _pending(task: Task):
    return next((a for a in reversed(task.approvals) if a.status == "pending"), None)


def _needs_yes(task: Task) -> bool:
    if task.state == "AWAITING_APPROVAL":
        return bool(_pending(task))
    recent = task.updated_at > now() - timedelta(days=WAIT_DAYS)
    return recent and (task.state == "WAITING_RETRY" or
                       task.state == "WAITING_FOLLOW_UP" and bool(task.checkpoint.get("follow_up_due")))


def _go(db: DB, task: Task, user: User, msg: WhatsAppMessage) -> str | None:
    if engine.call_line(db, task, user)["mode"] == "simulated":
        return f"I can't ring a real phone for you right now. Open {config.PUBLIC_BASE_URL} to rehearse this call."
    if task.state == "WAITING_RETRY":
        engine.retry(db, task, user)
    elif task.state == "WAITING_FOLLOW_UP":
        engine.follow_up_decision(db, task, user, "call")
    elif _pending(task).created_at > msg.created_at:  # the YES was sent before this plan was: it isn't about it
        return _approval_card(task)
    if task.state == "AWAITING_APPROVAL":  # after "call again?" the YES already is the approval: don't ask twice
        engine.decide_approval(db, task, user, _pending(task), "approve")
    return _calling(task) if engine.active_call(task) else None


def _decline(db: DB, task: Task, user: User) -> str:
    if task.state == "WAITING_FOLLOW_UP":
        engine.follow_up_decision(db, task, user, "dismiss")
    else:
        engine.cancel(db, task, user)
    return f"OK, I won't call {_who(task)}."


# ---------------------------------------------------------------- wording

def _who(task: Task) -> str:
    return task.contact_name or task.contact_phone or "them"


def _goal(task: Task) -> str:
    return (task.checkpoint.get("goal_for_requester") or task.original_request)[:300]


def _calling(task: Task) -> str:
    return f"Calling {_who(task)} now. I'll message you when the call is over."


def _approval_card(task: Task) -> str:
    """What a YES approves: worded from the approval itself, so it shows exactly the call that will be made."""
    a = _pending(task)
    p = a.payload
    reasons = [r for r in a.reasons if not r.startswith("You approve every call")]
    lines = [f"*Call {p['contact_name'] or 'this number'}?*  {p['phone']}", _goal(task), "", "I'll ask:",
             *(f"{n}. {q}" for n, q in enumerate(p["questions"], 1)), "",
             f"Language: {LANGUAGES.get(p['recipient_language'], 'English')}", *reasons, "",
             "Reply *YES* to call, *NO* to drop it, or tell me what to change."]
    return "\n".join(lines)


def _ask_details(task: Task) -> str:
    ask = {"contact_phone": "What is their phone number? (10 digits)",
           "contact_choice": "You have more than one contact with that name. Which phone number should I call?"}
    return f"{_goal(task)}\n\n" + "\n".join(ask.get(m, m) for m in task.missing_inputs)


def _update_text(db: DB, n: Notification) -> str | None:
    """An engine update as a chat message, worded from how the task stands now. None: it no longer matters."""
    task = db.get(Task, n.task_id) if n.task_id else None
    if not task:
        return None
    if n.kind == "approval_needed":
        if not _pending(task) or task.state != "AWAITING_APPROVAL":
            return None
        before = f"{task.result_summary}\n\n" if task.calls and task.result_summary else ""
        return before + _approval_card(task)
    if n.kind == "input_needed":
        return _ask_details(task) if task.state == "AWAITING_INPUT" else None
    if n.kind == "answer_received":
        return f"*{_who(task)}*\n{n.body}"
    if n.kind == "follow_up_due":
        return f"*{_who(task)}*\n{n.body}\nReply *YES* or *NO*." if _needs_yes(task) else None
    if n.kind == "call_failed" and task.state == "WAITING_RETRY":
        if "Automatic retry" in n.body:
            return f"*{_who(task)}*\n{n.body}"
        return f"*{_who(task)}*\n{task.status_detail}\nCall again? Reply *YES* or *NO*."
    return f"*{n.title}*" + (f"\n{n.body}" if n.body and n.body not in n.title else "")


# ---------------------------------------------------------------- messages going out

class SendError(Exception):
    def __init__(self, message: str, retryable: bool):
        super().__init__(message)
        self.retryable = retryable


def send(phone: str, text: str):
    """Hand one message to Meta."""
    if len(text) > MAX_CHARS:
        text = text[:MAX_CHARS - 1] + "…"
    to = {"to": phone.lstrip("+")} if phone.startswith("+") else {"recipient": phone}
    try:
        r = httpx.post(f"{GRAPH}/{config.WHATSAPP_PHONE_NUMBER_ID}/messages", timeout=15,
                       headers={"Authorization": f"Bearer {config.WHATSAPP_TOKEN}"},
                       json={"messaging_product": "whatsapp", "recipient_type": "individual", **to, "type": "text",
                             "text": {"body": text, "preview_url": False}})
    except httpx.HTTPError as e:
        raise SendError(f"cannot reach Meta ({type(e).__name__})", retryable=True)
    if r.status_code >= 400:
        try:
            error = r.json()["error"]
            code, detail = error.get("code"), error.get("message")
        except (ValueError, KeyError, TypeError, AttributeError):
            code = detail = None
        hint = {190: " (WHATSAPP_TOKEN has expired or is wrong)",
                131030: " (add this phone to the test number's recipient list)"}.get(code, "")
        raise SendError(f"HTTP {r.status_code} {code}: {detail}"[:300] + hint,
                        retryable=r.status_code == 429 or r.status_code >= 500 or code in SLOW_DOWN)


def deliver(db: DB, user_id: str | None = None):
    """Send what is waiting, oldest first (only this user's updates when user_id is given). It never raises: a
    message that can't go out must not undo the call it reports, and the website still shows every update."""
    if not config.WHATSAPP_ON:
        return
    try:
        q = select(WhatsAppMessage.id).where(WhatsAppMessage.direction == "out", WhatsAppMessage.status == "pending")
        if user_id:
            q = q.where(WhatsAppMessage.user_id == user_id)
        for mid in db.scalars(q.order_by(WhatsAppMessage.created_at).limit(20)).all():
            if _claim(db, mid):
                _send_one(db, db.get(WhatsAppMessage, mid))
    except Exception:
        db.rollback()
        log.exception("sending WhatsApp messages failed")


def _send_one(db: DB, m: WhatsAppMessage):
    phone, text = m.phone, m.body
    if m.notification_id:
        n, link = db.get(Notification, m.notification_id), db.get(WhatsAppLink, m.user_id)
        phone, text = link.phone if link else None, _update_text(db, n) if n else None
    if phone and text:
        for last in (False, True):
            try:
                send(phone, text)
                break
            except SendError as e:
                if e.retryable and not last:
                    time.sleep(3)  # too many at once, or a hiccup at Meta
                    continue
                log.warning("message %s was not sent: %s", m.id, e)
                m.status = "pending" if e.retryable and m.attempts < MAX_TRIES else "failed"
                db.commit()
                return
    m.status, m.body = "done", ""
    db.commit()


def catch_up(db: DB):
    """The worker's pass: whatever a cut-off request left behind, then everything still waiting to go out."""
    if not config.WHATSAPP_ON:
        return
    old = WhatsAppMessage.claimed_at < now() - STUCK
    db.execute(update(WhatsAppMessage).where(WhatsAppMessage.status == "running", old,
                                             WhatsAppMessage.attempts >= MAX_TRIES).values(status="failed")
               .execution_options(synchronize_session=False))
    for was, becomes in (("working", "done"), ("running", "pending")):  # one that had begun to act is not run again
        db.execute(update(WhatsAppMessage).where(WhatsAppMessage.status == was, old).values(status=becomes)
                   .execution_options(synchronize_session=False))
    db.commit()
    db.expire_all()
    for phone in db.scalars(select(WhatsAppMessage.phone).where(
            WhatsAppMessage.direction == "in", WhatsAppMessage.status == "pending").distinct()).all():
        run_inbox(phone)
    deliver(db)
