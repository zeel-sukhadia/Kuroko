import { useCallback, useEffect, useRef, useState } from "react";
import { Approval, Contact, FACT_LABEL, Grade, MarkKind, Me, Meta, Task, TaskState, Timeline, api, isRealCall, RehearsalReason } from "./api";
import CallPanel, { LiveCallPanel, Answerer, AnswererPicker, Bubble, DialPhase, aiCanAnswer, loadAnswerer, ringback, saveAnswerer, useSubtitles, wait } from "./Call";
import { ErrorNotice, Icon, ListenButton, Petals, PhoneInput, StateTag, VoiceButton, fmtTime, initials, mmss, useAction } from "./ui";

const STEPS = [["Plan", "計画"], ["Approval", "承認"], ["Call", "通話"], ["Report", "報告"]]; // each step and its kanji
const STEP_OF: Record<TaskState, number> = {
  NEW: 0, PLANNING: 0, AWAITING_INPUT: 0, AWAITING_APPROVAL: 1, CALLING: 2, CLARIFYING: 2, VERIFYING: 2, WAITING_RETRY: 2,
  WAITING_FOLLOW_UP: 3, COMPLETED: 3, NEEDS_HUMAN_HELP: -1, FAILED: -1, CANCELLED: -1,
};
const TERMINAL: TaskState[] = ["COMPLETED", "FAILED", "CANCELLED"];
const PROBLEM: TaskState[] = ["NEEDS_HUMAN_HELP", "FAILED", "WAITING_RETRY"];

