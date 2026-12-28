# Hosting Kuroko: Vercel and Neon

This puts Kuroko on a public link: the app and its API on [Vercel](https://vercel.com), the database on
[Neon](https://neon.com) (PostgreSQL). Both have a free plan that is enough to start.

**What has been checked.** The whole test suite (150 tests) passes on PostgreSQL 16. Kuroko has been deployed
this way at [kuroko-orcin.vercel.app](https://kuroko-orcin.vercel.app): the first deploy built without changes, and rehearsal
calls run end to end there (guest sign-in, plan, approval, call, report, audio) on a Neon database. A real phone
call from the hosted link, the daily scheduled request and a failed build have not been tried yet;
[If something goes wrong](#if-something-goes-wrong) covers the likely problems.

## What is different on a hosted link

Vercel runs the API only while a request is being answered. There is no always-on worker process, so:

| On your computer | On Vercel |
|---|---|
| Planning a call runs in the background | Runs inside the request (`SYNC_PLANNING`). Creating a task takes a few seconds longer to answer |
| The worker runs redials, follow-ups and call checks every 5 seconds | They run when their owner's app is open and asks for updates, which it does every 15 seconds (`JOBS_ON_REQUEST`) |
| The worker sends push notifications within seconds | Sent once a day by the scheduled request, so treat push as off. The **Updates** tab in the app still shows everything |
| Old finished tasks are purged hourly | Purged once a day by the scheduled request |
| A real call's result is fetched every 5 seconds | Fetched while the task is open on screen, and again whenever it is reopened |
| SQLite file | Neon PostgreSQL |

Want redials, follow-ups and push to work with the app closed? Call `/api/cron/tick` every minute, either with
a paid Vercel plan (minute-level schedules) or from any scheduler that can send the `Authorization` header in
step 3. The address runs one full pass of the worker.

## Before you start

- The code you want to host is merged into `main` on GitHub. Vercel deploys `main`.
- Your Sarvam API key, and for real calls the seven `SARVAM_VOICE_*` values from your local `.env`
  ([what each one is](real-calls.md)).
- Keys go only into Vercel's settings page. Never put them in the repository, a chat or a screenshot.

## 1. Create the database (Neon)

1. Sign up at [neon.com](https://neon.com) and click **New Project**.
2. Give it a name (for example `kuroko`), choose the **region** closest to your users, and click **Create project**.
3. Click **Connect**. Leave **Connection pooling** on: the host name then contains `-pooler`.
4. Copy the connection string. It looks like
   `postgresql://USER:PASSWORD@ep-xxxx-pooler.REGION.aws.neon.tech/neondb?sslmode=require&channel_binding=require`.
   You paste it into Vercel in step 3, exactly as it is. Kuroko creates its tables by itself on first start.

Free plan, at the time of writing: 1 GB of storage and 100 compute-hours a month per project. The database
sleeps after 5 minutes without use and wakes in under a second on the next request.

## 2. Create the project (Vercel)

1. Sign up at [vercel.com](https://vercel.com) with your GitHub account.
2. **Add New → Project**, and import the `Kuroko` repository.
3. **Root Directory:** leave it at the repository root (not `backend`, not `web`).
4. **Framework Preset:** choose **Services**. The repository's `vercel.json` describes two services: `backend`
   (FastAPI, served under `/api`) and `web` (the app).
5. Do not deploy yet: add the settings in step 3 first.

## 3. Add the settings (Vercel → Environment Variables)

Add these for the **Production** environment. Mark keys and the database address as secret.

**Always**

| Name | Value |
|---|---|
| `SARVAM_API_KEY` | Your Sarvam key |
| `DATABASE_URL` | The Neon connection string from step 1 |
| `SYNC_PLANNING` | `true` |
| `JOBS_ON_REQUEST` | `true` |
| `COOKIE_SECURE` | `true` |
| `CRON_SECRET` | A random text of 32 or more characters that you make up. Vercel sends it with the daily scheduled request |
| `OWNER_EMAILS` | Your sign-in email, and a teammate's after a comma. Owners have no real-call limit and see **Insights** |

**For real phone calls** (leave all of them out and every call is a rehearsal)

| Name | Value |
|---|---|
| `SARVAM_VOICE_API_KEY`, `SARVAM_VOICE_ORG_ID`, `SARVAM_VOICE_WORKSPACE_ID`, `SARVAM_VOICE_APP_ID`, `SARVAM_VOICE_APP_VERSION`, `SARVAM_VOICE_CONNECTION_ID`, `SARVAM_VOICE_NUMBER` | The same values as in your local `.env` |
| `REAL_CALLS_PER_USER` | Real-call tasks one account gets. Default `3` |
| `REAL_CALLS_PER_DAY` | Real-call tasks for everyone together in 24 hours. Default `20`. This is your daily spending cap: 20 calls of up to 5 minutes at about ₹3.90 a minute is at most about ₹390 a day |

**Optional**

| Name | Value |
|---|---|
| `VAPID_PUBLIC_KEY`, `VAPID_PRIVATE_KEY`, `VAPID_SUBJECT` | Push notifications. See the table above for how often they are sent on Vercel |
| `PUBLIC_BASE_URL` | Needed for [WhatsApp](whatsapp.md); otherwise leave it out. With it Sarvam also pushes each call result to Kuroko, but that path has only been tested against a stand-in for Sarvam's service. Fetching the result, which is what runs without it, is the path a real call has used |

Then click **Deploy**. After you change a setting later, redeploy: a running deployment keeps the old values.

## 4. First visit: do this before sharing the link

1. Open the link Vercel gives you (`https://your-project.vercel.app`).
2. **Create your owner account first**, with the email you put in `OWNER_EMAILS`. Sign-up does not verify an
   email address yet, so whoever registers that email first becomes the owner.
3. Open `https://your-project.vercel.app/api/meta`. `sarvam_ready` should be `true`, and `telephony_mode`
   should be `sarvam` if you added the real-call settings, `simulated` if not.
4. Sign out and tap **Try it now**: run one rehearsal call from start to report.
5. Sign in as the owner and place one real call to your own phone.
6. Check **Insights**: both calls should be counted.

The hosted app starts with an empty database. Accounts and calls from your computer are not copied.

## What it costs

- **Vercel and Neon:** free on their starter plans within the limits above. Vercel's free plan is meant for
  personal, non-commercial use, so check their terms before you charge anyone.
- **Sarvam:** every rehearsal uses API credits (speech, 105B, Prism). Every connected real call costs about
  ₹3.90 for each started minute, on top of the rent for the phone number. Check your Sarvam dashboard for
  the current prices.
- **The cap:** `REAL_CALLS_PER_DAY` bounds real-call spending. Rehearsals have no cap yet: anyone with the link
  can run them, and each one uses credits.

## If something goes wrong

| What you see | What to do |
|---|---|
| Only the app builds, and `/api/meta` gives "not found" | Project Settings → Build and Deployment: set **Root Directory** to the repository root and **Framework Preset** to **Services**, then redeploy |
| The build rejects `vercel.json` | Read the line it names. The two newest parts are `functions` inside the `backend` service and `crons`; remove the one it complains about and redeploy. Without `crons` only the daily clean-up and push are lost |
| The app loads but every action fails | Open Vercel → Logs. A wrong or missing `DATABASE_URL` or `SARVAM_API_KEY` shows there by name |
| "Sign in" works but the next page says you are signed out | `COOKIE_SECURE` must be `true`, and the link must be `https://` |
| Creating a task hangs, then fails after a long wait | Sarvam took too long to plan. Try again; if it repeats, lower `LLM_TIMEOUT` (default 90 seconds) so it fails sooner with a message |
| A real call ended but the task still says "On the phone" | Keep the task open: the result is fetched while it is on screen, usually within a minute of hanging up |
| The first request after a quiet spell is slow | Normal: the function and the database both wake from sleep |
| A redial or follow-up did not happen overnight | Expected on the free plan: they run while the app is open. See "What is different on a hosted link" |

## Keeping it running

- Every merge into `main` redeploys automatically.
- To take the app offline quickly, pause the project in Vercel's settings, or remove `SARVAM_API_KEY` and
  redeploy: every action then fails with a message that the key is missing, and no credits are spent.
- To stop real calls only, remove `SARVAM_VOICE_NUMBER` and redeploy. Every call becomes a rehearsal.
