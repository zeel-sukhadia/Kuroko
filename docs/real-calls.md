# Real phone calls with Sarvam Voice Agents

Without a phone line, every Kuroko call is a rehearsal inside the app. This page connects a real line, so an approved call rings a real phone.

**Status:** this path is built and tested against a local stand-in for Sarvam's phone service, and fetching a result has been checked against Sarvam's real service with a dashboard test call. One call placed by Kuroko to a real phone number has been run end to end, in Gujarati (27 December 2026): the phone rang, the call was answered, Kuroko fetched the transcript and wrote the report. Other languages, and calls that are not answered or fail, have not been run on the real line yet.

## How a real call works

1. You approve the call in Kuroko, exactly as before.
2. Kuroko writes its opening line in the other person's language and sends the call to Sarvam Voice Agents with the questions to ask.
3. Sarvam's voice agent rings the phone and holds the conversation.
4. While the call is out, Kuroko asks Sarvam every few seconds whether it has ended, and fetches the result (answered or not, duration, transcript). The worker does the same when nobody has the app open. If the backend has a public address, Sarvam also pushes the result there the moment the call ends.
5. Kuroko reads the transcript with Sarvam 105B, scores each answer with Sarvam Prism, and writes the same report as a rehearsal: answers, confidence, asked-again moments, read-back, summary in your language.

No answer, busy and failed calls cost nothing and follow the usual retry rules.

## Set it up

### 1. Phone number (your steps, in the Voice Agents dashboard)

1. Sign in at <https://indus.sarvam.ai/samvaad>.
2. Go to **Deploy → Phone Numbers → Add Connection → Rent from Sarvam**.
3. Choose Individual or Corporate, enter your email and complete the KYC.
4. After approval, buy one number. It appears under a connection named **Sarvam Vobiz**.

### 2. The agent

Create one agent (for example "Kuroko caller"). Every Kuroko call uses this one agent; the details of each call arrive as variables.

**Input variables** (Variables tab, all text):

| Name | What Kuroko sends |
|---|---|
| `requester_name` | Who the call is for |
| `contact_name` | Who is being called |
| `call_language` | The language to speak, for example `Hindi` |
| `goal` | Why Kuroko is calling, in one sentence |
| `context` | Background the agent may use if asked |
| `questions` | The numbered questions to ask |
| `already_known` | Answers from an earlier call, not to be asked again |
| `allowed_commitments` | Things you approved the agent to agree to, or `none` |
| `call_kind` | `first call` or `callback` |

**Output variable** (optional but recommended): `spoken_language`, type Enum with the values `English, Hindi, Gujarati, Tamil, Telugu, Kannada, Malayalam, Marathi, Bengali, Punjabi, Odia`. Extraction prompt: *The language the person who was called mostly spoke.* Kuroko uses it for the report and remembers it for that contact.

**Greeting:** `Hello, I am an AI assistant calling on behalf of {{requester_name}}. Is this a good time to talk?` Kuroko replaces this on every call with its own opening line in the right language; this one is only a fallback.

**Instructions** (insert each `{{name}}` as a variable chip):

```text
# Who you are
You are Kuroko, an AI phone assistant. You are calling {{contact_name}} on behalf of {{requester_name}}.
You are an AI and you say so. Never pretend to be a person.

# Why you are calling
{{goal}}
Background you may use if they ask: {{context}}
This is a {{call_kind}}. Already known, do not ask again: {{already_known}}

# What to find out
Ask these one at a time, in this order:
{{questions}}

# How to talk
- Speak {{call_language}}. If they answer in another language, switch to it.
- Your first line has already been said. If they say it is a bad time, ask when to call back, thank them and end the call.
- Ask one short question at a time and wait for the answer.
- If an answer is vague ("soon", "nearby", "should be fine"), ask for a specific answer: a time, a number, a yes or a no. Do not ask the same thing more than twice.
- If an answer makes a later question pointless (nothing is available, so there is nothing to book), skip that question.
- When you have the answers, read them back in one sentence and ask if that is right. Correct anything they change.
- Then thank them and end the call.

# Limits
- Never agree to pay, book, cancel, sign or share personal details, unless it is listed here: {{allowed_commitments}}. For anything else, say you must check with {{requester_name}} first.
- Share only what is needed for the questions.
- If they ask you to stop, or not to call again, apologise, confirm you will not, and end the call.
- If they are the wrong person or cannot help, thank them and end the call.
```

**Settings:** allow all 11 languages, turn on **Switch language during call**, and set a short **Max call length** (for example 5 minutes) so a call cannot run on. Under **In call actions**, keep **Nudge quiet callers** (after about 5 seconds) and **Hang up after unanswered nudges** on: a call where nobody speaks then ends by itself within seconds, which matters because a connected call is charged by the started minute.

Test it in the dashboard's test panel (no phone number needed), then **commit** the version and note its number.

