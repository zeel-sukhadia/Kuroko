// The owner's page: who uses Kuroko, what they use, and what real calls cost. Counts only, no call content.
import { useEffect, useState } from "react";
import { InsightsData, Meta, api } from "./api";
import { ErrorNotice, fmtTime } from "./ui";

const PERIODS = [7, 14, 30, 90];
const FEATURES: Record<string, string> = {
  signed_up: "Created an account", guest_started: "Started as a guest", signed_in: "Signed in",
  task_created: "Created a task", voice_input: "Spoke the request (Saaras)", rehearsal_call: "Placed a rehearsal call",
  real_call_started: "Placed a real call", real_call_again: "Real call: called back", call_finished: "A call ended",
  task_finished: "A task closed", approval: "Answered an approval", stand_in: "Let Sarvam 105B answer a rehearsal",
  listened: "Played a line or summary aloud (Bulbul)", "report:opened": "Opened a call report",
  "screen:home": "Opened Calls", "screen:task": "Opened a task", "screen:updates": "Opened Updates",
  "screen:kuroko": "Opened the mascot", "screen:settings": "Opened Settings", "screen:insights": "Opened Insights",
};
const feature = (kind: string) =>
  FEATURES[kind] ?? (kind.startsWith("mascot:") ? `Mascot: ${kind.slice(7)}` : kind.replace(/[_:]/g, " "));
const OUTCOME: Record<string, string> = {
  completed: "Answered", no_answer: "No answer", busy: "Busy", failed: "Failed", dropped: "Cut off", cancelled: "Cancelled",
  COMPLETED: "Got the answer", NEEDS_HUMAN_HELP: "Needed the user", FAILED: "Failed", CANCELLED: "Cancelled",
};
const rupees = (n: number) => `₹${n.toLocaleString("en-IN", { maximumFractionDigits: 2 })}`;
const shortDay = (day: string) => new Date(`${day}T00:00`).toLocaleDateString("en-IN", { day: "numeric", month: "short" });

