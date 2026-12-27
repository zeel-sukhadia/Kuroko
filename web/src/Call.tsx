// The call screen. Kuroko's side is the real engine: it plans, asks follow-ups, reads answers back and writes
// the report. Without a phone line every call is a rehearsal: the other person is played by an AI stand-in
// (Sarvam 105B, with a second Bulbul voice) or by you. The screen always says so, and a rehearsal is never
// presented as a real phone call. With a phone line (Sarvam Voice Agents) the call happens on a real phone and
// LiveCallPanel waits for it: the conversation comes back when the call ends.
import { Fragment, useCallback, useEffect, useRef, useState } from "react";
import type { ReactNode } from "react";
import { Meta, Task, api } from "./api";
import { Icon, VoiceButton, initials, mmss } from "./ui";

export type Answerer = "ai" | "me";
export type DialPhase = "dialing" | "ringing" | null;

const ANSWERER_KEY = "kuroko_answerer";
export const aiCanAnswer = (meta: Meta) => meta.sarvam_ready && meta.llm_mode === "sarvam";
export function loadAnswerer(meta: Meta): Answerer {
  if (!aiCanAnswer(meta)) return "me";
  return localStorage.getItem(ANSWERER_KEY) === "me" ? "me" : "ai";
}
export const saveAnswerer = (a: Answerer) => localStorage.setItem(ANSWERER_KEY, a);
export const wait = (ms: number) => new Promise<void>((r) => setTimeout(r, ms));

let current: HTMLAudioElement | null = null;
function play(src: string): Promise<void> {
  return new Promise((done) => {
    const a = (current = new Audio(src));
    a.onended = () => done();
    a.onerror = () => done();
    a.play().catch(() => done());
  });
}

/** Speaks a line. When there is no audio (no key, or the request failed) it still leaves time to read it. */
async function say(src: string | null, text: string) {
  const from = Date.now();
  if (src) await play(src);
  if (Date.now() - from < 600) await wait(Math.min(2600, 800 + text.length * 22));
}

/** Indian-style ringback tone (two bursts, then a pause) until the returned stop() is called. */
export function ringback(): () => void {
  try {
    const ctx = new AudioContext();
    const gain = ctx.createGain();
    gain.gain.value = 0;
    gain.connect(ctx.destination);
    for (const f of [400, 450]) {
      const o = ctx.createOscillator();
      o.frequency.value = f;
      o.connect(gain);
      o.start();
    }
    for (let i = 0; i < 20; i++) {
      const s = ctx.currentTime + 0.1 + i * 3;
      for (const [on, off] of [[0, 0.4], [0.6, 1.0]]) {
        gain.gain.setValueAtTime(0.06, s + on);
        gain.gain.setValueAtTime(0, s + off);
      }
    }
    return () => void ctx.close();
  } catch {
    return () => {}; // no audio support: ring silently
  }
}

// Subtitles (Mayura) are cached for the session, so a line is translated once however often it is shown.
const subCache = new Map<string, string>();
const subAsked = new Set<string>();

/** Subtitles in `target` for lines spoken in another language. `get` returns null until one has arrived. */
export function useSubtitles(target: string, enabled: boolean) {
  const [, bump] = useState(0);
  const want = useCallback((texts: string[]) => {
    if (!enabled) return;
    const todo = [...new Set(texts)].filter((t) => t && !subAsked.has(`${target}\n${t}`));
    for (let i = 0; i < todo.length; i += 10) {
      const chunk = todo.slice(i, i + 10);
      chunk.forEach((t) => subAsked.add(`${target}\n${t}`));
      api.subtitles(chunk, target)
        .then(({ subtitles }) => { chunk.forEach((t, j) => subCache.set(`${target}\n${t}`, subtitles[j])); bump((n) => n + 1); })
        .catch(() => {}); // subtitles are a nicety; the call carries on without them
    }
  }, [target, enabled]);
  const put = useCallback((text: string, sub: string) => {
    subAsked.add(`${target}\n${text}`);
    subCache.set(`${target}\n${text}`, sub);
    bump((n) => n + 1);
  }, [target]);
  const get = (text: string) => {
    const s = subCache.get(`${target}\n${text}`);
    return s && s.trim().toLowerCase() !== text.trim().toLowerCase() ? s : null;
  };
  return { want, put, get };
}

