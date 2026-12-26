"""Sarvam speech and translation APIs, plus the HTTP helper app.llm shares. Checked against docs.sarvam.ai (Dec 2026):
- Saaras v4 speech to text: POST /speech-to-text, multipart. REST clips are limited to 30 s.
- Bulbul v3 text to speech: POST /text-to-speech, JSON; the audio comes back base64-encoded.
- Mayura v1 translation: POST /translate, JSON, up to 1,000 characters.
"""
import base64
import re
import time

import httpx

from . import config

STT_MODEL = "saaras:v4"
# v3 rather than v4-flash: Sarvam publishes a recommended voice of each gender for all 11 languages on v3,
# and the text Kuroko writes has to agree grammatically with the gender of the voice that speaks it.
TTS_MODEL = "bulbul:v3"
TRANSLATE_MODEL = "mayura:v1"
DECISION_MODEL = "sarvam-prism"

# Languages Saaras, Bulbul, Mayura and Sarvam 105B all support. Odia is `od-IN` on these endpoints.
LANGUAGES = {
    "en-IN": "English", "hi-IN": "हिन्दी (Hindi)", "gu-IN": "ગુજરાતી (Gujarati)", "ta-IN": "தமிழ் (Tamil)",
    "te-IN": "తెలుగు (Telugu)", "kn-IN": "ಕನ್ನಡ (Kannada)", "ml-IN": "മലയാളം (Malayalam)",
    "mr-IN": "मराठी (Marathi)", "bn-IN": "বাংলা (Bengali)", "pa-IN": "ਪੰਜਾਬੀ (Punjabi)", "od-IN": "ଓଡ଼ିଆ (Odia)",
}
# Sarvam's recommended speaker per language (Bulbul v3 best practices): female for Kuroko ...
VOICES = {
    "en-IN": "ishita", "hi-IN": "priya", "gu-IN": "priya", "ta-IN": "ishita", "te-IN": "neha", "kn-IN": "neha",
    "ml-IN": "pooja", "mr-IN": "priya", "bn-IN": "roopa", "pa-IN": "roopa", "od-IN": "ritu",
}
# ... and male for the simulated contact in the demo, so the two sides never sound alike.
CONTACT_VOICES = {
    "en-IN": "ratan", "hi-IN": "shubh", "gu-IN": "ratan", "ta-IN": "rohan", "te-IN": "ratan", "kn-IN": "ratan",
    "ml-IN": "shubh", "mr-IN": "ratan", "bn-IN": "rehan", "pa-IN": "mani", "od-IN": "shubh",
}
VOICE_GENDER = {**dict.fromkeys(VOICES.values(), "female"), **dict.fromkeys(CONTACT_VOICES.values(), "male")}

RETRYABLE = {429, 500, 502, 503, 504}


class ProviderError(Exception):
    def __init__(self, provider: str, message: str, retryable: bool = False, status: int | None = None):
        super().__init__(f"{provider}: {message}")
        self.provider, self.message, self.retryable, self.status = provider, message, retryable, status


def gender_rule(language: str | None, voice: str | None = None) -> str:
    """Prompt line making self-references grammatically match the voice that will speak the text."""
    g = VOICE_GENDER.get(voice or VOICES.get(language or "", ""))
    if not g:
        return ""
    return (f"\nThis text is spoken in a {g} voice. Whenever you refer to yourself, use {g} grammatical forms "
            "(verb endings, adjectives, participles) in languages that mark gender, e.g. Hindi/Marathi/Gujarati/"
            "Punjabi. Never use the other gender's forms for yourself.")


def _error_message(r: httpx.Response) -> str:
    if r.status_code in (401, 403):
        return "the Sarvam API key was rejected (check SARVAM_API_KEY)"
    if r.status_code == 402:
        return "no Sarvam credits left on this API key"
    if r.status_code == 429:
        return "rate limited by Sarvam"
    try:
        err = r.json().get("error")
    except (ValueError, AttributeError):
        err = None
    detail = err.get("message") if isinstance(err, dict) else None
    return f"HTTP {r.status_code}" + (f": {detail}" if detail else "")


def request(provider: str, method: str, path: str, *, timeout: float, attempts: int = 3, **kw) -> dict:
    """One Sarvam call returning JSON. Retries only what can succeed on a retry; otherwise fails loudly."""
    if not config.SARVAM_API_KEY:
        raise ProviderError(provider, "SARVAM_API_KEY is not configured on the server")
    for i in range(attempts):
        try:
            r = httpx.request(method, f"{config.SARVAM_BASE_URL}{path}", timeout=timeout,
                              headers={"api-subscription-key": config.SARVAM_API_KEY}, **kw)
        except httpx.TimeoutException:
            err = ProviderError(provider, "request timed out", retryable=True)
        except httpx.HTTPError as e:
            err = ProviderError(provider, f"cannot reach Sarvam ({type(e).__name__})", retryable=True)
        else:
            if r.status_code == 200:
                try:
                    return r.json()
                except ValueError:
                    raise ProviderError(provider, "malformed response")
            err = ProviderError(provider, _error_message(r), r.status_code in RETRYABLE, r.status_code)
        if not err.retryable or i == attempts - 1:
            raise err
        time.sleep(0.5 * 2 ** i)
    raise AssertionError("unreachable")