export default function Insights({ meta }: { meta: Meta }) {
  const [days, setDays] = useState(14);
  const [data, setData] = useState<InsightsData | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    let live = true;
    api.insights(days).then((d) => { if (live) { setData(d); setError(null); } }).catch((e) => live && setError(e.message));
    return () => { live = false; };
  }, [days]);

  const language = (code: string) => meta.languages[code] ?? code;
  return (
    <>
      <section className="lead">
        <p className="jp" lang="ja" aria-hidden>分析</p>
        <h1 className="h1">Insights</h1>
        <p className="muted">Who uses Kuroko and what they use. Only you can see this page.</p>
      </section>
      <ErrorNotice error={error} />
      {!data ? !error && <p className="loading">Counting</p> : (
        <div className="insights">
          <section className="tiles" aria-label="Since the start">
            <Tile label="Accounts" value={data.totals.accounts} note={`+${data.period.accounts} in ${days} days`} />
            <Tile label="Guests" value={data.totals.guests} note={`+${data.period.guests} in ${days} days`} />
            <Tile label="Tasks" value={data.totals.tasks} note={`${data.period.tasks} in ${days} days`} />
            <Tile label="Real calls" value={data.totals.real_calls}
              note={`by ${data.totals.real_call_users} ${data.totals.real_call_users === 1 ? "account" : "accounts"}`} />
            <Tile label="Rehearsal calls" value={data.totals.rehearsal_calls} note={`${data.period.rehearsal_calls} in ${days} days`} />
            <Tile label="Real-call cost" value={rupees(data.totals.estimated_cost)}
              note={`${data.totals.real_minutes} min at ${rupees(data.limits.rate_per_minute)}, estimated`} />
          </section>

          <div className="row period" role="group" aria-label="Period">
            <span className="muted small">Show the last</span>
            {PERIODS.map((p) => (
              <button key={p} type="button" className="btn btn-sm" aria-pressed={p === days} onClick={() => setDays(p)}>{p} days</button>
            ))}
            <span className="muted small">{data.period.active_users} active {data.period.active_users === 1 ? "person" : "people"}</span>
          </div>

          <section className="card stack wide">
            <h2 className="h3">Calls each day</h2>
            <DayChart days={data.by_day} />
          </section>

          <section className="card stack">
            <h2 className="h3">From opening the app to an answer</h2>
            <p className="muted small">People who reached each step in the last {days} days.</p>
            <Bars rows={data.funnel.map((f) => ({ label: f.step, value: f.users }))} of={data.funnel[0]?.users ?? 0} unit="people" />
          </section>

          <section className="card stack">
            <h2 className="h3">Real-call limits</h2>
            <ul className="kv">
              <li><span>Phone line</span><span>{data.limits.phone_line ? "Real calls are on" : "Off: every call is a rehearsal"}</span></li>
              <li><span>Each account</span><span>{data.limits.per_user} real calls</span></li>
              <li><span>Everyone, in 24 hours</span><span>{data.limits.started_last_24h} of {data.limits.per_day} used</span></li>
            </ul>
            <div className="meter" role="img" aria-label={`${data.limits.started_last_24h} of ${data.limits.per_day} real calls used in the last 24 hours`}>
              <i style={{ width: `${Math.min(100, (data.limits.started_last_24h / Math.max(1, data.limits.per_day)) * 100)}%` }} />
            </div>
            <p className="hint">Guests always get a rehearsal. You have no limit. Change the numbers with REAL_CALLS_PER_USER and REAL_CALLS_PER_DAY.</p>
          </section>

          <section className="card stack">
            <h2 className="h3">Languages</h2>
            <h3 className="label">People ask in</h3>
            <Bars rows={data.languages.requester.map((l) => ({ label: language(l.code), value: l.count }))} unit="tasks" />
            <h3 className="label">Kuroko calls in</h3>
            <Bars rows={data.languages.recipient.map((l) => ({ label: language(l.code), value: l.count }))} unit="tasks" />
          </section>

          <section className="card stack">
            <h2 className="h3">How calls and tasks ended</h2>
            <h3 className="label">Real calls</h3>
            <Bars rows={data.outcomes.real_calls.map((o) => ({ label: OUTCOME[o.status] ?? o.status, value: o.count }))} unit="calls" />
            <h3 className="label">Rehearsal calls</h3>
            <Bars rows={data.outcomes.rehearsal_calls.map((o) => ({ label: OUTCOME[o.status] ?? o.status, value: o.count }))} unit="calls" />
            <h3 className="label">Tasks</h3>
            <Bars rows={data.outcomes.tasks.map((o) => ({ label: OUTCOME[o.state] ?? o.state, value: o.count }))} unit="tasks" />
          </section>

          <section className="card stack wide">
            <h2 className="h3">What people use</h2>
            {data.features.length === 0 ? <p className="hint">Nothing in this period yet.</p> : (
              <div className="tablewrap">
                <table className="table">
                  <thead><tr><th scope="col">Action</th><th scope="col" className="num">Times</th><th scope="col" className="num">People</th></tr></thead>
                  <tbody>{data.features.map((f) => (
                    <tr key={f.kind}><th scope="row">{feature(f.kind)}</th><td className="num">{f.events}</td><td className="num">{f.users}</td></tr>
                  ))}</tbody>
                </table>
              </div>
            )}
          </section>

          <section className="card stack wide">
            <h2 className="h3">People</h2>
            <p className="muted small">The 50 most recently active, since the start.</p>
            <div className="tablewrap">
              <table className="table">
                <thead><tr>
                  <th scope="col">Who</th><th scope="col">Joined</th><th scope="col">Last active</th><th scope="col" className="num">Tasks</th>
                  <th scope="col" className="num">Real calls</th><th scope="col" className="num">Rehearsals</th><th scope="col" className="num">Real min</th>
                </tr></thead>
                <tbody>{data.users.map((u, i) => (
                  <tr key={i}>
                    <th scope="row">{u.guest ? "Guest" : u.name || u.email}{!u.guest && u.name && <><br /><span className="muted small">{u.email}</span></>}</th>
                    <td>{fmtTime(u.joined)}</td><td>{u.last_active ? fmtTime(u.last_active) : "Never"}</td>
                    <td className="num">{u.tasks}</td><td className="num">{u.real_calls}</td>
                    <td className="num">{u.rehearsal_calls}</td><td className="num">{u.real_minutes}</td>
                  </tr>
                ))}</tbody>
              </table>
            </div>
          </section>

          <p className="hint wide">Kuroko counts which features are used. It does not store here what was said on a call or which number was called.</p>
        </div>
      )}
    </>
  );
}

function Tile({ label, value, note }: { label: string; value: number | string; note: string }) {
  return <div className="tile"><span className="label">{label}</span><b>{value}</b><span className="muted small">{note}</span></div>;
}

