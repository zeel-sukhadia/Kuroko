"""Live check of every Sarvam model Kuroko uses. Needs SARVAM_API_KEY and spends a few credits.

    python -m app.check
"""
import json
import sys
import time

from . import config, engine, llm, sarvam

HINDI = "नमस्ते, बस कितने मिनट में पहुँचेगी?"


def _plan() -> str:
    p = llm.ask_json(engine.PLAN_SYSTEM % list(sarvam.LANGUAGES), json.dumps({
        "requester_language": "gu-IN", "request": "Ask the conductor in Tamil how many minutes until bus 21G reaches Guindy"}),
        engine.Plan)
    return f"{p.goal} -> needs {[i.key for i in p.required_information]}, language {p.recipient_language}"


def _say() -> str:
    return llm.ask_json(engine.COMPOSE_SYSTEM % sarvam.LANGUAGES["ta-IN"], json.dumps({
        "instruction": "Ask how many minutes until the bus arrives."}), engine.Utterance).text


def _grade() -> str:
    a = sarvam.decide({"assistant_asked": "How many minutes until the bus arrives?", "their_reply": "लगभग पंद्रह मिनट"},
                      {"q": {"type": "choice", "instructions": "How well does their reply answer the question?",
                             "criteria": engine.ANSWER_GRADES}})["q"]
    return f"{a['choice']} ({max(a['probabilities'].values()):.0%})"


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    if config.LLM_MODE == "mock":
        print("LLM_MODE=mock, so there is nothing live to check. Set LLM_MODE=sarvam.")
        return 1
    audio = b""

    def speak() -> str:
        nonlocal audio
        audio = sarvam.synthesize(HINDI, "hi-IN")
        return f"{len(audio)} bytes of audio"

    def listen() -> str:
        if not audio:
            raise sarvam.ProviderError("saaras", "skipped: there is no Bulbul audio to transcribe")
        return sarvam.transcribe(audio, "check.mp3", "hi-IN")

    failed = 0
    for name, run in [("Bulbul   (text to speech)", speak),
                      ("Saaras   (speech to text)", listen),
                      ("Mayura   (translation)", lambda: sarvam.to_english(HINDI)),
                      ("105B     (planning)", _plan), ("105B     (conversation)", _say),
                      ("Prism    (answer confidence)", _grade)]:
        t = time.monotonic()
        try:
            out = run()
            print(f"OK    {name}  {time.monotonic() - t:.1f}s  {out}")
        except sarvam.ProviderError as e:
            failed += 1
            print(f"FAIL  {name}  {e.message}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
