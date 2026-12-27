import { useEffect, useRef, useState } from "react";
import type { CSSProperties, ReactNode } from "react";
import { createPortal } from "react-dom";
import { ApiError, STATE_LABEL, TaskState, api } from "./api";
import { Recorder, startRecording } from "./web";

export function useAction() {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  async function run<T>(fn: () => Promise<T>): Promise<T | undefined> {
    setBusy(true);
    setError(null);
    try {
      return await fn();
    } catch (e) {
      setError(e instanceof ApiError || e instanceof Error ? e.message : "Something went wrong");
    } finally {
      setBusy(false);
    }
  }
  return { busy, error, setError, run };
}

export function ErrorNotice({ error }: { error: string | null }) {
  if (!error) return null;
  return <div className="notice notice-error" role="alert">{error}</div>;
}

const ICONS = {
  phone: <path d="M22 16.92v3a2 2 0 0 1-2.18 2 19.8 19.8 0 0 1-8.63-3.07 19.5 19.5 0 0 1-6-6A19.8 19.8 0 0 1 2.12 4.18 2 2 0 0 1 4.11 2h3a2 2 0 0 1 2 1.72c.13.96.36 1.9.7 2.81a2 2 0 0 1-.45 2.11L8.09 9.91a16 16 0 0 0 6 6l1.27-1.27a2 2 0 0 1 2.11-.45c.91.34 1.85.57 2.81.7A2 2 0 0 1 22 16.92z" />,
  mic: <><path d="M12 2a3 3 0 0 0-3 3v7a3 3 0 0 0 6 0V5a3 3 0 0 0-3-3z" /><path d="M19 10v2a7 7 0 0 1-14 0v-2M12 19v3" /></>,
  stop: <rect x="6" y="6" width="12" height="12" rx="2" fill="currentColor" />,
  bell: <><path d="M18 8a6 6 0 0 0-12 0c0 7-3 9-3 9h18s-3-2-3-9" /><path d="M13.7 21a2 2 0 0 1-3.4 0" /></>,
  sliders: <path d="M4 21v-7M4 10V3M12 21v-9M12 8V3M20 21v-5M20 12V3M1 14h6M9 8h6M17 16h6" />,
  chart: <path d="M4 20V10M10 20V4M16 20v-7M22 20H2" />,
  buddy: <><path d="M5 21v-8a7 7 0 0 1 14 0v8" /><rect x="8.5" y="10.5" width="7" height="5.5" rx="1.5" /><path d="M10.8 12.7v1M13.2 12.7v1" /></>,
  arrow: <path d="M5 12h14M13 6l6 6-6 6" />,
  back: <path d="M15 18l-6-6 6-6" />,
  check: <path d="M20 6L9 17l-5-5" />,
  volume: <><path d="M11 5L6 9H2v6h4l5 4V5z" /><path d="M15.5 8.5a5 5 0 0 1 0 7M18.4 5.6a9 9 0 0 1 0 12.8" /></>,
  plus: <path d="M12 5v14M5 12h14" />,
};
export type IconName = keyof typeof ICONS;

export function Icon({ name, size = 20 }: { name: IconName; size?: number }) {
  return (
    <svg className="icon" width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor"
      strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden focusable="false">{ICONS[name]}</svg>
  );
}

/** The Kuroko mark: a stagehand in a black hood and veil, standing in a persimmon spotlight. */
/** The Kuroko mark as a small 3D coin: it sways, leans toward the pointer, and its veil shows a voice. */
export function Logo({ size = 36, hero = false }: { size?: number; hero?: boolean }) {
  const ref = useRef<HTMLSpanElement>(null);
  useEffect(() => {
    const lean = (e: PointerEvent) => {
      const el = ref.current;
      if (!el || e.pointerType !== "mouse") return;
      const r = el.getBoundingClientRect();
      const clamp = (n: number) => Math.max(-1, Math.min(1, n)).toFixed(2);
      el.style.setProperty("--px", clamp((e.clientX - (r.left + r.width / 2)) / (innerWidth / 2)));
      el.style.setProperty("--py", clamp((e.clientY - (r.top + r.height / 2)) / (innerHeight / 2)));
    };
    addEventListener("pointermove", lean);
    return () => removeEventListener("pointermove", lean);
  }, []);
  return (
    <span ref={ref} className="logo" data-hero={hero || undefined} style={{ width: size, height: size }} aria-hidden>
      {hero && <><i className="logo-ring" /><i className="logo-ring" /></>}
      <span className="logo-coin">
        <svg className="logo-figure" viewBox="0 0 64 64" focusable="false">
          <path d="M8 68c0-15 10-24 24-24s24 9 24 24z" fill="#0b0b0d" />
          <path d="M17 32c0-13 6-21 15-21s15 8 15 21v10c0 4-7 7-15 7s-15-3-15-7z" fill="#0b0b0d" />
        </svg>
        <svg className="logo-veil" viewBox="0 0 64 64" focusable="false">
          <rect x="23" y="23" width="18" height="17" rx="3.5" fill="#3a3a44" />
          <g className="logo-voice" fill="#ee6a2f">
            <rect x="27" y="27.5" width="2" height="8" rx="1" />
            <rect x="31" y="27.5" width="2" height="8" rx="1" />
            <rect x="35" y="27.5" width="2" height="8" rx="1" />
          </g>
        </svg>
        <i className="logo-shine" />
      </span>
    </span>
  );
}