export function AnswererPicker({ who, value, onChange }: { who: string; value: Answerer; onChange: (a: Answerer) => void }) {
  return (
    <div className="picker" role="group" aria-label={`Who answers as ${who} in this rehearsal`}>
      <button type="button" aria-pressed={value === "ai"} onClick={() => onChange("ai")}>AI stand-in</button>
      <button type="button" aria-pressed={value === "me"} onClick={() => onChange("me")}>I'll answer</button>
    </div>
  );
}

export function Bubble({ side, who, tag, text, lang, sub, speaking, turn, children }: {
  side: "agent" | "them"; who: string; tag?: string; text: string; lang?: string; sub?: string | null;
  speaking?: boolean; turn?: string; children?: ReactNode;
}) {
  return (
    <div className="bubble" data-side={side} data-speaking={speaking || undefined} data-turn={turn}>
      <div className="bubble-who">{who}{tag && <span className="bubble-tag">{tag}</span>}</div>
      <div className="bubble-text" lang={lang}>{text}</div>
      {sub && <div className="bubble-sub">{sub}</div>}
      {children}
    </div>
  );
}

/** A real phone call in progress. Kuroko is not in the browser for this one, so there is nothing to play. */
export function LiveCallPanel({ task, meta, phase, busy, onCancel }: {
  task: Task; meta: Meta; phase: "placing" | "calling" | "reading"; busy: boolean; onCancel: () => void;
}) {
  const who = task.contact.name || task.contact.phone || "them";
  const call = task.calls.find((c) => c.id === task.active_call?.id);
  const from = call ? new Date(call.created_at).getTime() : Date.now();
  const [, tick] = useState(0);
  useEffect(() => {
    const t = setInterval(() => tick((n) => n + 1), 1000);
    return () => clearInterval(t);
  }, []);
  const lang = meta.languages[task.recipient_language || ""];
  return (
    <section className="phone" data-phase={phase === "reading" ? "ended" : "live"} aria-label={`Call with ${who}`}>
      <div className="phone-bar">
        <span className="tag" data-real title="A real phone rings. Sarvam Voice Agents carries the call.">Real call</span>
      </div>
      <div className="dial">
        <div className="ring" data-still={phase === "reading" || undefined}><span className="avatar xl" aria-hidden>{initials(who)}</span></div>
        <div className="dial-name">{who}</div>
        <div className="muted">{[task.contact.name ? task.contact.phone : null, lang].filter(Boolean).join(" · ")}</div>
        <div className="dial-status" role="status">
          {phase === "placing" ? "Placing the call…"
            : phase === "reading" ? "Call ended. Kuroko is reading the conversation…"
            : `On the phone · ${mmss(Math.max(0, Date.now() - from))}`}
        </div>
        <div className="hint">
          {phase === "reading" ? "The report will be here in a moment."
            : "Kuroko is on a real phone line. The conversation and the report appear here shortly after the call ends: it can take up to a minute."}
        </div>
      </div>
      {phase === "calling" && (
        <div className="phone-actions">
          <button type="button" className="btn btn-quiet btn-sm" disabled={busy} onClick={onCancel}>Cancel this task</button>
          <span>A ringing phone can't be hung up from here. Cancelling stops Kuroko from using the result.</span>
        </div>
      )}
    </section>
  );
}

