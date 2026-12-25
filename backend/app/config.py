"""Settings loaded from environment / .env. Secrets live only here, server-side."""
import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parents[2] / ".env")


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


DATABASE_URL = _env("DATABASE_URL", "sqlite:///./agent.db")
SESSION_DAYS = int(_env("SESSION_DAYS", "14"))
COOKIE_SECURE = _env("COOKIE_SECURE", "true" if os.environ.get("VERCEL") else "false").lower() == "true"
SYNC_PLANNING = _env("SYNC_PLANNING", "true" if os.environ.get("VERCEL") else "false").lower() == "true"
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

TELEPHONY_MODE = "simulated"  # only mode implemented; see README "Real telephony"
