"""The owner's view of how the app is used: accounts, calls, cost, languages, features. Built only from
UsageEvent rows and the list of accounts, so it holds no call content and no phone numbers."""
import math
from collections import Counter, defaultdict
from datetime import timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import select
from sqlalchemy.orm import Session as DB

from . import config
from .db import UsageEvent, User, now
from .engine import is_guest

REAL = ("real_call_started", "real_call_again")
CALLS = REAL + ("rehearsal_call",)
# What each step of the funnel needs a person to have done.
FUNNEL = [("Opened the app", None), ("Created a task", {"task_created"}), ("Placed a call", set(CALLS)),
          ("Finished a call", {"call_completed"}), ("Got an answer", {"task_completed"})]


def _kind(e: UsageEvent) -> str:
    """A finer kind for the two events whose meaning depends on a label."""
    if e.kind == "call_finished" and e.detail.get("status") == "completed":
        return "call_completed"
    if e.kind == "task_finished" and e.detail.get("state") == "COMPLETED":
        return "task_completed"
    return e.kind


def _minutes(e: UsageEvent) -> int:
    """Billed minutes of one finished real call: Sarvam charges whole minutes of a connected call."""
    if e.kind != "call_finished" or e.detail.get("mode") == "simulated":
        return 0
    return math.ceil((e.detail.get("seconds") or 0) / 60)


def _totals(events: list[UsageEvent], users: list[User]) -> dict:
    kinds = Counter(e.kind for e in events)
    minutes = sum(_minutes(e) for e in events)
    return {"accounts": sum(not is_guest(u) for u in users), "guests": sum(is_guest(u) for u in users),
            "tasks": kinds["task_created"], "real_calls": kinds["real_call_started"] + kinds["real_call_again"],
            "rehearsal_calls": kinds["rehearsal_call"], "real_minutes": minutes,
            "estimated_cost": round(minutes * config.VOICE_RATE_PER_MINUTE, 2),
            "real_call_users": len({e.user_id for e in events if e.kind in REAL and e.user_id})}


def _ranked(counter: Counter, key: str) -> list[dict]:
    return [{key: name, "count": n} for name, n in counter.most_common(12)]


def build(db: DB, owner: User, days: int = 14) -> dict:
    """Everything the Insights page shows. All events are read at once: fine at the size this app has today."""
    try:
        zone = ZoneInfo(owner.timezone)
    except (ZoneInfoNotFoundError, ValueError):
        zone = ZoneInfo("Asia/Kolkata")
    users = db.scalars(select(User)).all()
    events = db.scalars(select(UsageEvent).order_by(UsageEvent.created_at)).all()
    today = now().astimezone(zone).date()
    first_day = today - timedelta(days=days - 1)
    in_period = lambda t: t.astimezone(zone).date() >= first_day
    recent = [e for e in events if in_period(e.created_at)]
    recent_users = [u for u in users if in_period(u.created_at)]

    by_day = {first_day + timedelta(days=n): {"new_accounts": 0, "new_guests": 0, "tasks": 0, "real_calls": 0,
                                               "rehearsal_calls": 0} for n in range(days)}
    for u in recent_users:
        by_day[u.created_at.astimezone(zone).date()]["new_guests" if is_guest(u) else "new_accounts"] += 1
    for e in recent:
        day = by_day[e.created_at.astimezone(zone).date()]
        if e.kind == "task_created":
            day["tasks"] += 1
        elif e.kind in REAL:
            day["real_calls"] += 1
        elif e.kind == "rehearsal_call":
            day["rehearsal_calls"] += 1

    did = defaultdict(set)  # user id -> the kinds of thing they did in the period
    for e in recent:
        if e.user_id:
            did[e.user_id].add(_kind(e))
    funnel = [{"step": step, "users": sum(1 for kinds in did.values() if needs is None or kinds & needs)}
              for step, needs in FUNNEL]

    features, people = Counter(), defaultdict(set)
    for e in recent:
        name = f"{e.kind}:{e.detail.get('name')}" if e.kind in ("screen", "mascot", "report") else e.kind
        features[name] += 1
        if e.user_id:
            people[name].add(e.user_id)

    stats = defaultdict(lambda: {"tasks": 0, "real_calls": 0, "rehearsal_calls": 0, "real_minutes": 0, "last": None})
    for e in events:
        if not e.user_id:
            continue
        s = stats[e.user_id]
        s["last"] = e.created_at
        s["tasks"] += e.kind == "task_created"
        s["real_calls"] += e.kind in REAL
        s["rehearsal_calls"] += e.kind == "rehearsal_call"
        s["real_minutes"] += _minutes(e)
    people_rows = sorted(users, key=lambda u: (stats[u.id]["last"] or u.created_at), reverse=True)[:50]

    period = _totals(recent, recent_users)
    period["active_users"] = len(did)
    return {
        "days": days, "generated_at": now(),
        "limits": {"per_user": config.REAL_CALLS_PER_USER, "per_day": config.REAL_CALLS_PER_DAY,
                   "started_last_24h": sum(1 for e in events if e.kind == "real_call_started"
                                           and e.created_at >= now() - timedelta(hours=24)),
                   "rate_per_minute": config.VOICE_RATE_PER_MINUTE, "phone_line": config.TELEPHONY_MODE != "simulated"},
        "totals": _totals(events, users), "period": period, "funnel": funnel,
        "by_day": [{"day": d.isoformat(), **v} for d, v in by_day.items()],
        "languages": {
            "requester": _ranked(Counter(e.detail.get("requester_language") for e in recent
                                         if e.kind == "task_created" and e.detail.get("requester_language")), "code"),
            "recipient": _ranked(Counter(e.detail.get("recipient_language") for e in recent
                                         if e.kind == "task_created" and e.detail.get("recipient_language")), "code")},
        "outcomes": {
            "tasks": _ranked(Counter(e.detail.get("state") for e in recent if e.kind == "task_finished"), "state"),
            "real_calls": _ranked(Counter(e.detail.get("status") for e in recent if e.kind == "call_finished"
                                          and e.detail.get("mode") != "simulated"), "status"),
            "rehearsal_calls": _ranked(Counter(e.detail.get("status") for e in recent if e.kind == "call_finished"
                                               and e.detail.get("mode") == "simulated"), "status")},
        "features": [{"kind": k, "events": n, "users": len(people[k])} for k, n in features.most_common(40)],
        "users": [{"name": u.display_name or None, "email": None if is_guest(u) else u.email, "guest": is_guest(u),
                   "joined": u.created_at, "last_active": stats[u.id]["last"],
                   **{k: int(stats[u.id][k]) for k in ("tasks", "real_calls", "rehearsal_calls", "real_minutes")}}
                  for u in people_rows],
    }
