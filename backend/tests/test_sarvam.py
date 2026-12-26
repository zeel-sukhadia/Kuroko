"""Saaras, Bulbul and Mayura: request shapes, parsing, error mapping and voices. No network."""
import base64

import httpx
import pytest

from app import config, sarvam


class Resp:
    def __init__(self, status, body=None):
        self.status_code, self._body = status, body

    def json(self):
        if self._body is None:
            raise ValueError
        return self._body


@pytest.fixture
def api(monkeypatch):
    """Fake Sarvam API: queue replies (or exceptions) and inspect the requests that were sent."""
    class Api:
        replies, calls = [], []

        def __call__(self, method, url, **kw):
            self.calls.append({"method": method, "url": url, **kw})
            r = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
            if isinstance(r, Exception):
                raise r
            return r
    a = Api()
    a.replies, a.calls = [], []
    monkeypatch.setattr(config, "SARVAM_API_KEY", "k")
    monkeypatch.setattr(httpx, "request", a)
    monkeypatch.setattr(sarvam.time, "sleep", lambda s: None)
    return a


def test_missing_key_is_explicit_and_sends_nothing(api, monkeypatch):
    monkeypatch.setattr(config, "SARVAM_API_KEY", "")
    with pytest.raises(sarvam.ProviderError, match="SARVAM_API_KEY"):
        sarvam.transcribe(b"x", "a.wav", "ta-IN")
    assert api.calls == []


@pytest.mark.parametrize("call", [lambda: sarvam.synthesize("hi", "fr-FR"), lambda: sarvam.transcribe(b"x", "a.wav", "fr-FR")])
def test_unsupported_language_rejected(api, call):
    with pytest.raises(sarvam.ProviderError, match="unsupported"):
        call()
    assert api.calls == []


def test_saaras_request_shape_and_parse(api):
    api.replies = [Resp(200, {"request_id": "r", "transcript": " வணக்கம் "})]
    assert sarvam.transcribe(b"RIFF", "a.wav", "ta-IN") == "வணக்கம்"
    c = api.calls[0]
    assert (c["method"], c["url"]) == ("POST", "https://api.sarvam.ai/speech-to-text")
    assert c["headers"] == {"api-subscription-key": "k"} and c["files"] == {"file": ("a.wav", b"RIFF")}
    assert c["data"] == {"model": "saaras:v4", "mode": "transcribe", "language_code": "ta-IN"}


def test_bulbul_request_shape_and_decode(api):
    api.replies = [Resp(200, {"request_id": "r", "audios": [base64.b64encode(b"ID3audio").decode()]})]
    assert sarvam.synthesize("ନମସ୍କାର", "od-IN") == b"ID3audio"
    j = api.calls[0]["json"]
    assert api.calls[0]["url"].endswith("/text-to-speech")
    assert (j["model"], j["speaker"], j["language_code"], j["output_audio_codec"]) == ("bulbul:v3", "ritu", "od-IN", "mp3")


@pytest.mark.parametrize("body", [{}, {"audios": []}, {"audios": [""]}, None])
def test_bulbul_never_returns_empty_audio(api, body):
    api.replies = [Resp(200, body)]
    with pytest.raises(sarvam.ProviderError, match="malformed|empty"):
        sarvam.synthesize("hi", "hi-IN")


def test_mayura_translates_to_english(api):
    api.replies = [Resp(200, {"translated_text": "The bus is near", "source_language_code": "ta-IN"})]
    assert sarvam.to_english("பஸ் பக்கத்துல இருக்கு") == "The bus is near"
    j = api.calls[0]["json"]
    assert (j["model"], j["source_language_code"], j["target_language_code"]) == ("mayura:v1", "auto", "en-IN")


def test_mayura_leaves_english_alone_but_reports_real_failures(api):
    api.replies = [Resp(400, {"error": {"message": "same language", "code": "invalid_request_error"}})]
    assert sarvam.to_english("Already English") == "Already English"
    with pytest.raises(sarvam.ProviderError):
        sarvam.to_english("பஸ்")
    api.replies = [Resp(402, {})]
    with pytest.raises(sarvam.ProviderError, match="credits"):
        sarvam.to_english("Already English")


def test_mayura_subtitles_in_the_requesters_language(api):
    api.replies = [Resp(200, {"translated_text": "બસ નજીક છે", "source_language_code": "ta-IN"})]
    assert sarvam.translate("பஸ் பக்கத்துல இருக்கு", "gu-IN") == "બસ નજીક છે"
    assert api.calls[0]["json"]["target_language_code"] == "gu-IN"
    api.replies = [Resp(400, {"error": {"message": "same language", "code": "invalid_request_error"}})]
    assert sarvam.translate("બસ નજીક છે", "gu-IN") == "બસ નજીક છે"  # already Gujarati: shown as it is


@pytest.mark.parametrize("status,match,attempts", [
    (403, "key was rejected", 1), (402, "no Sarvam credits", 1), (422, "HTTP 422: bad text", 1),
    (429, "rate limited", 3), (503, "HTTP 503", 3)])
def test_errors_are_explained_and_retries_bounded(api, status, match, attempts):
    api.replies = [Resp(status, {"error": {"message": "bad text", "code": "x"}})]
    with pytest.raises(sarvam.ProviderError, match=match) as e:
        sarvam.synthesize("hi", "hi-IN")
    assert len(api.calls) == attempts and e.value.retryable is (attempts == 3)


def test_network_failure_then_success(api):
    api.replies = [httpx.ConnectError("dns"), httpx.ReadTimeout("slow"), Resp(200, {"transcript": "ok"})]
    assert sarvam.transcribe(b"x", "a.wav", "hi-IN") == "ok" and len(api.calls) == 3


def test_every_language_has_two_distinct_voices():
    assert set(sarvam.VOICES) == set(sarvam.CONTACT_VOICES) == set(sarvam.LANGUAGES)
    assert not set(sarvam.VOICES.values()) & set(sarvam.CONTACT_VOICES.values())


def test_gender_rule_follows_the_voice():
    assert "a female voice" in sarvam.gender_rule("gu-IN")          # Kuroko
    contact = sarvam.gender_rule("gu-IN", sarvam.CONTACT_VOICES["gu-IN"])
    assert "a male voice" in contact and "female" not in contact    # demo contact
    assert sarvam.gender_rule("xx-XX") == ""


def test_language_identification_and_script_shortcut(api):
    api.replies = [Resp(200, {"language_code": "hi-IN", "script_code": "Latn"})]
    assert sarvam.identify_language("kal subah aa jaunga") == "hi-IN"
    assert api.calls[-1]["url"].endswith("/text-lid") and api.calls[-1]["json"] == {"input": "kal subah aa jaunga"}
    api.replies = [Resp(200, {"language_code": "ur-IN"})]
    assert sarvam.identify_language("some other language") is None  # not one Kuroko can speak
    assert sarvam.script_language("நாளைக்கு வரேன்") == "ta-IN"
    assert sarvam.script_language("कल आऊँगा") is None and sarvam.script_language("ok kal") is None  # shared scripts


def test_saaras_can_work_out_the_spoken_language(api):
    api.replies = [Resp(200, {"transcript": "kal aaunga", "language_code": "hi-IN"})]
    assert sarvam.transcribe(b"wav", "a.wav", "auto") == "kal aaunga"
    assert api.calls[-1]["data"]["language_code"] == "unknown"