### 3. Kuroko's settings

Add these to `.env` (or your host's environment settings). Never commit them.

| Variable | Where it comes from |
|---|---|
| `SARVAM_VOICE_API_KEY` | Voice Agents dashboard: **Settings → API Key**. If left empty, `SARVAM_API_KEY` is used |
| `SARVAM_VOICE_ORG_ID`, `SARVAM_VOICE_WORKSPACE_ID` | The dashboard URL, or **Settings** |
| `SARVAM_VOICE_APP_ID` | The agent's id |
| `SARVAM_VOICE_APP_VERSION` | The committed version number of the agent |
| `SARVAM_VOICE_CONNECTION_ID` | The phone connection's id (**Deploy → Phone Numbers**) |
| `SARVAM_VOICE_NUMBER` | Your rented number, written as `+91…` |
| `PUBLIC_BASE_URL` | Optional. The public address of Kuroko's backend, for example `https://your-app.example`. With it, Sarvam also pushes each result there. Without it, Kuroko fetches results itself, which works from a laptop |
| `VOICE_WEBHOOK_SECRET` | Optional. Any long random text; it signs the result address. Defaults to the API key |
| `VOICE_RESULT_TIMEOUT_MINUTES` | Optional. How long to wait for a result before giving up (default 30) |
| `TELEPHONY_MODE` | Optional. Set to `simulated` to force rehearsals even when everything above is set |

A real phone rings only when the key, the five ids and the number are all set. Until then Kuroko stays in rehearsal mode. Settings → About Kuroko shows which mode is on.

The dashboard fills in every id for you: open **Deploy with code → Instant outbound**, pick the agent, version, connection and number, and read them from the example request.

### 4. Who may ring a real phone

A real call costs money, so not everyone gets one.

| Who | What they get |
|---|---|
| A guest ("Try it now") | Rehearsals only. Settings offers to create an account, and the guest keeps their calls |
| A signed-up account | `REAL_CALLS_PER_USER` tasks that ring a real phone (default 3), then rehearsals |
| Everyone together | At most `REAL_CALLS_PER_DAY` real-call tasks in 24 hours (default 20), then rehearsals until the day has passed |
| You (`OWNER_EMAILS`) | No limit, and the Insights page |

A task counts once, however often it calls the same person back, and a request Sarvam turns down counts for nothing. A task stays on the line its first call used. The approval card says before every call whether a real phone will ring, and if not, why.

Sign-up does not verify an email yet. Whoever registers an address listed in `OWNER_EMAILS` first is the owner, so create that account before you share the app. One person can also sign up several times; the daily cap is what bounds the cost.

The agent's own settings bound each call too (step 2): the max call length, and hanging up when nobody speaks.

### 5. Insights

The owner sees an Insights tab: accounts and guests, tasks, real and rehearsal calls each day, the steps from opening the app to an answer, languages, which features are used, how calls ended, real minutes and their estimated cost (`VOICE_RATE_PER_MINUTE`), and a row per person. It is built from usage events, which hold the kind of action and small labels such as a language or a call status. They never hold what was said or which number was called, and they outlive the 30-day retention of tasks.

### 6. First call

Call your own phone first. Numbers on the Do Not Disturb registry may be refused by the phone provider; Kuroko shows the reason it is given.

## What is different from a rehearsal

- The conversation is not shown live. The transcript and report appear when the call ends.
- A fetched transcript is in the language that was spoken; a pushed one is in English. Kuroko labels it and adds subtitles in your language.
- The report is read from the transcript after the call. Besides the answers to your questions it keeps what the person did or said beyond them ("They booked 6:30 PM tomorrow, token number 12") and puts that in the summary. "Asked again" is counted from which question each line asked, and a change of language is marked on the line where it happened.
- Sarvam sends no time for each line, so the positions on the call timeline are estimated from how much was said. The total call time is exact.
- A ringing call cannot be hung up from the app. Cancelling the task stops Kuroko from using the result; the agent's max call length ends the call itself.
- During the call, asking again after a vague answer is done by Sarvam's agent from the instructions above, not by Kuroko's own engine. Kuroko's Prism scoring still runs on the finished call.

## Code

| Part | Where |
|---|---|
| Request to Sarvam, fetching a result, the signed result address | `backend/app/voice.py`: `place`, `fetch_result` |
| Placing the call, getting the result, reading the transcript | `backend/app/engine.py`: `_dial`, `settle_live_call`, `live_result`, `review_live_call` |
| The address Sarvam can push to | `backend/app/main.py`: `POST /api/voice/result/{call_id}/{signature}` |
| Who may ring a real phone, usage events | `backend/app/engine.py`: `real_call_allowance`, `call_line`, `track` |
| The owner's numbers | `backend/app/insights.py`, `GET /api/owner/insights` |
| Tests | `backend/tests/test_live_calls.py`, `backend/tests/test_access.py` |