/** One measure per row: a thin bar from a shared zero, the number at its end. */
function Bars({ rows, of, unit }: { rows: { label: string; value: number }[]; of?: number; unit: string }) {
  if (rows.length === 0) return <p className="hint">Nothing in this period yet.</p>;
  const max = Math.max(1, of ?? 0, ...rows.map((r) => r.value));
  return (
    <ul className="bars">
      {rows.map((r) => (
        <li key={r.label} title={`${r.label}: ${r.value} ${unit}`}>
          <span>{r.label}</span>
          <span className="bar"><i style={{ width: `${(r.value / max) * 100}%` }} /></span>
          <b>{r.value}{of ? <span className="muted"> · {Math.round((r.value / of) * 100)}%</span> : null}</b>
        </li>
      ))}
    </ul>
  );
}

/** Real and rehearsal calls stacked per day. Hover or tab to a day for its numbers; the table has them all. */
function DayChart({ days }: { days: InsightsData["by_day"] }) {
  const [at, setAt] = useState<number | null>(null);
  const most = Math.max(...days.map((d) => d.real_calls + d.rehearsal_calls));
  const top = Math.max(2, most + (most % 2)); // an even top, so the middle gridline is a whole number
  const every = Math.ceil(days.length / 7);
  const day = at === null ? null : days[at];
  return (
    <>
      <ul className="legend">
        <li><i data-series="real" />Real calls</li>
        <li><i data-series="rehearsal" />Rehearsal calls</li>
      </ul>
      <div className="daychart">
        <div className="yaxis" aria-hidden><span>{top}</span><span>{top / 2}</span><span>0</span></div>
        <div className="plot" onMouseLeave={() => setAt(null)}>
          <div className="grid" aria-hidden><i /><i /><i /></div>
          {days.map((d, i) => (
            <div key={d.day} className="col" tabIndex={0} data-on={at === i || undefined}
              aria-label={`${shortDay(d.day)}: ${d.real_calls} real calls, ${d.rehearsal_calls} rehearsal calls, ${d.tasks} tasks`}
              onMouseEnter={() => setAt(i)} onFocus={() => setAt(i)} onBlur={() => setAt(null)}>
              <span className="stack-bar">
                {d.rehearsal_calls > 0 && <i data-series="rehearsal" style={{ height: `${(d.rehearsal_calls / top) * 100}%` }} />}
                {d.real_calls > 0 && <i data-series="real" style={{ height: `${(d.real_calls / top) * 100}%` }} />}
              </span>
            </div>
          ))}
          {day && at !== null && (
            <div className="tip" role="status" data-side={at < days.length / 2 ? "right" : "left"}
              style={at < days.length / 2 ? { left: `${((at + 1) / days.length) * 100}%` } : { right: `${((days.length - at) / days.length) * 100}%` }}>
              <b>{shortDay(day.day)}</b>
              <span><i data-series="real" />Real calls <b>{day.real_calls}</b></span>
              <span><i data-series="rehearsal" />Rehearsal calls <b>{day.rehearsal_calls}</b></span>
              <span>Tasks <b>{day.tasks}</b></span>
              <span>New accounts <b>{day.new_accounts}</b></span>
              <span>New guests <b>{day.new_guests}</b></span>
            </div>
          )}
        </div>
        <div className="xaxis" aria-hidden>
          {days.map((d, i) => <span key={d.day}>{(days.length - 1 - i) % every === 0 ? shortDay(d.day) : ""}</span>)}
        </div>
      </div>
      <details className="astable">
        <summary>Show as a table</summary>
        <div className="tablewrap">
          <table className="table">
            <thead><tr><th scope="col">Day</th><th scope="col" className="num">Real calls</th><th scope="col" className="num">Rehearsals</th>
              <th scope="col" className="num">Tasks</th><th scope="col" className="num">New accounts</th><th scope="col" className="num">New guests</th></tr></thead>
            <tbody>{[...days].reverse().map((d) => (
              <tr key={d.day}><th scope="row">{shortDay(d.day)}</th><td className="num">{d.real_calls}</td><td className="num">{d.rehearsal_calls}</td>
                <td className="num">{d.tasks}</td><td className="num">{d.new_accounts}</td><td className="num">{d.new_guests}</td></tr>
            ))}</tbody>
          </table>
        </div>
      </details>
    </>
  );
}
