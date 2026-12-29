# Kuroko: an AI agent that makes your phone calls, in 10 Indian languages

> **Track: Stop Procrastinating (Resolution 05)** · [Sarvam Year-End Hackathon](https://www.sarvam.ai/year-end-hackathon), December 2026
>
> The track asks for an agent that gets everyday tasks done for you. Kuroko is that agent for phone calls: it makes the day-to-day calls you keep putting off, and tells you the answer.

**You speak your language. Kuroko speaks theirs.** Built on Sarvam AI.

**Try it live: [kuroko-orcin.vercel.app](https://kuroko-orcin.vercel.app)** · tap **Try it now**, no sign-up needed.

Kuroko is for the phone call you keep putting off: the plumber, the clinic, the supplier, the bus conductor who speaks another language. You say what you need. Kuroko makes the call, asks the questions, asks again when an answer is vague, and brings back the answer in your language.

## At a glance

| | |
|---|---|
| **What it does** | Takes a request by voice or text, plans the call, asks your approval, phones the person, and reports back what is confirmed and what is not |
| **Problem it solves** | Everyday calls that don't get made, because of time, hesitation or a language gap. Kuroko is an agent that gets those everyday tasks done for you |
| **Hackathon track** | Stop Procrastinating (Resolution 05) |
| **Sarvam products (6)** | Sarvam 105B, Sarvam Prism, Saaras, Bulbul, Mayura and Sarvam Voice Agents. No other AI provider is used. [What each one does](#sarvam-products-used) |
| **Indian languages (10)** | Hindi, Gujarati, Tamil, Telugu, Kannada, Malayalam, Marathi, Bengali, Punjabi and Odia, plus English. [What works in each](#languages) |
| **Live link** | [kuroko-orcin.vercel.app](https://kuroko-orcin.vercel.app). **Try it now** runs a rehearsal call with no sign-up; a free account gets 3 real phone calls |
| **Run it yourself** | [Setup](#setup) takes about five minutes and needs one Sarvam API key. In the app, **Try it now** needs no sign-up |
| **Real phone calls** | Through Sarvam Voice Agents. One real call has been run end to end, in Gujarati. Without a phone line, every call is a clearly labelled rehearsal |
| **Tests** | 150 automated tests, all offline |

**Contents:** [Sarvam products used](#sarvam-products-used) · [Languages](#languages) · [The app](#the-app) · [Setup](#setup) · [Try a call](#try-a-call-rehearsal) · [Architecture](#architecture) · [Testing](#testing) · [Status and known limitations](#status-and-known-limitations) · [What's next](#whats-next)

**Why the name?** In Japanese theatre, a *kuroko* (黒子) is the stagehand dressed in black who makes the show work without being noticed. Kuroko does the same for your phone calls, and the app borrows its look from that stage: the three-coloured kabuki curtain, a red seal on a finished report.

## How it works

You tell Kuroko what you need, in your own language. It works out the goal and the facts it has to collect. It phones the right person and speaks their language. When an answer is vague or contradictory, it asks a follow-up. It reads the answers back to confirm them, then reports to you in your language and says clearly which facts are confirmed, which are estimates and which are still unanswered.

It's a goal-driven task engine, not a script for one scenario. Asking a bus conductor about an arrival time, checking a delivery with a supplier and confirming an appointment with a clinic all go through the same code path.

| You (requester) | The person called (recipient) |
|---|---|
| Speak or type a request in any of 10 Indian languages, or English | Hears an AI assistant that says it's an AI and why it's calling |
| Approve, edit or reject each proposed call | Just answers in their own language: Kuroko detects it and switches, and asks whether now is a good time |
| Get push notifications for answers, failures and follow-ups | Gets only questions that matter for the task, plus a short read-back |
| Get the result in your language, with uncertainty stated, plus a call report: answers confirmed, how sure Kuroko is of each one, time on the call, attempts, read-back, language, and a timeline of the call you can tap to jump to any moment | Can refuse, stop, ask for a callback or opt out, and is never called again after opting out |

> **Rehearsal calls and real calls.** Without a phone line, a call is a rehearsal: no real phone rings. On the call screen the other person is played either by an AI stand-in (Sarvam 105B, speaking with a second Bulbul voice) or by you, typing or speaking their replies. Kuroko's side is the real engine. Every rehearsal is labelled "Rehearsal call", is stored with `mode = "simulated"`, and is never presented as a real phone call.
>
> **Who rings a real phone.** With a phone line set, a guest ("Try it now") still gets rehearsals. A signed-up account gets 3 tasks that ring a real phone, then rehearsals again; everyone together is capped at 20 real-call tasks in 24 hours. Calling the same person back does not use another one. The approval card says which kind of call is about to happen and why. See [docs/real-calls.md](docs/real-calls.md#who-may-ring-a-real-phone).
>
> With a phone line connected through **Sarvam Voice Agents**, the same approved call rings a real phone: Sarvam's voice agent holds the conversation with Kuroko's opening line and questions, and Kuroko reads the transcript, scores the answers with Sarvam Prism and writes the same report. Setup is in [docs/real-calls.md](docs/real-calls.md). This path is tested against a stand-in for Sarvam's phone service, and one call placed by Kuroko to a real phone has been run end to end (in Gujarati, on 27 December 2026).

## Sarvam products used

| Product | What it does in Kuroko | Code |
|---|---|---|
| **Saaras** (`saaras:v4`) | Hears your spoken request, and the other person's replies in whatever language they speak (auto-detect) | `backend/app/sarvam.py`: `transcribe` |
| **Sarvam 105B** (`sarvam-105b`) | Plans the call and judges every answer, with reasoning on and strict JSON output | `backend/app/llm.py`: `ask_json` |
| **Sarvam 105B** (`sarvam-105b-conversations`) | Writes what Kuroko says next, the subtitles and the final report | `backend/app/llm.py`: `ask_json` |
| **Sarvam Prism** (`sarvam-prism`) | A second opinion on every answer: grades the other person's exact words as clear, approximate, vague or refused, with a calibrated confidence you see in the report. A vague answer is asked again, never passed on. Also re-checks the planner when it turns a request down | `backend/app/sarvam.py`: `decide`; `backend/app/engine.py`: `score_answers`, `refusal_looks_wrong` |
| **Bulbul** (`bulbul:v3`) | Speaks Kuroko's lines and reads you the result, in 11 languages | `backend/app/sarvam.py`: `synthesize` |
| **Mayura** (`mayura:v1`) | Detects the language the other person answers in, so the call switches to it; puts each planned question into your language; writes the subtitles whenever 105B cannot | `backend/app/sarvam.py`: `identify_language`, `translate` |
| **Sarvam Voice Agents** (Instant Outbound) | Places the real phone call once a phone number is connected, and sends back the outcome and transcript. Run on a real number once so far (a Gujarati call) | `backend/app/voice.py`; `backend/app/engine.py`: `_dial`, `live_result`, `review_live_call` |

**Sarvam is the whole pipeline, not one call.** A single task uses the products in this order:

1. **Saaras** turns your spoken request into text.
2. **Sarvam 105B** works out the goal and the questions to ask. **Sarvam Prism** double-checks the plan when 105B turns a request down.
3. You approve. **Bulbul** speaks Kuroko's opening line, or **Sarvam Voice Agents** rings the real phone.
4. **Saaras** hears each reply and **Mayura** detects its language, so the call switches to it. **Sarvam 105B** writes subtitles in your language, reading the lines together so each one is understood in context.
5. **Sarvam 105B** judges each answer and **Sarvam Prism** grades the person's exact words. A vague answer is asked again.
6. **Sarvam 105B** writes the report in your language and **Bulbul** reads it to you.

## Languages

Ten Indian languages and English work for both sides of the call. You pick your own language once. You never pick the other person's: Kuroko starts with its best guess and switches to whatever they answer in.

| Language | Code | Speak or type your request (Saaras) | Kuroko's voice on the call (Bulbul) | Subtitles and report in it (105B, Mayura) |
|---|---|---|---|---|
| हिन्दी Hindi | `hi-IN` | Yes | Yes | Yes |
| ગુજરાતી Gujarati | `gu-IN` | Yes | Yes | Yes |
| தமிழ் Tamil | `ta-IN` | Yes | Yes | Yes |
| తెలుగు Telugu | `te-IN` | Yes | Yes | Yes |
| ಕನ್ನಡ Kannada | `kn-IN` | Yes | Yes | Yes |
| മലയാളം Malayalam | `ml-IN` | Yes | Yes | Yes |
| मराठी Marathi | `mr-IN` | Yes | Yes | Yes |
| বাংলা Bengali | `bn-IN` | Yes | Yes | Yes |
| ਪੰਜਾਬੀ Punjabi | `pa-IN` | Yes | Yes | Yes |
| ଓଡ଼ିଆ Odia | `od-IN` | Yes | Yes | Yes |
| English | `en-IN` | Yes | Yes | Yes |

All eleven go through the same code: the list and each language's voices are in `backend/app/sarvam.py` (`LANGUAGES`, `VOICES`). On a real phone line, only a Gujarati call has been run so far ([Status](#status-and-known-limitations)).

## The app

A phone-first web app (installable PWA) that also works on a desktop.

- **Welcome:** "Try it now" opens the app with no sign-up. It says plainly what a guest gets (rehearsal calls) and what a free account gets (real calls).
- **Your language:** one tap. The browser's language is chosen for you to start with.
- **New call:** say or type the request, add a name and number. Three example requests are one tap away.
- **Approval:** the questions Kuroko will ask, why it is asking you first, and whether the call is real or a rehearsal. Nothing is called before you say yes.
- **Call screen:** ringing, then the conversation line by line with subtitles in your language, and a hang-up button.
- **Call report:** the answer in your language (read aloud too), which questions were answered, how confident Sarvam Prism is, time on the call, attempts, read-back, language, and a timeline you can tap.
- **Updates:** results, approvals needed and follow-ups, also sent as push notifications.
- **Kuroko:** a 3D mascot you can tap, stroke and spin.
- **Settings:** language, approval and redial preferences, quiet hours, real calls left.
- **Insights** (owner only): accounts, calls each day, languages, features used and real-call cost. Counts only, never what was said.

---

## The four features

Everything in the product serves one of these four features:

| # | Feature | Where it lives |
|---|---|---|
| 1 | **Adaptive conversation and intelligent follow-up.** It plans the goal and the facts it needs, judges every answer, clarifies vague or contradictory ones, and verifies by reading back. | `engine.py`: `run_planning`, `recipient_says`, `_apply`, `compose` |
| 2 | **Persistent task memory and recovery.** State, checkpoints, turns, calls and audit events are stored in the DB. Calls resume without repeating answered questions. | `db.py`, `engine.py`: `transition`, checkpoints, idempotency keys |
| 3 | **Proactive notifications and conditional follow-ups.** A durable job table and a worker process handle these, delivered by Web Push. | `worker.py`, `engine.py`: `run_due_follow_up`, `call_outcome` |
| 4 | **Human-in-the-loop approval.** The backend enforces each approval, binds it to a hash of the exact action, and allows it to be used once. | `engine.py`: `approval_reasons`, `decide_approval`, `place_call` |

---

## Architecture

```mermaid
flowchart TB
    U(["Requester<br/>phone or desktop browser"])

    subgraph PWA["web/ · React PWA (Vite + TS)"]
        UI["Screens<br/>Welcome · Calls · Call screen · Updates · Settings"]
        APIC["api.ts<br/>typed client, platform-neutral"]
        WEBTS["web.ts<br/>mic → 16 kHz WAV · push subscribe"]
        SW["sw.js service worker<br/>app-shell cache · push display"]
    end

    subgraph BE["backend/ · FastAPI (Python)"]
        MAIN["main.py · HTTP API<br/>cookie sessions · per-user authorization"]
        ENG{{"engine.py · task engine<br/>state machine · approval gate · conversation loop"}}
        LLM["llm.py · reasoning adapter<br/>sarvam · mock"]
        SP["sarvam.py · speech + translation adapter"]
        TEL["Rehearsal call<br/>(no phone line set)"]
        VOICE["voice.py · real phone calls<br/>(phone line set)"]
    end

    WK["worker.py · background process<br/>jobs · re-planning · Web Push · retention"]
    DB[("SQLite / PostgreSQL<br/>tasks · turns · calls · approvals<br/>events · jobs · notifications")]

    SAARAS["Sarvam Saaras v4<br/>speech → text"]
    BULBUL["Sarvam Bulbul v3<br/>text → speech"]
    MAYURA["Sarvam Mayura v1<br/>translation"]
    S105["Sarvam 105B<br/>planning · judging · conversation"]
    PRISM["Sarvam Prism<br/>answer confidence"]
    SVA["Sarvam Voice Agents<br/>rings the phone · holds the call"]
    PUSH["Browser push service<br/>(VAPID)"]

    U --> UI
    UI --> APIC
    UI --> WEBTS
    APIC -->|"/api/* · same-origin cookie"| MAIN
    MAIN --> ENG
    ENG --> LLM
    ENG --> TEL
    ENG --> VOICE
    VOICE -->|"POST …/outbounds"| SVA
    VOICE -->|"GET …/attempts · …/transcripts"| SVA
    SVA -.->|"optional push → /api/voice/result"| MAIN
    MAIN --> SP
    ENG <--> DB
    MAIN <--> DB
    WK <--> DB
    WK --> ENG
    LLM -->|"POST /v2/chat/completions"| S105
    SP -->|"POST /speech-to-text"| SAARAS
    SP -->|"POST /text-to-speech"| BULBUL
    SP -->|"POST /translate"| MAYURA
    SP -->|"POST /v2/systemone"| PRISM
    WK -->|"pywebpush"| PUSH
    PUSH --> SW
    SW -->|"notification click → #/task/id"| UI

    classDef client fill:#dbeafe,stroke:#2563eb,color:#111
    classDef host fill:#dcfce7,stroke:#16a34a,color:#111
    classDef store fill:#f5f5f5,stroke:#666,color:#111
    classDef vendor fill:#fef3c7,stroke:#d97706,color:#111
    classDef sim fill:#fde2e4,stroke:#d33,color:#111
    class UI,APIC,WEBTS,SW client
    class MAIN,ENG,LLM,SP,VOICE,WK host
    class DB store
    class SAARAS,BULBUL,MAYURA,S105,PRISM,SVA,PUSH vendor
    class TEL sim
```

<sub>🟦 browser (PWA) · 🟩 this repo's backend processes · ⬜ database · 🟨 external AI, phone and push services · 🟥 simulated, clearly labelled</sub>

| Component | What it does | Code |
|---|---|---|
| **PWA client** | Voice or text task entry, approval actions, live task status, inbox, settings. It holds no secrets and makes no authorization decisions. | `web/src/*.tsx` |
| **API client** | Typed, platform-neutral fetch layer, so it can be reused by the later React Native app | `web/src/api.ts` |
| **Web-only layer** | Records the microphone as 16 kHz WAV, the rate Saaras works best with, registers the service worker, subscribes to push | `web/src/web.ts` |
| **Service worker** | Caches only the app shell, so private `/api` responses are never cached. Shows push notifications and opens the related task. | `web/public/sw.js` |
| **HTTP API** | Auth (scrypt passwords, httpOnly session cookies). Every task route checks that the task belongs to you. Maps `EngineError` to HTTP status codes. | `backend/app/main.py` |
| **Task engine** | All decisions: validated state transitions, planning, contact resolution, the approval gate, the conversation loop, call outcomes, follow-ups, cancel and take-over | `backend/app/engine.py` |
| **Reasoning adapter** | One `ask_json(system, user, schema)` call, backed by Sarvam 105B or a labelled mock. Output is schema-validated, with one repair round and then a loud failure. | `backend/app/llm.py` |
| **Speech adapter** | Saaras, Bulbul and Mayura, a female and a male voice per language, with bounded retries | `backend/app/sarvam.py` |
| **Worker** | A separate process that polls the DB every 5 s. It runs due jobs, re-plans tasks stuck in planning, delivers Web Push and purges expired data. A host that cannot run it gets the same pass from requests ([docs/hosting.md](docs/hosting.md)). | `backend/app/worker.py` |
| **Database** | The single source of truth. Task state never lives only in model context. | `backend/app/db.py` |

### Model proposes, code decides

```mermaid
flowchart LR
    IN["Request / recipient reply"] --> M["Reasoning model<br/>(Sarvam 105B · mock)"]
    M -->|"JSON: Plan / Analysis / Utterance / Summary"| V{"Pydantic schema<br/>validation"}
    V -->|"invalid"| R["one repair round"] --> V
    V -->|"still invalid"| F["ProviderError →<br/>NEEDS_HUMAN_HELP / reply kept"]
    V -->|"valid"| E["engine.py rules<br/>(deterministic)"]
    E --> ST["state transition"]
    E --> AP["approval required?"]
    E --> MV["next move:<br/>ask · clarify · verify · close"]
    E --> JB["schedule job"]
```

The model never transitions state, places a call or grants an approval. It only returns structured proposals, such as a plan, a judgement of each answer (`confirmed`, `estimate`, `uncertain` or `refused`, quoting the recipient's words as evidence) and signals (`stop_requested`, `do_not_call`, `not_convenient`, `commitment_requested`, …). `engine.py` decides what happens next.

---

## A task, step by step

```mermaid
sequenceDiagram
    autonumber
    actor R as Requester (PWA)
    participant API as FastAPI
    participant E as Task engine
    participant M as Reasoning model
    participant DB as Database
    participant C as Rehearsal call
    actor P as Recipient (simulated)

    R->>API: POST /api/stt (voice) → text
    R->>API: POST /api/tasks {request}
    API->>E: begin_planning → PLANNING
    E->>M: Plan schema (goal, required facts, language, risk flags)
    M-->>E: plan
    E->>DB: save goal, required_info, checkpoint
    alt essential detail missing (phone, contact choice, language)
        E-->>R: AWAITING_INPUT + notification
        R->>API: POST /inputs → re-plan
    end
    E->>E: approval_reasons()
    alt approval needed
        E->>DB: Approval{action_hash = sha256(payload)}
        E-->>R: AWAITING_APPROVAL + push
        R->>API: POST /approvals/{id} approve
        E->>E: hash still matches? mark used
    end
    E->>C: place_call (idempotency key) → CALLING
    E->>M: compose "open" in recipient language
    C-->>P: "I'm an AI assistant calling for …, which language?, good time?"
    loop until every fact is resolved
        P->>API: POST /sim/reply (checkpointed before model call)
        API->>E: recipient_says
        E->>M: Analysis schema
        M-->>E: updates + signals
        alt vague / contradictory
            E-->>P: targeted clarification (CLARIFYING, max 2 per fact)
        else gap left
            E-->>P: ask next fact (CALLING)
        end
    end
    E-->>P: read back facts (VERIFYING)
    P->>E: "yes, correct"
    E->>M: Summary in requester language
    E->>DB: COMPLETED or WAITING_FOLLOW_UP (+ follow_up_due job)
    E-->>R: "Result ready" notification
```

This is a rehearsal call. With a phone line set, steps differ from `place_call` on: Kuroko sends its opening line and the open questions to Sarvam Voice Agents, Sarvam's agent holds the call, and Kuroko fetches the result from Sarvam when the call ends (Sarvam can also push it to `POST /api/voice/result/…`). Kuroko then reads the whole transcript once (`review_live_call`), scores it with Prism and finishes the same way. See [docs/real-calls.md](docs/real-calls.md).

---

## Task state machine

Every transition goes through `engine.transition()`, which checks it against the `TRANSITIONS` table and writes an audit `Event`.

```mermaid
stateDiagram-v2
    [*] --> NEW
    NEW --> PLANNING
    PLANNING --> AWAITING_INPUT: details missing
    PLANNING --> AWAITING_APPROVAL: policy requires approval
    PLANNING --> CALLING: no approval needed
    PLANNING --> NEEDS_HUMAN_HELP: infeasible / model down
    AWAITING_INPUT --> PLANNING: requester answers
    AWAITING_APPROVAL --> CALLING: approve (hash matches)
    AWAITING_APPROVAL --> PLANNING: edit
    AWAITING_APPROVAL --> NEEDS_HUMAN_HELP: reject

    state "Active call" as ACTIVE {
        CALLING --> CLARIFYING: vague / contradictory answer
        CLARIFYING --> CALLING: next gap
        CALLING --> VERIFYING: all facts resolved
        CLARIFYING --> VERIFYING
        VERIFYING --> CLARIFYING: read-back corrected
    }

    ACTIVE --> COMPLETED: read-back confirmed
    ACTIVE --> WAITING_FOLLOW_UP: promise / callback time
    ACTIVE --> WAITING_RETRY: no answer, busy, dropped
    ACTIVE --> AWAITING_APPROVAL: recipient asks for a commitment
    ACTIVE --> NEEDS_HUMAN_HELP: stop, opt-out, wrong person, max attempts

    WAITING_RETRY --> CALLING: retry / auto-redial
    WAITING_RETRY --> AWAITING_APPROVAL
    WAITING_FOLLOW_UP --> CALLING: follow-up authorized
    WAITING_FOLLOW_UP --> AWAITING_APPROVAL
    WAITING_FOLLOW_UP --> COMPLETED: dismissed
    NEEDS_HUMAN_HELP --> PLANNING: new details
    NEEDS_HUMAN_HELP --> COMPLETED: marked resolved
    NEEDS_HUMAN_HELP --> FAILED

    COMPLETED --> [*]
    FAILED --> [*]
    CANCELLED --> [*]
```

<sub>Every non-terminal state can also move to `CANCELLED`. `COMPLETED`, `FAILED` and `CANCELLED` are terminal and are purged after `RETENTION_DAYS`.</sub>

---

## Feature 1: the conversation loop

For each recipient reply, `_apply()` runs these rules in this order:

```mermaid
flowchart TD
    A["Recipient reply"] --> CK["Checkpoint raw reply<br/>(pending_turn) + commit"]
    CK --> AN["Model: Analysis<br/>updates + signals"]
    AN --> S1{"Recipient's wishes?"}
    S1 -->|"do_not_call"| OPT["Mark contact opted_out<br/>close → NEEDS_HUMAN_HELP"]
    S1 -->|"stop / wrong person / can't help<br/>/ unsupported language"| END1["Close politely<br/>→ NEEDS_HUMAN_HELP"]
    S1 -->|"not convenient"| CB["Record callback_at<br/>→ WAITING_FOLLOW_UP"]
    S1 -->|"asks for commitment<br/>(pay / book / sign / disclose)"| CM["Close, store pending_commitment<br/>→ AWAITING_APPROVAL"]
    S1 -->|"none"| S2{"Verifying?"}
    S2 -->|"read-back confirmed"| DONE["Close → summary<br/>→ COMPLETED / WAITING_FOLLOW_UP"]
    S2 -->|"correction"| S3
    S2 -->|"no"| S3{"Next gap<br/>(conflicts first)"}
    S3 -->|"unknown fact"| ASK["Ask for it"]
    S3 -->|"uncertain / contradictory"| CL{"clarifications < 2?"}
    CL -->|"yes"| CLR["Targeted clarification"]
    CL -->|"no"| UN["Mark unanswered<br/>(reported honestly)"] --> S3
    S3 -->|"no gaps"| LR{"Anything learned?"}
    LR -->|"yes"| VER["Read back facts → VERIFYING"]
    LR -->|"no"| END2["Thank them → NEEDS_HUMAN_HELP"]
```

Each fact in `required_info` ends up with one of these statuses: `confirmed`, `estimate`, `uncertain`, `refused` or `unanswered`. It also keeps the recipient's exact words as `evidence`. The summary prompt has to keep these statuses separate, and it states that the call was simulated.

---

## Feature 2: memory, recovery and duplicate prevention

```mermaid
erDiagram
    USER ||--o{ SESSION : "logs in"
    USER ||--o{ CONTACT : saves
    USER ||--o{ TASK : owns
    USER ||--o{ NOTIFICATION : receives
    USER ||--o{ PUSH_SUBSCRIPTION : registers
    CONTACT |o--o{ TASK : "called in"
    TASK ||--o{ CALL_ATTEMPT : has
    TASK ||--o{ TURN : has
    TASK ||--o{ APPROVAL : has
    TASK ||--o{ EVENT : "audit trail"
    TASK ||--o{ JOB : schedules

    USER {
        string language "requester language"
        bool approve_every_call
        bool allow_auto_redial
        int quiet_start_hour
        int quiet_end_hour
    }
    CONTACT {
        string phone "+91XXXXXXXXXX"
        string language "remembered"
        bool opted_out
    }
    TASK {
        int version "optimistic lock"
        string state
        string goal
        json required_info "facts + status + evidence"
        string contact_status "missing|unconfirmed|ambiguous|confirmed"
        json risk_flags
        string pending_commitment
        json checkpoint "call_id, last_asked, pending_turn"
        datetime follow_up_at
        bool follow_up_authorized
    }
    CALL_ATTEMPT {
        string idempotency_key UK
        string mode "simulated"
        string status
        string approval_id
    }
    TURN {
        string speaker "agent|recipient"
        string intent "open|ask|clarify|verify|close"
        string idempotency_key UK
    }
    APPROVAL {
        string action_hash "sha256 of action"
        string status "pending|approved|rejected|superseded|used"
        string decided_by
    }
    JOB {
        string kind "follow_up_due|redial"
        datetime run_at
        string dedupe_key UK
        string status
    }
```

| Risk | Safeguard |
|---|---|
| The model fails mid-reply | The raw reply is saved as a turn and checkpointed (`pending_turn`) **before** the model call. Resending with the same idempotency key resumes processing. |
| A duplicate request or double-click | `CallAttempt.idempotency_key` and `Turn.idempotency_key` are unique. A repeated key returns the existing record. |
| Two calls at once | `place_call` refuses if any call on the task is `in_progress` |
| Concurrent writers | The `Task.version` column is used for optimistic locking, so a stale write fails instead of overwriting newer data |
| A call drops mid-way | Answered facts stay resolved. The next call opens with a `resume` move and asks only about the remaining gaps. |
| The API dies during planning | The worker re-runs planning for tasks stuck in `PLANNING` for over 5 minutes |
| Too much stored data | No audio is stored, and TTS is generated on demand. Terminal tasks and old notifications are purged after `RETENTION_DAYS`. You can delete any task. |

---

## Feature 3: notifications and conditional follow-ups

```mermaid
flowchart LR
    subgraph API["API process"]
        EV["engine.notify()"] --> N[("notifications<br/>pushed = false")]
        SCH["_schedule()<br/>dedupe_key"] --> J[("jobs<br/>pending")]
    end
    subgraph W["worker.py · every 5 s"]
        CL["claim_due_jobs<br/>atomic pending → running"]
        RD{"kind"}
        FU["run_due_follow_up"]
        RE["redial"]
        PU["push_notifications"]
    end
    J --> CL --> RD
    RD -->|"follow_up_due"| FU
    RD -->|"redial"| RE
    FU -->|"pre-authorized, no approval reasons,<br/>not quiet hours"| CALL["request_call(kind=follow_up)"]
    FU -->|"otherwise"| ASKU["notify: 'Should the agent call again?'"]
    RE -->|"quiet hours"| DEF["defer 30 min"]
    RE -->|"still WAITING_RETRY"| CALL2["request_call(kind=redial)"]
    N --> PU -->|"VAPID Web Push"| SWK["service worker → OS notification"]
```

- **Events that notify you:** input needed, approval needed, call failed or dropped, result ready, call ended, follow-up due, and scheduled action failed.
- **Promises become jobs.** If the recipient says "I'll deliver by 5 PM", that becomes `follow_up_at` plus a `follow_up_due` job. When it's due, the worker either asks you whether to call again, or calls only if you pre-authorized it and no approval rule applies.
- **Bounded redials.** The agent gives up after `MAX_CALL_ATTEMPTS` consecutive failures. Backoff comes from `REDIAL_BACKOFF_SECONDS`. Auto-redial runs only if you turn it on **and** turn off approve-every-call.
- **Crash safety.** A job is marked `done` *before* it acts, so a worker crash can't redial twice. Retryable provider errors are retried up to 3 times. After that you get a "needs help" notification.

---

## Feature 4: the approval gate

```mermaid
flowchart TD
    RC["request_call(kind)"] --> AR{"approval_reasons()"}
    AR -->|"none"| PC
    AR -->|"any reason"| NEW["Approval{payload, action_hash, reasons}<br/>older pending ones → superseded"]
    NEW --> WAIT["AWAITING_APPROVAL + push"]
    WAIT --> D{"Requester decides"}
    D -->|"reject"| REJ["NEEDS_HUMAN_HELP<br/>nothing sent"]
    D -->|"edit"| ED["note / new contact → re-plan<br/>kind=edited ⇒ fresh approval"]
    D -->|"approve"| H{"hash == sha256(current payload)?"}
    H -->|"no"| SUP["superseded → review new proposal"]
    H -->|"yes"| PC["place_call: re-checks everything"]
    PC --> G1{"idempotent? one active call?<br/>valid phone? not opted out?<br/>under max attempts?<br/>approval approved + hash + unused?"}
    G1 -->|"pass"| USE["approval → used · CALLING"]
    G1 -->|"fail"| X["EngineError 403/409/422"]
```

Approval is required when any of these is true:

- you approve every call (a setting)
- the number isn't in your saved contacts
- more than one saved contact matches
- a risk flag is set (`financial`, `booking_change`, `contractual`, `sensitive_personal_info`)
- the recipient asked for a commitment mid-call
- the follow-up isn't pre-authorized
- an auto-redial is due while redial is off
- you edited the plan

An approval covers the exact action: the phone number, goal, language, the questions to ask and the commitments. If any of these changes, the hash changes and a new approval is needed. You can also **cancel** a task or **take over** manually at any time. Either one hangs up an active call, cancels its jobs and supersedes pending approvals.

---

## How Kuroko uses the Sarvam APIs

Checked against [docs.sarvam.ai](https://docs.sarvam.ai) in December 2026. All calls go to `https://api.sarvam.ai` with one `api-subscription-key`.

| Call | Details |
|---|---|
| `POST /speech-to-text` | `saaras:v4`, `mode=transcribe`, language set from the call. Clips up to 30 s, as WAV. |
| `POST /v2/chat/completions` | `response_format: json_schema` with `strict: true`, built from the Pydantic models in `engine.py`. Planning runs with `reasoning_effort: medium` and judging with `low`. Everything spoken uses `sarvam-105b-conversations`, which doesn't reason. |
| `POST /text-to-speech` | `bulbul:v3`, using Sarvam's recommended speaker for each language. Kuroko's text is written to match the voice's grammatical gender. |
| `POST /translate` | `mayura:v1`, source language detected automatically, into English |

- **Why `bulbul:v3` and not `v4-flash`:** Sarvam publishes a recommended voice of each gender for all 11 languages on v3. Kuroko needs that, because its grammar has to match the voice.
- **Failures are explained.** A rejected key, no credits left, a rate limit and a timeout each give a clear message in the app. Only errors that a retry can fix are retried.
- **Nothing is faked.** If the key is missing, the API returns 503 with the reason. The offline `LLM_MODE=mock` tags every line it writes as practice output.

---

## Repository layout

```
backend/                 FastAPI + SQLAlchemy (Python venv in backend/.venv)
  app/main.py            HTTP API: auth, guest sessions, tasks, approvals, rehearsal calls, real-call results, subtitles, speech, notifications, push
  app/engine.py          task engine: state machine, planning, approval gate, conversation loop, follow-ups
  app/db.py              models: users, contacts, tasks, calls, turns, approvals, events, jobs, notifications, usage events
  app/insights.py        the owner's numbers: accounts, calls, cost, languages, features used (counts only)
  app/worker.py          durable worker: follow-ups, redials, re-planning, Web Push, retention purge
  app/llm.py             Sarvam 105B client, strict schemas, MockLLM, health check
  app/sarvam.py          Saaras STT, Bulbul TTS, Mayura translation, languages, voices
  app/voice.py           real phone calls: Sarvam Voice Agents request, fetching the result, the signed result address
  app/check.py           live check of every Sarvam model (python -m app.check)
  app/config.py          settings from .env (server-side only)
  tests/                 150 tests: engine, real calls, who may ring a real phone, insights, Sarvam adapters, 105B routing and schemas, API auth, voices
web/                     Vite + React + TypeScript PWA
  src/api.ts             platform-neutral client + types (reused by React Native later)
  src/web.ts             web-only: recorder, service worker, push
  src/App.tsx            welcome ("Try it now" without sign-up), language choice, updates
  src/Home.tsx           voice/text task entry, task list
  src/TaskView.tsx       plan, approval, call report (answers confirmed, confidence, time, attempts, read-back, language, call timeline), facts, conversation
  src/Call.tsx           phone-style call screen: ringing, live transcript, subtitles, hang-up
  src/Mascot.tsx         the 3D Kuroko mascot
  src/ui.tsx             shared pieces: logo, language picker, voice button, the opening curtain, petals
  src/styles.css         the whole look: stage colours, kabuki curtain, kanji marks, seal, motion
  src/Settings.tsx       language, approval and redial preferences, quiet hours, real calls left, guest sign-up, service status
  src/Insights.tsx       owner only: accounts, calls each day, funnel, languages, features used, real-call cost
  public/sw.js           service worker; public/manifest.webmanifest
docs/real-calls.md       connecting a real phone line (Sarvam Voice Agents)
docs/hosting.md          putting it on a public link (Vercel and Neon)
```

---

## Configuration

Copy `.env.example` to `.env` in the project root and fill it in. **Never commit `.env`.** All secrets stay on the backend.

| Variable | Purpose |
|---|---|
| `SARVAM_API_KEY` | One key for Saaras, Bulbul, Mayura, Sarvam 105B and Sarvam Prism. Create it on [Indus](https://indus.sarvam.ai). |
| `LLM_MODE` | `sarvam` (real models) · `mock` (labelled, offline, no key needed) |
| `LLM_TIMEOUT` | Seconds allowed for each Sarvam 105B request (default 90) |
| `DATABASE_URL` | `sqlite:///./agent.db` (dev) or a PostgreSQL address (`postgresql://…`) |
| `SYNC_PLANNING`, `JOBS_ON_REQUEST`, `CRON_SECRET` | Only for a host with no always-on worker. See [docs/hosting.md](docs/hosting.md) |
| `COOKIE_SECURE`, `SESSION_DAYS` | Set `COOKIE_SECURE=true` when serving over HTTPS |
| `RETENTION_DAYS` | Purge terminal tasks and old notifications after this many days |
| `MAX_CALL_ATTEMPTS`, `REDIAL_BACKOFF_SECONDS` | Bounded redials, e.g. `3` and `120,600` |
| `VAPID_PUBLIC_KEY`, `VAPID_PRIVATE_KEY`, `VAPID_SUBJECT` | Web Push. Generate them with `python -m app.worker --gen-vapid`. |
| `SARVAM_VOICE_*`, `PUBLIC_BASE_URL` | Real phone calls through Sarvam Voice Agents. Leave them empty for rehearsal calls. Every value is explained in [docs/real-calls.md](docs/real-calls.md). |
| `REAL_CALLS_PER_USER`, `REAL_CALLS_PER_DAY` | How many tasks of one account may ring a real phone (default `3`), and how many for everyone together in 24 hours (default `20`). Guests always rehearse. |
| `OWNER_EMAILS` | Your sign-in email(s), comma-separated. The owner has no real-call limit and sees the Insights page. Sign-up does not verify an email yet, so create this account before you share the app. |
| `VOICE_RATE_PER_MINUTE` | Rupees a minute, used only for the cost estimate on the Insights page (default `3.9`). |

---

## Setup

About five minutes. You need:

- **Python 3.11 or newer** (developed on 3.12) and **Node.js 18 or newer** (developed on 22)
- **A Sarvam API key**, created on [Indus](https://indus.sarvam.ai). One key covers Saaras, Bulbul, Mayura, Sarvam 105B and Sarvam Prism. No key yet? Step 2 has an offline mode.

Commands are shown for Windows PowerShell first, then macOS/Linux.

**1. Get the code and install both halves**

```powershell
git clone https://github.com/zeel-sukhadia/Kuroko.git
cd Kuroko
copy .env.example .env
cd backend
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
cd ..\web
npm install
cd ..
```

```bash
git clone https://github.com/zeel-sukhadia/Kuroko.git
cd Kuroko
cp .env.example .env
cd backend
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cd ../web
npm install
cd ..
```

**2. Add your key**

Open `.env` (in the project root) and set `SARVAM_API_KEY=` to your key. Nothing else is required: the database is a local SQLite file that creates itself.

No key yet? Set `LLM_MODE=mock` in `.env` instead. You can click through the whole flow offline, with canned replies and no voice.

**3. Check the key (optional, spends a few credits)**

```powershell
cd backend; .venv\Scripts\python -m app.check
```

```bash
cd backend && .venv/bin/python -m app.check
```

It calls every Sarvam model once and prints the result for each.

**4. Start it: three terminals, each from the project root**

```powershell
cd backend; .venv\Scripts\uvicorn app.main:app --port 8000     # 1: the API
cd backend; .venv\Scripts\python -m app.worker                 # 2: follow-ups, redials, push notifications
cd web; npm run dev                                             # 3: the app
```

```bash
cd backend && .venv/bin/uvicorn app.main:app --port 8000       # 1: the API
cd backend && .venv/bin/python -m app.worker                   # 2: follow-ups, redials, push notifications
cd web && npm run dev                                          # 3: the app
```

**5. Open it**

Go to <http://localhost:5173>, tap **Try it now**, pick your language, and follow [Try a call](#try-a-call-rehearsal). Calls are rehearsals until a phone line is connected.

**Optional extras**

- **Real phone calls:** follow [docs/real-calls.md](docs/real-calls.md) (Sarvam Voice Agents, a rented number, six more values in `.env`).
- **The Insights page:** put your sign-in email in `OWNER_EMAILS`, then create an account with that email.
- **Push notifications:** generate keys with `python -m app.worker --gen-vapid` and put them in `.env`.
- Every setting is listed under [Configuration](#configuration).

On a phone, the microphone and Web Push need HTTPS. Use `npm run build && npm run preview` behind an HTTPS tunnel, and set `COOKIE_SECURE=true`. On iOS, Web Push works only for an installed PWA (iOS 16.4+).

---

## Testing

```powershell
cd backend; .venv\Scripts\python -m pytest -q     # 150 tests, offline (HTTP and models mocked)
```

These cover:

- state transitions and illegal moves
- planning and missing inputs
- contact ambiguity
- approval binding, rejection, editing and single use
- vague answers leading to clarification, plus the clarification cap
- contradictions
- read-back verification
- drop-and-resume without re-asking
- idempotent replies and calls
- bounded redials
- follow-up scheduling, dismissal and quiet hours
- opt-out, stop and commitment requests
- cancel and take-over
- per-user authorization
- real calls: the request sent to Sarvam, fetching the result, the signed result address, reading a transcript, no answer, timeouts, cancel
- Sarvam request formats, error messages, retries and strict schemas

---

## Try a call (rehearsal)

1. Tap **Try it now** (no sign-up), choose your language (e.g. Gujarati), and keep "Ask me before every call" on.
2. Speak or type: *"Call the conductor on +91 98765 43210 and ask when bus 21G reaches Guindy."* You never pick the other person's language: Kuroko starts with its best guess and switches to whatever language they answer in.
3. Choose **I'll answer**, then tap **Call now**. The reasons shown are your setting and the new number. The call rings, connects, and Kuroko opens in Tamil, introducing itself as an AI assistant.
4. As the conductor, reply *"பஸ் பக்கத்துல இருக்கு"* ("the bus is nearby"). The agent asks a targeted follow-up about the number of minutes. Reply *"சுமார் 15 நிமிஷம்"* ("about 15 minutes"). It reads that back; confirm it. You get the result in Gujarati, marked as an **estimate**.
5. To test recovery, tap the red **End call** button mid-conversation, then **Call again**. The new call resumes without repeating answered questions.
6. Other paths to try: *"I'll confirm by 5 PM"* schedules a follow-up, *"don't call me again"* marks the contact as opted out, and asking the agent to pay pauses the call for your approval.

For a hands-free recording, choose **AI stand-in** before you tap **Call now**. Sarvam 105B plays the recipient and speaks with a second Bulbul voice, with subtitles in your language under each line. Kuroko's side is still the real engine.

---

## Status and known limitations

- **Real calls:** built on Sarvam Voice Agents and tested with mocked HTTP and a local stand-in for Sarvam's phone service. One call placed by Kuroko to a real phone has been run end to end (in Gujarati: placed, answered, transcript fetched, report written); other languages, no-answer and failed calls have not been run on the real line yet. On a real call the conversation is not shown live, the screen learns that the call ended up to a minute after the hang-up, line times on the timeline are estimated, and a ringing call cannot be hung up from the app. See [docs/real-calls.md](docs/real-calls.md).
- **Live link:** [kuroko-orcin.vercel.app](https://kuroko-orcin.vercel.app), hosted on Vercel with a Neon PostgreSQL database ([how it is hosted](docs/hosting.md)). Rehearsal calls have been run end to end on it. On this host redials and follow-ups run only while the app is open, and push notifications are off.
- **Demo video:** not published yet.
- **Live Sarvam run:** rehearsal calls have been run end to end with a real key, and the automated tests mock HTTP. Speed and credit use have not been measured, and not every language has been run by hand. `python -m app.check` checks your key against every model.
- **Sign-up:** an email address is not verified yet.
- **Phone numbers:** only Indian numbers (10 digits, normalized to `+91…`).
- **PostgreSQL:** the test suite passes on PostgreSQL 16 and a full rehearsal call has been run on it, on a local server. The live link runs on a hosted PostgreSQL (Neon).
- **Native app:** not started. React Native comes after the web version is stable.

---

## What's next

Planned, not built yet:

- **Kuroko on WhatsApp:** ask for a call by text or voice note, approve it and get the answer, all in a WhatsApp chat. No new app to install: it would work in the chat app most people in India already use.