export default function TaskView({ id, me, meta }: { id: string; me: Me; meta: Meta }) {
  const [task, setTask] = useState<Task | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [dial, setDial] = useState<DialPhase>(null);          // ringing, before the call is answered
  const [answerer, setAnswerer] = useState<Answerer>(() => loadAnswerer(meta));
  const [justEnded, setJustEnded] = useState(false);          // read the report aloud once, right after the call
  const act = useAction();
  const seq = useRef(0);                                      // drops a slow refresh that an action has overtaken
  const alive = useRef(true);
  const stopRing = useRef<(() => void) | null>(null);

  useEffect(() => {
    alive.current = true;
    return () => { alive.current = false; stopRing.current?.(); };
  }, []);

  const apply = useCallback((t: Task) => { seq.current++; setTask(t); }, []);
  const load = useCallback(() => {
    const mine = seq.current;
    return api.task(id)
      .then((t) => { if (mine === seq.current) { setTask(t); setLoadError(null); } })
      .catch((e) => setLoadError(e.message));
  }, [id]);
  useEffect(() => { void load(); }, [load]);

  const onCall = dial !== null || !!task?.active_call; // the rehearsal call screen keeps itself up to date
  const realLine = isRealCall(task?.next_call?.mode); // decided per task: guests and used-up accounts rehearse
  const liveCall = isRealCall(task?.active_call?.mode); // a real phone call: its result arrives on the server
  useEffect(() => {
    if (!task || (onCall && !liveCall) || TERMINAL.includes(task.state)) return;
    const t = setInterval(load, liveCall ? 3000 : task.state === "PLANNING" || task.state === "NEW" ? 2000 : 10000);
    return () => clearInterval(t);
  }, [task?.state, onCall, liveCall, load]);
  const wasLive = useRef(false);
  useEffect(() => {
    if (wasLive.current && !liveCall && task?.report) setJustEnded(true); // read the report aloud once
    wasLive.current = liveCall;
  }, [liveCall, task?.report]);

  const hasReport = !!task?.report;
  useEffect(() => { if (hasReport) api.usage("report", "opened"); }, [hasReport]);

  if (!task) return loadError ? <ErrorNotice error={loadError} /> : <p className="loading">Opening your call</p>;

  const doit = (fn: () => Promise<Task>) => act.run(async () => apply(await fn()));
  const pickAnswerer = (a: Answerer) => { setAnswerer(a); saveAnswerer(a); };

  /** Approve, then show the call being placed: dial, ring, connect. */
  const placeCall = (a: Approval) => act.run(async () => {
    seq.current++;
    setJustEnded(false);
    setDial("dialing");
    const placed = api.decide(task.id, a.id, { decision: "approve" }); // Kuroko writes its opening line while it rings
    placed.catch(() => {}); // handled when awaited below
    try {
      if (realLine) { // a real phone rings: no pretend ringing in the browser
        const t = await placed;
        if (alive.current) apply(t);
        return;
      }
      await wait(1100);
      if (!alive.current) return;
      setDial("ringing");
      stopRing.current = ringback();
      const from = Date.now();
      const t = await placed;
      await wait(Math.max(0, 3200 - (Date.now() - from)));
      if (alive.current) apply(t);
    } finally {
      stopRing.current?.();
      stopRing.current = null;
      if (alive.current) setDial(null);
    }
  });

  const terminal = TERMINAL.includes(task.state);
  const lang = (c: string | null) => (c ? meta.languages[c] ?? c : "Not chosen yet");
  const step = STEP_OF[task.state];
  const who = task.contact.name || task.contact.phone || "Your call";
  const pending = task.approvals.find((x) => x.status === "pending");

  return (
    <div className="task">
      <a className="back" href="#/"><Icon name="back" size={18} /> All calls</a>

      <header className="task-head">
        <span className="avatar" aria-hidden>{initials(who)}</span>
        <div className="task-title">
          <h1 className="h2">{who}</h1>
          <p className="muted">{task.goal_for_requester || task.original_request}</p>
        </div>
        <StateTag state={task.state} />
      </header>

      <ol className="steps" aria-label="Progress">
        {STEPS.map(([s, kanji], i) => (
          <li key={s} className="step" aria-current={i === step ? "step" : undefined}
            data-at={step < 0 ? "todo" : task.state === "COMPLETED" || i < step ? "done" : i === step ? "now" : "todo"}>
            <span className="step-jp" lang="ja" aria-hidden>{kanji}</span>{s}</li>
        ))}
      </ol>

      <ErrorNotice error={act.error} />

      <div className="task-grid">
        <div className="stack">
          {liveCall || (dial !== null && realLine) ? (
            <LiveCallPanel task={task} meta={meta} busy={act.busy} onCancel={() => void doit(() => api.cancel(task.id))}
              phase={!liveCall ? "placing" : task.active_call?.phase === "reading" ? "reading" : "calling"} />
          ) : onCall ? (
            <CallPanel task={task} meta={meta} dial={dial} answerer={answerer} onAnswerer={pickAnswerer}
              onTask={apply} onEnded={() => setJustEnded(true)} />
          ) : (
            <>
              {task.status_detail && task.state !== "COMPLETED" && task.state !== "AWAITING_APPROVAL" && (
                <div className={`notice ${PROBLEM.includes(task.state) ? "notice-error" : ""}`} role="status">{task.status_detail}</div>
              )}
              {(task.state === "PLANNING" || task.state === "NEW") && (
                <section className="card"><p className="loading" role="status">Kuroko is working out what to ask…</p></section>
              )}
              {task.state === "AWAITING_INPUT" && <InputsPanel task={task} me={me} meta={meta} busy={act.busy} onSubmit={(b) => doit(() => api.inputs(task.id, b))} />}
              {task.state === "AWAITING_APPROVAL" && pending && (
                <ApprovalPanel approval={pending} who={who} me={me} meta={meta} busy={act.busy} answerer={answerer} onAnswerer={pickAnswerer} real={realLine} why={task.next_call?.reason ?? null}
                  onCall={() => void placeCall(pending)}
                  onDecide={(b) => void doit(() => api.decide(task.id, pending.id, b))} />
              )}
              {task.state === "WAITING_RETRY" && (
                <section className="card stack">
                  <h2 className="h3">The call didn't finish.</h2>
                  <p className="muted">The answers so far are saved. The next call picks up from there.</p>
                  <div className="row"><button className="call-btn" disabled={act.busy} onClick={() => void doit(() => api.retry(task.id))}>
                    <span className="orb"><Icon name="phone" /></span>Call again</button></div>
                </section>
              )}
              {task.state === "NEEDS_HUMAN_HELP" && <HelpPanel task={task} me={me} meta={meta} busy={act.busy} doit={doit} />}
              {task.report && <CallReport task={task} meta={meta} autoPlay={justEnded} />}
              {task.state === "WAITING_FOLLOW_UP" && <FollowUpPanel task={task} busy={act.busy} doit={doit} />}
              <Transcript task={task} meta={meta} />
            </>
          )}
        </div>

        <aside className="stack">
          <Facts task={task} />
          <section className="card">
            <dl className="details">
              <div><dt>You asked</dt><dd lang={task.requester_language.slice(0, 2)}>{task.original_request}</dd></div>
              <div><dt>Calling</dt><dd>{[task.contact.name, task.contact.phone].filter(Boolean).join(" · ") || "Not set yet"}
                {task.contact.status === "unconfirmed" && <span className="muted small"> (new number)</span>}</dd></div>
              <div><dt>Languages</dt><dd>You: {lang(task.requester_language)} · Them: {lang(task.recipient_language)}
                {task.recipient_language && <span className="muted small"> ({task.recipient_language_confirmed ? "detected" : "to start with"})</span>}</dd></div>
            </dl>
          </section>
          <div className="more">
            {!terminal && !onCall && task.state !== "NEEDS_HUMAN_HELP" && <button className="btn btn-quiet btn-sm" disabled={act.busy} onClick={() => void doit(() => api.takeover(task.id))}>I'll call them myself</button>}
            {!terminal && !onCall && <button className="btn btn-quiet btn-sm" disabled={act.busy} onClick={() => void doit(() => api.cancel(task.id))}>Cancel</button>}
            {!onCall && <DeleteButton id={task.id} />}
            <details className="history">
              <summary>History</summary>
              <ul>
                {task.events.map((e, i) => <li key={i}>{fmtTime(e.at)} · {e.actor === me.id ? "you" : e.actor} · {e.kind}{e.detail?.to ? ` → ${e.detail.to}` : ""}{e.detail?.decision ? `: ${e.detail.decision}` : ""}</li>)}
              </ul>
            </details>
          </div>
        </aside>
      </div>
    </div>
  );
}

/** Answers are stored in a normalized form; a timestamp is shown the way people read one. */
function pretty(value: string) {
  return /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}/.test(value) && !Number.isNaN(Date.parse(value)) ? fmtTime(value) : value;
}