def transcribe(audio: bytes, filename: str, language: str) -> str:
    """Saaras speech to text. Returns the transcript ('' if nothing was heard)."""
    if language == "auto":
        language = "unknown"  # Saaras works out the language itself
    elif language not in LANGUAGES:
        raise ProviderError("saaras", f"unsupported language {language}")
    body = request("saaras", "POST", "/speech-to-text", timeout=45, files={"file": (filename, audio)},
                   data={"model": STT_MODEL, "mode": "transcribe", "language_code": language})
    if not isinstance(body.get("transcript"), str):
        raise ProviderError("saaras", "malformed response")
    return body["transcript"].strip()


def synthesize(text: str, language: str, voice: str | None = None) -> bytes:
    """Bulbul text to speech. Returns MP3 bytes."""
    if language not in VOICES:
        raise ProviderError("bulbul", f"unsupported language {language}")
    body = request("bulbul", "POST", "/text-to-speech", timeout=60, json={
        "text": text, "model": TTS_MODEL, "language_code": language, "speaker": voice or VOICES[language],
        "speech_sample_rate": "24000", "output_audio_codec": "mp3", "enable_preprocessing": True,
    })
    try:
        audio = base64.b64decode(body["audios"][0])
    except (KeyError, IndexError, TypeError, ValueError):
        raise ProviderError("bulbul", "malformed response")
    if not audio:
        raise ProviderError("bulbul", "empty audio")
    return audio


def translate(text: str, target: str = "en-IN") -> str:
    """Mayura translation into `target`, for on-screen subtitles only (capped at Mayura's 1,000 characters)."""
    try:
        body = request("mayura", "POST", "/translate", timeout=30, json={
            "input": text[:1000], "source_language_code": "auto", "target_language_code": target,
            "model": TRANSLATE_MODEL, "mode": "formal"})  # formal keeps subtitles in one language; the colloquial modes mix in English
    except ProviderError as e:
        # A line that is already in the target language may be refused as a same-language pair. Show it as it is.
        # For English we can tell from the script, so a refused Indic line is still reported as an error.
        if e.status in (400, 422) and (target != "en-IN" or not re.search(r"[\u0900-\u0d7f]", text)):
            return text
        raise
    if not isinstance(body.get("translated_text"), str):
        raise ProviderError("mayura", "malformed response")
    return body["translated_text"]


# Unicode blocks used by exactly one supported language. Devanagari (Hindi, Marathi) and Latin are shared,
# so those go to Sarvam's language identification instead.
_OWN_SCRIPT = [(0x0980, 0x09FF, "bn-IN"), (0x0A00, 0x0A7F, "pa-IN"), (0x0A80, 0x0AFF, "gu-IN"),
               (0x0B00, 0x0B7F, "od-IN"), (0x0B80, 0x0BFF, "ta-IN"), (0x0C00, 0x0C7F, "te-IN"),
               (0x0C80, 0x0CFF, "kn-IN"), (0x0D00, 0x0D7F, "ml-IN")]


def script_language(text: str) -> str | None:
    """The language of text written mostly in a script only one supported language uses, else None."""
    counts: dict[str, int] = {}
    letters = 0
    for ch in text:
        if ch.isalpha():
            letters += 1
            code = next((lang for lo, hi, lang in _OWN_SCRIPT if lo <= ord(ch) <= hi), None)
            if code:
                counts[code] = counts.get(code, 0) + 1
    best = max(counts, key=counts.get, default=None)
    return best if best and counts[best] * 2 > letters else None


def identify_language(text: str) -> str | None:
    """Sarvam language identification (also reads romanized text). None if it is not a supported language."""
    body = request("mayura", "POST", "/text-lid", timeout=10, attempts=2, json={"input": text[:1000]})
    code = body.get("language_code")
    return code if code in LANGUAGES else None


def decide(state: dict | str, questions: dict) -> dict:
    """Sarvam Prism: answers typed questions about `state` with a probability for every option.

    Returns the answers keyed by question id, e.g. {"q": {"choice": "...", "probabilities": {...}}}.
    """
    body = request("prism", "POST", "/v2/systemone", timeout=20, attempts=2,
                   json={"model": DECISION_MODEL, "state": state, "questions": questions})
    if not isinstance(body.get("answers"), dict):
        raise ProviderError("prism", "malformed response")
    return body["answers"]


def to_english(text: str) -> str:
    return translate(text, "en-IN")