const TONE: Partial<Record<TaskState, string>> = {
  AWAITING_INPUT: "act", AWAITING_APPROVAL: "act", NEEDS_HUMAN_HELP: "act", WAITING_RETRY: "act",
  NEW: "live", PLANNING: "live", CALLING: "live", CLARIFYING: "live", VERIFYING: "live",
  COMPLETED: "done", WAITING_FOLLOW_UP: "done", FAILED: "off", CANCELLED: "off",
};

export function StateTag({ state }: { state: TaskState }) {
  return <span className="state" data-tone={TONE[state] ?? "off"}><i className="dot" aria-hidden />{STATE_LABEL[state]}</span>;
}

/** Records up to 30 s, transcribes with Saaras (server-side), hands back text for the user to check. */
export function VoiceButton({ language, onText, enabled, label = "Speak" }: {
  language: string; onText: (t: string) => void; enabled: boolean; label?: string;
}) {
  const [phase, setPhase] = useState<"idle" | "rec" | "stt">("idle");
  const [msg, setMsg] = useState<string | null>(null);
  const rec = useRef<Recorder | null>(null);

  async function stop() {
    const r = rec.current;
    rec.current = null;
    if (!r) return;
    setPhase("stt");
    try {
      const wav = await r.stop();
      const { transcript, empty } = await api.stt(wav, language);
      if (empty) setMsg("I didn't catch that. Try again a little closer to the mic, or type.");
      else onText(transcript);
    } catch (e) {
      setMsg(e instanceof Error ? e.message : "I couldn't turn that into text.");
    } finally {
      setPhase("idle");
    }
  }

  async function toggle() {
    setMsg(null);
    if (phase === "rec") return stop();
    try {
      rec.current = await startRecording(() => void stop());
      setPhase("rec");
    } catch (e) {
      setMsg(e instanceof Error ? e.message : "The microphone isn't available.");
    }
  }

  const text = !enabled ? "Voice isn't available right now. Please type."
    : phase === "rec" ? "Listening… tap to stop" : phase === "stt" ? "Writing it down…" : label;
  return (
    <div className="voice">
      <button type="button" className="mic" data-phase={phase} aria-pressed={phase === "rec"}
        disabled={!enabled || phase === "stt"} onClick={toggle} aria-label={phase === "rec" ? "Stop recording" : label}>
        <Icon name={phase === "rec" ? "stop" : "mic"} size={22} />
      </button>
      <span className="voice-label">{text}</span>
      {msg && <p className="hint" role="status">{msg}</p>}
    </div>
  );
}

export function ListenButton({ url, enabled }: { url: string; enabled: boolean }) {
  const [state, setState] = useState<"idle" | "loading" | "error">("idle");
  if (!enabled) return null;
  return (
    <button type="button" className="btn btn-sm listen" disabled={state === "loading"} onClick={() => {
      setState("loading");
      const a = new Audio(url);
      a.oncanplay = () => setState("idle");
      a.onerror = () => setState("error");
      void a.play().catch(() => setState("error"));
    }}>
      <Icon name="volume" size={16} /> {state === "loading" ? "Loading…" : state === "error" ? "No audio" : "Listen"}
    </button>
  );
}