function Facts({ task }: { task: Task }) {
  if (!task.required_info.length) return null;
  const asked = task.turns.length > 0;
  return (
    <section className="card stack">
      <h2 className="h3">{asked ? "What Kuroko found out" : "What Kuroko will find out"}</h2>
      <ul className="facts">
        {task.required_info.map((f) => (
          <li key={f.key} className="fact" data-status={f.status}>
            <span className="fact-status">
              {FACT_LABEL[f.status] ?? f.status}
              {f.confidence != null && <span className="fact-sure" title="How sure Sarvam Prism is that their words answer this question">{pct(f.confidence)} sure</span>}
            </span>
            <span className="fact-q" lang={f.question ? task.requester_language.slice(0, 2) : undefined}>{f.question || f.description}</span>
            {f.value && <b className="fact-a">{pretty(f.value)}</b>}
            {f.evidence && <span className="fact-quote">They said: “{f.evidence}”</span>}
          </li>
        ))}
      </ul>
      {task.also?.length > 0 && (
        <div className="also">
          <span className="fact-status">They also said</span>
          <ul>{task.also.map((said) => <li key={said}>{pretty(said)}</li>)}</ul>
        </div>
      )}
      {asked && <p className="hint">Confirmed means they said it clearly and Kuroko checked it back with them. Nothing is guessed.
        {task.required_info.some((f) => f.confidence != null) && " The percentage is how sure Sarvam Prism is that their words answer the question, not whether what they said is true."}</p>}
    </section>
  );
}

const pct = (n: number) => `${Math.round(n * 100)}%`;
const clock = (seconds: number) => `${Math.floor(seconds / 60)}:${String(Math.floor(seconds % 60)).padStart(2, "0")}`;

const GRADES: { key: Grade; label: string }[] = [
  { key: "clear", label: "Clear answer" },
  { key: "approximate", label: "Approximate answer" },
  { key: "unclear", label: "Vague or no answer" },
];
const MARKS: { key: MarkKind; label: string }[] = [
  { key: "answer", label: "Answer captured" },
  { key: "asked_again", label: "Asked again" },
  { key: "read_back", label: "Read back" },
  { key: "language", label: "Language switch" },
];