export default function CallPanel({ task, meta, dial, answerer, onAnswerer, onTask, onEnded }: {
  task: Task; meta: Meta; dial: DialPhase; answerer: Answerer; onAnswerer: (a: Answerer) => void;
  onTask: (t: Task) => void; onEnded: () => void;
}) {
  const callId = task.active_call?.id ?? null;
  const [view, setView] = useState(task);
  const [shown, setShown] = useState(task.turns.length);
  const [pending, setPending] = useState<string | null>(null);        // their line, said but not yet processed
  const [speaking, setSpeaking] = useState<string | null>(null);      // a turn id, or "pending"
  const [thinking, setThinking] = useState<"agent" | "them" | null>(null);
  const [waiting, setWaiting] = useState(false);                      // waiting for you to answer as them
  const [draft, setDraft] = useState("");
  const [ended, setEnded] = useState(false);
  const [elapsed, setElapsed] = useState(0);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const run = useRef(0);
  const answererRef = useRef(answerer);
  answererRef.current = answerer;
  const resolveHuman = useRef<((text: string | null) => void) | null>(null);
  // A reply the engine has not accepted yet. "Try again" sends this same line with the same key, so the
  // conversation never gets a second copy of it.
  const unsent = useRef<{ callId: string; text: string; key: string } | null>(null);
  const threadRef = useRef<HTMLDivElement>(null);
  const panelRef = useRef<HTMLElement>(null);
  useEffect(() => { panelRef.current?.scrollIntoView({ block: "start", behavior: "smooth" }); }, []);

  const who = task.contact.name || task.contact.phone || "them";
  const callLang = task.recipient_language || "en-IN";
  const yourLang = task.requester_language;
  const langName = (c: string) => meta.languages[c] ?? c;
  const subs = useSubtitles(yourLang, meta.sarvam_ready);
  const foreign = (lineLang: string | null) => (lineLang || callLang) !== yourLang;

  function awaitHuman(): Promise<string | null> {
    return new Promise((resolve) => {
      setDraft("");
      setWaiting(true);
      resolveHuman.current = (text) => {
        resolveHuman.current = null;
        setWaiting(false);
        resolve(text);
      };
    });
  }

  // Runs the call: speak Kuroko's lines, get the other person's reply, send it to the engine, repeat.
  useEffect(() => {
    if (!callId || dial) return;
    const token = ++run.current;
    const live = () => run.current === token;
    const startedAt = Date.now();
    const tick = setInterval(() => setElapsed(Date.now() - startedAt), 1000);
    void (async () => {
      try {
        let t = attempt ? await api.task(task.id) : task;
        if (!live()) return;
        // Everything already said stays on screen; only a last, unanswered line from Kuroko is spoken again.
        const last = t.turns[t.turns.length - 1];
        let played = last && last.speaker === "agent" && last.call_id === callId ? t.turns.length - 1 : t.turns.length;
        setView(t);
        setShown(played);
        for (;;) {
          for (; played < t.turns.length; played++) {
            const turn = t.turns[played];
            setShown(played + 1);
            if (foreign(turn.language)) subs.want([turn.text]);
            if (turn.speaker === "agent") {
              setSpeaking(turn.id);
              await say(meta.sarvam_ready ? api.turnAudioUrl(t.id, turn.id) : null, turn.text);
              if (!live()) return;
              setSpeaking(null);
            }
          }
          if (!t.active_call) break;

          let text: string;
          let audio: string | null = null;
          const again = unsent.current?.callId === t.active_call.id ? unsent.current : null;
          if (again) {
            text = again.text;
          } else if (answererRef.current === "ai") {
            setThinking("them");
            const line = await api.standInReply(t.id);
            if (!live()) return;
            setThinking(null);
            text = line.text;
            audio = line.audio_mp3_b64;
            if (yourLang.startsWith("en")) subs.put(text, line.english);
          } else {
            const typed = await awaitHuman();
            if (!live()) return;
            if (typed === null) continue; // switched to the AI stand-in while waiting
            text = typed;
          }
          if (foreign(null)) subs.want([text]);
          setPending(text);
          unsent.current = again ?? { callId: t.active_call.id, text, key: crypto.randomUUID() };
          const reply = api.simReply(t.id, t.active_call.id, text, unsent.current.key);
          reply.catch(() => {}); // handled when awaited below
          if (audio) {
            setSpeaking("pending");
            await play(`data:audio/mpeg;base64,${audio}`);
            if (!live()) return;
            setSpeaking(null);
          }
          setThinking("agent");
          t = await reply;
          unsent.current = null;
          if (!live()) return;
          setThinking(null);
          setPending(null);
          setView(t);
          if (t.active_call) onTask(t); // keeps the facts beside the call up to date
        }
        clearInterval(tick);
        setEnded(true);
        await wait(1500);
        if (!live()) return;
        onEnded();
        onTask(t);
      } catch (e) {
        if (!live()) return;
        setThinking(null);
        setSpeaking(null);
        setPending(null);
        setWaiting(false);
        setError(e instanceof Error ? e.message : "Something went wrong on the call.");
      }
    })();
    return () => {
      run.current++;
      clearInterval(tick);
      current?.pause();
      resolveHuman.current = null;
    };
    // The loop reads the latest task itself, so it restarts only for a new call or a retry.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [callId, dial, attempt]);

  useEffect(() => {
    threadRef.current?.scrollTo({ top: threadRef.current.scrollHeight });
  }, [shown, pending, thinking, waiting, ended]);

  function pick(a: Answerer) {
    onAnswerer(a);
    if (a === "ai" && waiting) resolveHuman.current?.(null);
  }

  async function hangUp() {
    if (!callId) return;
    setBusy(true);
    run.current++;
    current?.pause();
    resolveHuman.current = null;
    setWaiting(false);
    setThinking(null);
    setSpeaking(null);
    try {
      onTask(await api.simOutcome(task.id, callId, "disconnected"));
    } catch (e) {
      setError(e instanceof Error ? e.message : "The call couldn't be ended.");
    } finally {
      setBusy(false);
    }
  }

  const turns = view.turns.slice(0, shown).filter((t) => t.call_id === callId);
  const status = ended ? `Call ended · ${mmss(elapsed)}`
    : waiting ? "Waiting for your reply"
    : thinking === "them" ? `${who} is replying…`
    : speaking === "pending" ? `${who} is speaking`
    : speaking ? "Kuroko is speaking"
    : thinking === "agent" ? "Kuroko is thinking…"
    : `On the call · ${mmss(elapsed)}`;
  const spoken = view.recipient_language || callLang; // the language the call is in right now

  return (
    <section ref={panelRef} className="phone" data-phase={dial ?? (ended ? "ended" : "live")} aria-label={`Call with ${who}`}>
      <div className="phone-bar">
        <span className="tag" title="No phone line is connected yet, so no real phone rings.">Rehearsal call</span>
        {aiCanAnswer(meta) && !ended && <AnswererPicker who={who} value={answerer} onChange={pick} />}
      </div>

      {dial ? (
        <div className="dial">
          <div className="ring"><span className="avatar xl" aria-hidden>{initials(who)}</span></div>
          <div className="dial-name">{who}</div>
          <div className="muted">{[task.contact.name ? task.contact.phone : null, langName(callLang)].filter(Boolean).join(" · ")}</div>
          <div className="dial-status" role="status">{dial === "dialing" ? "Calling…" : "Ringing…"}</div>
          <div className="hint">Kuroko listens for their language and switches to it.</div>
        </div>
      ) : (
        <>
          <div className="callbar">
            <span className="avatar" aria-hidden>{initials(who)}</span>
            <div className="callbar-text"><b>{who}</b><span className="muted small" role="status">{status}</span>
              <span className="muted small">Speaking {langName(spoken)}</span></div>
            <span className="live-dot" data-on={!ended} aria-hidden />
          </div>

          <div className="thread" ref={threadRef}>
            <p className="thread-note">
              {answerer === "ai" ? `An AI stand-in is playing ${who}.` : `You are playing ${who}.`} No real phone rings in a rehearsal.
            </p>
            {turns.map((t, i) => (
              <Fragment key={t.id}>
                <Bubble side={t.speaker === "agent" ? "agent" : "them"} who={t.speaker === "agent" ? "Kuroko" : who}
                  tag={t.intent === "clarify" ? "asking again" : t.intent === "verify" ? "checking back" : undefined}
                  text={t.text} lang={(t.language || callLang).slice(0, 2)} sub={subs.get(t.text)} speaking={speaking === t.id} />
                {t.speaker !== "agent" && t.language && i > 0 && turns[i - 1].language && t.language !== turns[i - 1].language && (
                  <p className="thread-note switch">{who} is speaking {langName(t.language)}. Kuroko switches to {langName(t.language)}.</p>
                )}
              </Fragment>
            ))}
            {pending && <Bubble side="them" who={who} text={pending} lang={callLang.slice(0, 2)} sub={subs.get(pending)} speaking={speaking === "pending"} />}
            {thinking && <div className="bubble typing" data-side={thinking} aria-hidden><i /><i /><i /></div>}
            {ended && <p className="thread-note">Call ended</p>}
          </div>

          {error && (
            <div className="notice notice-error" role="alert">{error}
              <button className="btn btn-sm" onClick={() => { setError(null); setAttempt((n) => n + 1); }}>Try again</button></div>
          )}

          {waiting && !ended && (
            <form className="reply" onSubmit={(e) => {
              e.preventDefault();
              const text = draft.trim();
              if (text) resolveHuman.current?.(text);
            }}>
              <label className="field"><span>Your turn. Answer as {who}, in any language.</span>
                <textarea className="input" rows={2} value={draft} autoFocus
                  placeholder={`What ${who} says`} onChange={(e) => setDraft(e.target.value)} /></label>
              <div className="reply-row">
                <VoiceButton language="auto" onText={(t) => setDraft((d) => (d ? d + " " : "") + t)}
                  enabled={meta.sarvam_ready} label="Or say it" />
                <button className="btn btn-primary" disabled={!draft.trim()}>Send reply <Icon name="arrow" /></button>
              </div>
            </form>
          )}

          <div className="phone-actions">
            <button type="button" className="hangup" disabled={busy || ended} onClick={() => void hangUp()} aria-label="End call">
              <Icon name="phone" size={26} />
            </button>
            <span>End call</span>
          </div>
        </>
      )}
    </section>
  );
}
