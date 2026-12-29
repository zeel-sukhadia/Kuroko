"""Settings loaded from environment / .env. Secrets live only here, server-side."""
import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parents[2] / ".env")


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _indian_number(raw: str) -> str:
    """A phone number as Sarvam wants it: +91 and ten digits. Hosts' settings pages are typed into by hand, so
    quotes, spaces, dashes and a missing + or 91 are put right here. Anything else is left for Sarvam to refuse."""
    digits = "".join(c for c in raw if c.isdigit())
    if len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    if len(digits) == 10:
        return "+91" + digits
    if len(digits) == 12 and digits.startswith("91"):
        return "+" + digits
    return raw.strip().strip("'\"").strip()


DATABASE_URL = _env("DATABASE_URL", "sqlite:///./agent.db")
SESSION_DAYS = int(_env("SESSION_DAYS", "14"))
COOKIE_SECURE = _env("COOKIE_SECURE", "true" if os.environ.get("VERCEL") else "false").lower() == "true"
SYNC_PLANNING = _env("SYNC_PLANNING", "true" if os.environ.get("VERCEL") else "false").lower() == "true"
# A host with no always-on worker process (Vercel): a user's due redials, follow-ups and call checks run when
# their app asks for updates, and a scheduled request to /api/cron/tick, signed with CRON_SECRET, does one full
# pass of the worker (push notifications and clean-up included).
JOBS_ON_REQUEST = _env("JOBS_ON_REQUEST", "true" if os.environ.get("VERCEL") else "false").lower() == "true"
CRON_SECRET = _env("CRON_SECRET")
RETENTION_DAYS = int(_env("RETENTION_DAYS", "30"))
MAX_CALL_ATTEMPTS = int(_env("MAX_CALL_ATTEMPTS", "3"))
REDIAL_BACKOFF_SECONDS = [int(s) for s in _env("REDIAL_BACKOFF_SECONDS", "120,600").split(",")]
MAX_CLARIFICATIONS_PER_FACT = 2

# Sarvam: one key covers Saaras (STT), Bulbul (TTS), Mayura (translation) and Sarvam 105B - https://docs.sarvam.ai
SARVAM_API_KEY = _env("SARVAM_API_KEY")
SARVAM_BASE_URL = _env("SARVAM_BASE_URL", "https://api.sarvam.ai").rstrip("/")
LLM_MODE = _env("LLM_MODE", "sarvam").lower()  # sarvam | mock (labelled simulated output, no model)
LLM_TIMEOUT = float(_env("LLM_TIMEOUT", "90"))

# Web Push (VAPID). Generate with: python -m app.worker --gen-vapid
VAPID_PUBLIC_KEY = _env("VAPID_PUBLIC_KEY")
VAPID_PRIVATE_KEY = _env("VAPID_PRIVATE_KEY")
VAPID_SUBJECT = _env("VAPID_SUBJECT", "mailto:admin@example.com")

# Real phone calls: Sarvam Voice Agents. See docs/real-calls.md for where each value comes from.
VOICE_API_KEY = _env("SARVAM_VOICE_API_KEY") or SARVAM_API_KEY   # Voice Agents dashboard: Settings -> API Key
VOICE_BASE_URL = _env("SARVAM_VOICE_BASE_URL", "https://apps.sarvam.ai/api/outbounds").rstrip("/")
VOICE_DATA_URL = _env("SARVAM_VOICE_DATA_URL", "https://apps.sarvam.ai/api/analytics").rstrip("/")  # call results
VOICE_ORG_ID = _env("SARVAM_VOICE_ORG_ID")
VOICE_WORKSPACE_ID = _env("SARVAM_VOICE_WORKSPACE_ID")
VOICE_APP_ID = _env("SARVAM_VOICE_APP_ID")                       # the agent that speaks on the call
VOICE_APP_VERSION = int(_env("SARVAM_VOICE_APP_VERSION", "0") or 0)  # its committed version
VOICE_CONNECTION_ID = _env("SARVAM_VOICE_CONNECTION_ID")         # the phone connection (for example "Sarvam Vobiz")
VOICE_NUMBER = _indian_number(_env("SARVAM_VOICE_NUMBER"))       # the number Kuroko calls from, as +91...
# Optional: the public address of this backend. With it Sarvam also pushes each result here the moment a call
# ends; without it Kuroko fetches the result from Sarvam itself, which works from a laptop too.
PUBLIC_BASE_URL = _env("PUBLIC_BASE_URL").rstrip("/")
VOICE_WEBHOOK_SECRET = _env("VOICE_WEBHOOK_SECRET")              # signs the result address; defaults to the API key
VOICE_RESULT_TIMEOUT_MINUTES = int(_env("VOICE_RESULT_TIMEOUT_MINUTES", "30"))


def _telephony_mode() -> str:
    """"sarvam" (a real phone rings) only when the key, ids and number are all set; otherwise a call is a rehearsal."""
    ready = all([VOICE_API_KEY, VOICE_ORG_ID, VOICE_WORKSPACE_ID, VOICE_APP_ID, VOICE_APP_VERSION,
                 VOICE_CONNECTION_ID, VOICE_NUMBER])
    return "sarvam" if ready and _env("TELEPHONY_MODE", "auto").lower() != "simulated" else "simulated"


TELEPHONY_MODE = _telephony_mode()

# WhatsApp through Meta's Cloud API (docs/whatsapp.md). Off unless every value is set. PUBLIC_BASE_URL is part of
# it because Meta must be able to reach this backend.
WHATSAPP_TOKEN = _env("WHATSAPP_TOKEN")                      # a system user's access token; the 1-day one also works
WHATSAPP_PHONE_NUMBER_ID = _env("WHATSAPP_PHONE_NUMBER_ID")  # the id of Kuroko's number, not the number itself
WHATSAPP_NUMBER = "+" + "".join(c for c in _env("WHATSAPP_NUMBER") if c.isdigit())  # the number people write to
WHATSAPP_APP_SECRET = _env("WHATSAPP_APP_SECRET")            # Meta signs every message with it
WHATSAPP_VERIFY_TOKEN = _env("WHATSAPP_VERIFY_TOKEN")        # any text of your own, repeated in Meta's dashboard
WHATSAPP_ON = all([WHATSAPP_TOKEN, WHATSAPP_PHONE_NUMBER_ID, WHATSAPP_NUMBER != "+", WHATSAPP_APP_SECRET,
                   WHATSAPP_VERIFY_TOKEN, PUBLIC_BASE_URL])

# Who may ring a real phone. A guest ("Try it now") always gets a rehearsal. A signed-up account gets
# REAL_CALLS_PER_USER tasks that ring a real phone; after that its calls are rehearsals again. REAL_CALLS_PER_DAY
# caps the real-call tasks started by everyone together in 24 hours, which bounds what a day can cost.
REAL_CALLS_PER_USER = int(_env("REAL_CALLS_PER_USER", "3"))
REAL_CALLS_PER_DAY = int(_env("REAL_CALLS_PER_DAY", "20"))
# The owner's sign-in email(s), comma-separated: no real-call limit, and the Insights page (who uses what).
# Sign-up does not verify an email, so create this account yourself before sharing the app.
OWNER_EMAILS = {e.strip().lower() for e in _env("OWNER_EMAILS").split(",") if e.strip()}
VOICE_RATE_PER_MINUTE = float(_env("VOICE_RATE_PER_MINUTE", "3.9"))  # rupees a minute, for the cost estimate
