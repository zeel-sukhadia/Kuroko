# Kuroko on WhatsApp

Ask for a call in a WhatsApp chat, approve it there, and get the answer there. The website is only needed once, to
connect the number. It uses Meta's own WhatsApp Cloud API with the free test number Meta gives every new app.

**Status:** built and tested against a local stand-in for Meta and the phone line. It has not yet run with a real
Meta app, on Vercel, or with a real call. [Test it for real](#5-test-it-for-real) lists what to check, in order.

## Set it up

You need Kuroko hosted ([hosting.md](hosting.md)) with real calls working ([real-calls.md](real-calls.md)). Keys go
only into Vercel's settings or your local `.env`, never into the repository or a chat.

### 1. Create the Meta app

1. Register at [developers.facebook.com](https://developers.facebook.com) with a Facebook account.
2. **My Apps → Create App**. Give it a name and an email.
3. Choose **Connect with customers through WhatsApp**, then pick or create a business portfolio, and create the app.
4. Click **Start using the API**. This opens **API Setup**.

### 2. Get the values

| Setting | Where it is |
|---|---|
| `WHATSAPP_NUMBER` | API Setup, **From**: the test number, as `+1 555 …` |
| `WHATSAPP_PHONE_NUMBER_ID` | API Setup, just under that number. It is an id, not the phone number |
| `WHATSAPP_TOKEN` | API Setup, **Generate access token**. It expires quickly; see below for a longer one |
| `WHATSAPP_APP_SECRET` | **App settings → Basic → App secret → Show** |
| `WHATSAPP_VERIFY_TOKEN` | Any long text you make up |
| `PUBLIC_BASE_URL` | `https://YOUR-APP.vercel.app`, with no `/` at the end |

On the same page, under **To**, add each phone that will use Kuroko and confirm it with the code Meta sends. The test
number only talks to phones on this list (5 at most).

**A token that lasts:** Business Settings → **System users** → Add → **Assign assets** (the app and the WhatsApp
account, full control) → **Generate token**, with `whatsapp_business_messaging` and `whatsapp_business_management`.
Do this before demo day: when the token expires, Kuroko stops answering.

### 3. Put them in Vercel, then deploy

Add all six under **Environment Variables** and mark the token and the secret as sensitive. Deploy the code that has
WhatsApp in it. Also add the demo accounts to `OWNER_EMAILS`: everyone else gets 3 real calls.

WhatsApp stays switched off until all six are set.

### 4. Tell Meta where Kuroko is

Only after step 3 is live, because Meta checks the address the moment you save it.

1. In the app, open **Use cases → Customize → Configuration**.
2. **Callback URL:** `https://YOUR-APP.vercel.app/api/whatsapp/webhook`
3. **Verify token:** the same text as `WHATSAPP_VERIFY_TOKEN`. Save.
4. In the list of fields that appears, subscribe to **messages**.

**The every-minute check.** Sarvam tells Kuroko when a call ends. In case that gets lost, have a free scheduler (for
example cron-job.org) call `https://YOUR-APP.vercel.app/api/cron/tick` every minute, with the header
`Authorization: Bearer YOUR_CRON_SECRET`. It also retries a call whose transcript could not be read, and makes
follow-ups and redials run on time. Turn it on only for testing and demo days: it keeps the Neon database awake,
which uses up its free hours.

### 5. Test it for real

1. Open Kuroko, tap **Continue on WhatsApp**, then **Open WhatsApp**, and send the message. The card should change to
   "Connected" and Kuroko should reply.
2. Send a request. The plan should arrive even when it takes a while. If it only arrives about six minutes later,
   Vercel is stopping work when Meta stops waiting.
3. Ask Kuroko to call your own phone, reply YES, and close the website. The answer should arrive in the chat.
4. Look in Vercel's logs for `/api/voice/result`. If it is there, Sarvam's push works. If not, the every-minute
   check brought the answer.

## What it does with a message

| You send | Kuroko does |
|---|---|
| A request | Plans the call and shows who it will ring and what it will ask |
| YES, haan, હા, 👍 … | Places the call that was just shown. If two calls are waiting, it asks which one |
| NO, or CANCEL | Drops it |
| Anything else while a plan is waiting | Changes the plan and asks again |
| Anything else while it needs a detail | Takes it as the answer |

- Only tasks started on WhatsApp are reported there. Calls made on the website stay on the website.
- WhatsApp never gets a rehearsal call. With no real calls left, Kuroko says so.
- Fixed phrases are in English; plans, questions and results are in the account's language.
- Voice notes and shared contact cards are not read yet.
- The text of a message is erased once it has been dealt with. The request itself is kept with its task.
- WhatsApp allows free-form messages only within 24 hours of the person's last message. A later follow-up may not
  arrive in the chat; it is always under **Updates** on the website.

## If something goes wrong

Vercel → Logs names the reason for every message that could not be sent.

| What you see | What to do |
|---|---|
| The WhatsApp card is missing | One of the six settings is missing, or you have not redeployed |
| Meta refuses the callback URL | The new code is not live yet, or the two verify texts differ |
| Messages never reach Kuroko (nothing in Vercel's logs) | Check that **messages** is subscribed. If it is, Meta may be holding back real messages because the app is unpublished: look for a notice on the Configuration page. Publishing asks for a privacy policy address |
| The webhook answers 404 | `WHATSAPP_APP_SECRET` is not this app's secret |
| Error 190 | The token has expired. Make a new one and redeploy |
| Error 131030 | That phone is not on the test number's list (step 2) |
| Error 131047 | More than 24 hours since their last message |

## Using a number of your own later

Add it under API Setup, change `WHATSAPP_NUMBER` and `WHATSAPP_PHONE_NUMBER_ID`, and redeploy. No code changes. It
must not be in use in the WhatsApp app, and Meta then charges by its own price list and may ask for business
verification.

## Code

| Part | Where |
|---|---|
| Linking, reading messages, wording, sending | `backend/app/whatsapp.py` |
| Webhook and link addresses | `backend/app/main.py`: `/api/whatsapp…` |
| Queuing an update for WhatsApp | `backend/app/engine.py`: `notify` |
| Catching up after a cut-off request | `backend/app/worker.py`: `tick` → `whatsapp.catch_up` |
| The card on the website | `web/src/WhatsApp.tsx` |
| Tests | `backend/tests/test_whatsapp.py` |