export function LanguageGrid({ languages, value, onChange }: {
  languages: Record<string, string>; value: string | null; onChange: (code: string) => void;
}) {
  return (
    <div className="lang-grid" role="group" aria-label="Language">
      {Object.entries(languages).map(([code, name]) => (
        <button key={code} type="button" aria-pressed={value === code} onClick={() => onChange(code)}>
          {/* "हिन्दी (Hindi)": the name in its own script, the English name small beneath it */}
          <span lang={code.slice(0, 2)}>{name.replace(/\s*\(.*\)$/, "")}</span>
          {/\((.*)\)$/.test(name) && <small>{name.match(/\((.*)\)$/)![1]}</small>}
        </button>
      ))}
    </div>
  );
}

export function Toggle({ checked, onChange, disabled, children }: {
  checked: boolean; onChange: (on: boolean) => void; disabled?: boolean; children: ReactNode;
}) {
  return (
    <label className="toggle">
      <input type="checkbox" role="switch" checked={checked} disabled={disabled} onChange={(e) => onChange(e.target.checked)} />
      <span className="track" aria-hidden />
      <span>{children}</span>
    </label>
  );
}

export function fmtTime(iso: string | null) {
  if (!iso) return "";
  const d = new Date(iso.endsWith("Z") || iso.includes("+") ? iso : iso + "Z");
  return d.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

export const initials = (n: string) =>
  n.split(/\s+/).filter((w) => /\p{L}/u.test(w)).map((w) => w[0]).slice(0, 2).join("").toUpperCase() || "?";
export const mmss = (ms: number) =>
  `${String(Math.floor(ms / 60000)).padStart(2, "0")}:${String(Math.floor(ms / 1000) % 60).padStart(2, "0")}`;

/** 10-digit Indian phone number: digits only, never more than 10 (the backend enforces the same rule). */
export function PhoneInput({ value, onChange, required = false, id }: {
  value: string; onChange: (digits: string) => void; required?: boolean; id?: string;
}) {
  return (
    <input id={id} className="input" type="tel" inputMode="numeric" autoComplete="tel-national" maxLength={10}
      pattern="\d{10}" title="Exactly 10 digits" placeholder="10-digit number" required={required}
      value={value} onChange={(e) => onChange(e.target.value.replace(/\D/g, "").slice(0, 10))} />
  );
}

/** The language this browser is set to, if Kuroko speaks it: the first screen starts with it chosen. */
export function browserLanguage(languages: Record<string, string>): string | null {
  for (const tag of navigator.languages ?? [navigator.language]) {
    const two = tag.slice(0, 2).toLowerCase();
    const hit = Object.keys(languages).find((code) => code.slice(0, 2) === (two === "or" ? "od" : two));
    if (hit) return hit;
  }
  return null;
}

/** The kabuki curtain, drawn open once per visit. Decoration only: clicks pass straight through it. */
export function Opening() {
  const [show, setShow] = useState(() => {
    try {
      return !sessionStorage.getItem("kuroko_opened") && !matchMedia("(prefers-reduced-motion: reduce)").matches;
    } catch { return false; }
  });
  useEffect(() => {
    if (!show) return;
    try { sessionStorage.setItem("kuroko_opened", "1"); } catch { /* private mode: it plays again next time */ }
    const t = setTimeout(() => setShow(false), 1700);
    return () => clearTimeout(t);
  }, [show]);
  if (!show) return null;
  return (
    <div className="opening" aria-hidden>
      <span className="opening-half" /><span className="opening-half" />
      <b lang="ja">黒子</b>
    </div>
  );
}

/** A few cherry petals drift down once, when the report of a finished call first arrives. */
export function Petals() {
  const [on, setOn] = useState(true);
  const petals = useRef(Array.from({ length: 16 }, () => ({
    left: Math.round(Math.random() * 100), delay: Math.round(Math.random() * 900),
    time: 2600 + Math.round(Math.random() * 1800), size: 9 + Math.round(Math.random() * 8),
    sway: Math.round(Math.random() * 90 - 45),
  }))).current;
  useEffect(() => {
    const t = setTimeout(() => setOn(false), 5800);
    return () => clearTimeout(t);
  }, []);
  if (!on) return null;
  return createPortal(
    <div className="petals" aria-hidden>
      {petals.map((p, i) => (
        <i key={i} style={{ left: `${p.left}%`, width: p.size, height: p.size, animationDelay: `${p.delay}ms`,
          animationDuration: `${p.time}ms`, "--sway": `${p.sway}px` } as CSSProperties} />
      ))}
    </div>, document.body);
}