/** Scroll the conversation to one line and flash it. */
function jumpToTurn(turn: string) {
  const el = document.querySelector<HTMLElement>(`[data-turn="${turn}"]`);
  if (!el) return;
  el.scrollIntoView({ behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth", block: "center" });
  el.removeAttribute("data-flash");
  void el.offsetWidth; // restart the animation when the same line is picked twice
  el.setAttribute("data-flash", "");
}

/**
 * The call as one bar. Each stretch is one exchange (what Kuroko said, then the reply), coloured by how clear
 * the reply was; the lines above it are the moments Kuroko acted on. Picking anything jumps to that line.
 */
function CallTimeline({ line, who }: { line: Timeline; who: string }) {
  const [picked, setPicked] = useState<{ id: string; text: string } | null>(null);
  const turns = useRef<Record<string, number>>({});
  const total = line.seconds || 1;
  const at = (s: number) => `${Math.min(100, (s / total) * 100)}%`;
  const partText = (p: Timeline["parts"][number]) =>
    `${clock(p.at)} to ${clock(p.to)} · ${GRADES.find((g) => g.key === p.grade)?.label ?? "Talking, nothing to grade"}` +
    (p.confidence != null && p.grade !== "unclear" && p.grade !== "talk" ? ` · ${pct(p.confidence)} sure` : "");
  const markText = (m: Timeline["marks"][number]) => {
    const label = MARKS.find((k) => k.key === m.kind)!.label;
    const note = m.kind === "language" ? `${who} answered in ${m.note ?? "another language"}, so Kuroko switched`
      : m.kind === "asked_again" ? "Kuroko asked for a clearer answer"
      : m.kind === "read_back" ? `Kuroko repeated the answers to ${who} to check them`
      : m.note?.replace(/\d{4}-\d{2}-\d{2}T\d{2}:\d{2}\S*/g, (iso) => pretty(iso.replace(/[;,.]$/, "")) + (/[;,.]$/.test(iso) ? iso.slice(-1) : ""));
    return `${clock(m.at)} · ${label}${note ? `: ${note}` : ""}`;
  };
  const pick = (id: string, turn: string, text: string) => { setPicked({ id, text }); jumpToTurn(turn); };
  /** A legend label steps through its moments, one per press. */
  const step = (key: string, found: { id: string; turn: string; text: string }[]) => {
    if (!found.length) return;
    const n = (turns.current[key] ?? -1) + 1;
    turns.current[key] = n;
    const f = found[n % found.length];
    pick(f.id, f.turn, f.text);
  };
  const parts = line.parts.map((p, i) => ({ ...p, id: `p${i}`, text: partText(p) }));
  const marks = line.marks.map((m, i) => ({ ...m, id: `m${i}`, text: markText(m) }));
  return (
    <div className="timeline">
      <div>
        <h3 className="h3">How the call went</h3>
        <p className="hint">Each stretch is one question and its reply. Pick a stretch, a line or a label to jump to that moment.
          {line.estimated && " Times inside the call are estimated from how much was said."}</p>
      </div>
      <div className="tl-track">
        <div className="tl-marks">
          {marks.map((m) => (
            <button key={m.id} type="button" className="tl-mark" data-kind={m.kind} data-on={picked?.id === m.id || undefined}
              style={{ left: at(m.at) }} title={m.text} aria-label={m.text} onClick={() => pick(m.id, m.turn, m.text)} />
          ))}
        </div>
        <div className="tl-bar">
          {parts.map((p) => (
            <button key={p.id} type="button" className="tl-part" data-grade={p.grade} data-on={picked?.id === p.id || undefined}
              style={{ flexGrow: Math.max(p.to - p.at, total * 0.02) }} title={p.text} aria-label={p.text}
              onClick={() => pick(p.id, p.turn, p.text)} />
          ))}
        </div>
        <div className="tl-ticks" aria-hidden="true">
          {[0, 0.25, 0.5, 0.75, 1].map((f) => <span key={f}>{clock(total * f)}</span>)}
        </div>
      </div>
      <p className="tl-now" aria-live="polite">{picked?.text ?? `${clock(total)} on the line with ${who}.`}</p>
      <div className="tl-legend">
        {GRADES.map((g) => {
          const found = parts.filter((p) => p.grade === g.key);
          return (
            <button key={g.key} type="button" className="tl-key" data-grade={g.key} disabled={!found.length} onClick={() => step(g.key, found)}>
              <i className="tl-dot" />{g.label}<b>{found.length}</b>
            </button>
          );
        })}
        {MARKS.map((k) => {
          const found = marks.filter((m) => m.kind === k.key);
          return (
            <button key={k.key} type="button" className="tl-key" data-kind={k.key} disabled={!found.length} onClick={() => step(k.key, found)}>
              <i className="tl-line" />{k.label}<b>{found.length}</b>
            </button>
          );
        })}
      </div>
    </div>
  );
}

const CALL_ENDED: Record<string, string> = {
  completed: "Finished normally", ended: "Ended early", disconnected: "Line dropped", no_answer: "No answer",
  busy: "Line busy", rejected: "Call declined", failed: "Couldn't connect",
};

/** What the call achieved, in numbers. Every figure is counted from the recorded call. Only the position of
 *  each line inside a real call is estimated (the bar says so). */
function CallReport({ task, meta, autoPlay }: { task: Task; meta: Meta; autoPlay: boolean }) {
  useEffect(() => {
    if (!autoPlay || !meta.sarvam_ready || !task.result_summary) return;
    const a = new Audio(api.summaryAudioUrl(task.id));
    void a.play().catch(() => {});
    return () => a.pause();
  }, [autoPlay, meta.sarvam_ready, task.id, task.result_summary]);
  const r = task.report!;
  const who = task.contact.name || "them";
  const lang = (c: string | null) => (c ? meta.languages[c] ?? c : "Not known");
  const a = r.answers;
  const ended = CALL_ENDED[r.last_status] ?? r.last_status;
  const tiles: { label: string; value: string; note: string; tone?: "good" | "warn" }[] = [
    { label: "Questions answered", value: `${a.confirmed + a.estimate} of ${a.total}`,
      note: [a.confirmed && `${a.confirmed} exact`, a.estimate && `${a.estimate} approximate`, a.open && `${a.open} still open`, a.skipped && `${a.skipped} not needed`]
        .filter(Boolean).join(" · ") || "No answers yet",
      tone: a.open ? "warn" : "good" },
    { label: "Time on the call", value: mmss(r.seconds * 1000), note: fmtTime(r.started_at) },
    { label: "Calls made", value: String(r.calls),
      note: r.calls > 1 ? `${r.connected} connected · last: ${ended}` : ended, tone: r.connected ? undefined : "warn" },
    { label: "Asked again", value: r.asked_again ? (r.asked_again === 1 ? "1 time" : `${r.asked_again} times`) : "Not needed",
      note: r.asked_again ? "because an answer was vague" : "no vague answers to chase" },
    { label: `Read back to ${who}`, value: r.read_back === null ? "Not reached" : r.read_back ? "Confirmed" : "Not confirmed",
      note: r.read_back === null ? "the call ended before the check" : r.read_back ? `${who} agreed the answers are right` : `${who} did not confirm the answers`,
      tone: r.read_back ? "good" : "warn" },
    { label: "Language spoken", value: lang(r.language.end),
      note: r.language.start && r.language.start !== r.language.end ? `switched from ${lang(r.language.start)}`
        : `${r.lines.kuroko} lines by Kuroko · ${r.lines.them} by ${who}` },
  ];
  return (
    <section className="card report stack">
      <div className="row between"><p className="kicker">Call report</p>
        {isRealCall(r.mode) ? <span className="tag" data-real>Real call</span> : <span className="tag">Rehearsal call</span>}</div>
      {task.result_summary && (
        <>
          <div className="report-body">
            {task.state === "COMPLETED" && <span className="hanko" lang="ja" role="img" aria-label="Done" title="済: done">済</span>}
            <p className="report-text" lang={task.requester_language.slice(0, 2)}>{task.result_summary}</p>
          </div>
          {autoPlay && task.state === "COMPLETED" && <Petals />}
          <ListenButton url={api.summaryAudioUrl(task.id)} enabled={meta.sarvam_ready} />
        </>
      )}
      <dl className="metrics">
        {tiles.map((t) => (
          <div key={t.label} className="metric" data-tone={t.tone}>
            <dt>{t.label}</dt>
            <dd>{t.value}</dd>
            <small>{t.note}</small>
          </div>
        ))}
        {r.confidence != null && (
          <div className="metric metric-wide" data-tone={r.confidence >= 0.8 ? "good" : "warn"}>
            <dt>Answer confidence</dt>
            <dd>{pct(r.confidence)}</dd>
            <div className="meter" role="img" aria-label={`${pct(r.confidence)} confident`}><span style={{ width: pct(r.confidence) }} /></div>
            <small>How sure Sarvam Prism is, on average, that {who}'s words answered the questions. It measures how clear the answers were, not whether they are true.</small>
          </div>
        )}
      </dl>
      {r.timeline && <CallTimeline line={r.timeline} who={who} />}
    </section>
  );
}

function ApprovalPanel({ approval, who, me, meta, busy, answerer, onAnswerer, onCall, onDecide, real, why }: {
  approval: Approval; who: string; me: Me; meta: Meta; busy: boolean; answerer: Answerer; onAnswerer: (a: Answerer) => void; real: boolean;
  why: RehearsalReason;
  onCall: () => void; onDecide: (b: { decision: "reject" | "edit"; instruction?: string; contact_phone?: string }) => void;
}) {
  const [editing, setEditing] = useState(false);
  const [instruction, setInstruction] = useState("");
  const [phone, setPhone] = useState("");
  const p = approval.payload;
  const name = p.contact_name || p.phone || who;
  const asks = (p.questions as string[] | undefined) ?? (p.ask_for as string[] | undefined) ?? [];
  return (
    <section className="card approve stack">
      <p className="kicker">Ready when you are</p>
      <h2 className="h1">Call {name}?</h2>
      <div className="stack-sm">
        <p className="muted">Kuroko will ask:</p>
        <ul className="asks">{asks.map((q) => <li key={q}>{q}</li>)}</ul>
      </div>
      {p.pending_commitment && <p><b>It will agree to:</b> {p.pending_commitment}</p>}
      <ul className="pills">
        <li>Says it's an AI calling for {me.display_name || "you"}</li>
        <li>Starts in {meta.languages[p.recipient_language] ?? "your language"}, switches if needed</li>
      </ul>
      {approval.reasons.length > 0 && (
        <details className="why">
          <summary>Why Kuroko asks first ({approval.reasons.length})</summary>
          <ul>{approval.reasons.map((r) => <li key={r}>{r}</li>)}</ul>
        </details>
      )}

      {real ? (
        <div className="rehearsal" data-real>
          <span>This is a real call: {p.contact_name ? `${p.contact_name}'s phone` : "the phone"}{p.phone ? ` (${p.phone})` : ""} will ring.</span>
        </div>
      ) : (
        <div className="rehearsal">
          <span>Rehearsal: no real phone rings. {aiCanAnswer(meta) ? `Who answers as ${name}?` : `You answer as ${name}.`}</span>
          {why === "guest" && <span>Real calls need an account. <a href="#/settings">Create one</a> and Kuroko rings the real phone.</span>}
          {why === "limit" && <span>You have used your {me.real_calls?.limit ?? ""} real calls, so this one is a rehearsal.</span>}
          {why === "daily" && <span>Today's real calls are used up for everyone, so this one is a rehearsal. Real calls open again tomorrow.</span>}
          {aiCanAnswer(meta) && <AnswererPicker who={name} value={answerer} onChange={onAnswerer} />}
        </div>
      )}

      <div className="row">
        <button className="call-btn" disabled={busy} onClick={onCall}><span className="orb"><Icon name="phone" /></span>Call now</button>
        <button className="btn btn-quiet" disabled={busy} onClick={() => setEditing(!editing)} aria-expanded={editing}>{editing ? "Close" : "Change something"}</button>
        <button className="btn btn-quiet" disabled={busy} onClick={() => onDecide({ decision: "reject" })}>Don't call</button>
      </div>
      {editing && (
        <form className="stack" onSubmit={(e) => { e.preventDefault(); onDecide({ decision: "edit", instruction: instruction || undefined, contact_phone: phone || undefined }); }}>
          <label className="field"><span>What should Kuroko do differently?</span>
            <textarea className="input" value={instruction} onChange={(e) => setInstruction(e.target.value)} placeholder="e.g. Also ask whether seat 12 is still free" /></label>
          <label className="field"><span>Or call a different number</span><PhoneInput value={phone} onChange={setPhone} /></label>
          <div className="row"><button className="btn btn-primary" disabled={busy || (!instruction && !phone)}>Update the plan</button></div>
        </form>
      )}
    </section>
  );
}

function InputsPanel({ task, me, meta, busy, onSubmit }: {
  task: Task; me: Me; meta: Meta; busy: boolean;
  onSubmit: (b: { note?: string; contact_id?: string; contact_name?: string; contact_phone?: string; recipient_language?: string }) => void;
}) {
  const [note, setNote] = useState("");
  const [phone, setPhone] = useState("");
  const [name, setName] = useState(task.contact.name ?? "");
  const [contactId, setContactId] = useState("");
  const [contacts, setContacts] = useState<Contact[]>([]);
  const needPhone = task.missing_inputs.includes("contact_phone");
  const needChoice = task.missing_inputs.includes("contact_choice");
  const questions = task.missing_inputs.filter((q) => !["contact_phone", "contact_choice"].includes(q));
  useEffect(() => { if (needChoice) api.contacts().then(setContacts).catch(() => {}); }, [needChoice]);
  const matches = contacts.filter((c) => c.name.toLowerCase() === (task.contact.name ?? "").toLowerCase());

  return (
    <form className="card approve stack" onSubmit={(e) => {
      e.preventDefault();
      onSubmit({ note: note || undefined,
        ...(contactId ? { contact_id: contactId } : phone ? { contact_phone: phone, contact_name: name || undefined } : {}) });
    }}>
      <p className="kicker">One thing first</p>
      <h2 className="h2">Kuroko needs a little more before it calls.</h2>
      {needChoice && (
        <fieldset className="stack">
          <legend>More than one saved contact is called “{task.contact.name}”. Which one?</legend>
          {matches.map((c) => (
            <label key={c.id} className="row"><input type="radio" name="contact" value={c.id} checked={contactId === c.id} onChange={() => setContactId(c.id)} />
              <span>{c.name} · {c.phone}</span></label>
          ))}
        </fieldset>
      )}
      {needPhone && (
        <div className="grid2">
          <label className="field"><span>Their name</span><input className="input" value={name} onChange={(e) => setName(e.target.value)} /></label>
          <label className="field"><span>Their phone number</span><PhoneInput value={phone} onChange={setPhone} required /></label>
        </div>
      )}
      {questions.length > 0 && (
        <>
          <ul className="asks">{questions.map((q) => <li key={q} lang={task.requester_language.slice(0, 2)}>{q}</li>)}</ul>
          <label className="field"><span>Your answer</span><textarea className="input" value={note} onChange={(e) => setNote(e.target.value)} required /></label>
          <VoiceButton language={me.language!} onText={(t) => setNote((n) => (n ? n + " " : "") + t)} enabled={meta.sarvam_ready} label="Or say it" />
        </>
      )}
      <div className="row"><button className="btn btn-primary" disabled={busy || (needChoice && !contactId)}>Continue <Icon name="arrow" /></button></div>
    </form>
  );
}

function FollowUpPanel({ task, busy, doit }: { task: Task; busy: boolean; doit: (fn: () => Promise<Task>) => unknown }) {
  return (
    <section className="card stack">
      <p className="kicker">{task.follow_up_due ? "Time to call back" : "Call back later"}</p>
      <h2 className="h2">{fmtTime(task.follow_up_at) || "Now"}</h2>
      {task.follow_up_reason && <p className="muted">{task.follow_up_reason}</p>}
      <label className="row"><input type="checkbox" checked={task.follow_up_authorized} disabled={busy}
        onChange={(e) => void doit(() => api.authorizeFollowUp(task.id, e.target.checked))} />
        <span>Call them at that time without asking me again</span></label>
      <div className="row">
        <button className="btn btn-primary" disabled={busy} onClick={() => void doit(() => api.followUp(task.id, "call"))}>Call back now</button>
        <button className="btn btn-quiet" disabled={busy} onClick={() => void doit(() => api.followUp(task.id, "dismiss"))}>No need to call back</button>
      </div>
    </section>
  );
}

function HelpPanel({ task, me, meta, busy, doit }: { task: Task; me: Me; meta: Meta; busy: boolean; doit: (fn: () => Promise<Task>) => unknown }) {
  const [note, setNote] = useState("");
  return (
    <form className="card approve stack" onSubmit={(e) => { e.preventDefault(); void doit(() => api.inputs(task.id, { note })); }}>
      <h2 className="h2">{task.manual_takeover ? "You're handling this one." : "Kuroko is stuck and needs you."}</h2>
      <label className="field"><span>Tell Kuroko what to do, and it will plan again</span>
        <textarea className="input" value={note} onChange={(e) => setNote(e.target.value)} required /></label>
      <VoiceButton language={me.language!} onText={(t) => setNote((n) => (n ? n + " " : "") + t)} enabled={meta.sarvam_ready} label="Or say it" />
      <div className="row">
        <button className="btn btn-primary" disabled={busy || !note.trim()}>Hand it back to Kuroko</button>
        {task.contact.phone && <a className="btn" href={`tel:${task.contact.phone}`}>Call {task.contact.name || "them"} yourself</a>}
        <button type="button" className="btn btn-quiet" disabled={busy} onClick={() => void doit(() => api.resolve(task.id))}>It's sorted</button>
      </div>
    </form>
  );
}

function Transcript({ task, meta }: { task: Task; meta: Meta }) {
  const subs = useSubtitles(task.requester_language, meta.sarvam_ready);
  const callLang = task.recipient_language || "en-IN";
  const want = subs.want;
  useEffect(() => {
    want(task.turns.filter((t) => (t.language || callLang) !== task.requester_language).map((t) => t.text));
  }, [task.turns.length, callLang, task.requester_language, want]);
  if (!task.turns.length) return null;
  const who = task.contact.name || "Them";
  // A real call's lines are a written record of what was said on the phone: there is no Kuroko audio to replay.
  const real = new Set(task.calls.filter((c) => isRealCall(c.mode)).map((c) => c.id));
  let lastCall = "";
  return (
    <section className="card stack">
      <h2 className="h3">The conversation</h2>
      <div className="thread thread-static">
        {task.turns.map((t) => {
          const call = t.call_id !== lastCall ? task.calls.find((c) => c.id === t.call_id) : undefined;
          lastCall = t.call_id;
          return (
            <div key={t.id} style={{ display: "contents" }}>
              {call && <p className="thread-note">{isRealCall(call.mode)
                ? `Phone call · ${fmtTime(call.created_at)} · Sarvam's transcript${
                  task.turns.some((x) => x.call_id === call.id && x.language !== "en-IN") ? "" : ", in English"}`
                : `Rehearsal call · ${fmtTime(call.created_at)}`}</p>}
              <Bubble side={t.speaker === "agent" ? "agent" : "them"} who={t.speaker === "agent" ? "Kuroko" : who}
                tag={t.intent === "clarify" ? "asking again" : t.intent === "verify" ? "checking back" : undefined}
                text={t.text} lang={(t.language || callLang).slice(0, 2)} sub={subs.get(t.text)} turn={t.id}>
                {t.speaker === "agent" && !real.has(t.call_id) && <ListenButton url={api.turnAudioUrl(task.id, t.id)} enabled={meta.sarvam_ready} />}
              </Bubble>
            </div>
          );
        })}
      </div>
    </section>
  );
}

function DeleteButton({ id }: { id: string }) {
  const [confirm, setConfirm] = useState(false);
  const { busy, error, run } = useAction();
  return (
    <>
      <button className="btn btn-quiet btn-sm btn-danger" disabled={busy} onClick={() => confirm
        ? void run(async () => { await api.deleteTask(id); location.hash = "#/"; })
        : setConfirm(true)}>
        {confirm ? "Yes, delete it for good" : "Delete"}
      </button>
      {error && <span role="alert" className="small">{error}</span>}
    </>
  );
}
