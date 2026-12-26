import { useEffect, useState } from "react";
import { Contact, Me, Meta, api } from "./api";
import { ErrorNotice, Icon, LanguageGrid, PhoneInput, Toggle, useAction } from "./ui";
import { enablePush, pushSupported } from "./web";

const HOURS = Array.from({ length: 24 }, (_, h) => h);

export default function Settings({ me, meta, onChange }: { me: Me; meta: Meta; onChange: (m: Me) => void }) {
  const { busy, error, run } = useAction();
  const save = (p: Partial<Me>) => run(async () => onChange(await api.updateMe(p)));
  const quiet = me.quiet_start_hour !== null && me.quiet_end_hour !== null;

  return (
    <>
      <section className="lead">
        <h1 className="h1">Settings</h1>
        {me.guest && <p className="muted">You're trying Kuroko as a guest. Your calls stay on this device until you leave.</p>}
      </section>
      <ErrorNotice error={error} />

      <div className="settings">
        <section className="card stack">
          <h2 className="h3">You</h2>
          <label className="field"><span>Your name</span>
            <input className="input" defaultValue={me.display_name} maxLength={100} placeholder="e.g. Asha"
              onBlur={(e) => e.target.value !== me.display_name && void save({ display_name: e.target.value })} />
            <small className="hint">Kuroko tells the other person it's calling on your behalf.</small></label>
          <div className="field"><span>Your language</span>
            <LanguageGrid languages={meta.languages} value={me.language} onChange={(language) => void save({ language })} /></div>
        </section>

        <section className="card stack">
          <h2 className="h3">Before Kuroko calls</h2>
          <Toggle checked={me.approve_every_call} disabled={busy} onChange={(on) => void save({ approve_every_call: on })}>
            Ask me before every call</Toggle>
          <Toggle checked={me.allow_auto_redial} disabled={busy || me.approve_every_call} onChange={(on) => void save({ allow_auto_redial: on })}>
            Call again by itself if nobody answers
            <small className="hint" style={{ display: "block" }}>Works only when “Ask me before every call” is off.</small></Toggle>
          <Toggle checked={quiet} disabled={busy}
            onChange={(on) => void save(on ? { quiet_start_hour: 21, quiet_end_hour: 8 } : { quiet_start_hour: null, quiet_end_hour: null })}>
            Quiet hours
            <small className="hint" style={{ display: "block" }}>No calls by themselves during these hours ({me.timezone}).</small></Toggle>
          {quiet && (
            <div className="grid2">
              <label className="field"><span>From</span>
                <select className="input" value={me.quiet_start_hour!} onChange={(e) => void save({ quiet_start_hour: +e.target.value })}>
                  {HOURS.map((h) => <option key={h} value={h}>{String(h).padStart(2, "0")}:00</option>)}</select></label>
              <label className="field"><span>Until</span>
                <select className="input" value={me.quiet_end_hour!} onChange={(e) => void save({ quiet_end_hour: +e.target.value })}>
                  {HOURS.map((h) => <option key={h} value={h}>{String(h).padStart(2, "0")}:00</option>)}</select></label>
            </div>
          )}
          <p className="hint">Kuroko always asks first for new numbers, payments, bookings and personal details.</p>
        </section>

        <Contacts meta={meta} />

        <div className="stack">
          <Notifications meta={meta} />
          <About meta={meta} />
          <button className="btn" onClick={() => void api.logout().then(() => location.reload())}>
            {me.guest ? "Leave guest session" : "Sign out"}</button>
          {me.guest && <p className="hint">Leaving removes your access to these calls. Create an account from the welcome screen to keep future ones.</p>}
        </div>
      </div>
    </>
  );
}

function Notifications({ meta }: { meta: Meta }) {
  const [msg, setMsg] = useState<string | null>(null);
  const can = !!meta.vapid_public_key && pushSupported();
  return (
    <section className="card stack">
      <h2 className="h3">Notifications</h2>
      <p className="muted small">Get an alert when a call ends or Kuroko needs your OK. On iPhone, add Kuroko to your Home Screen first.</p>
      {can ? (
        <div className="row"><button className="btn" onClick={() => {
          setMsg(null);
          enablePush(meta.vapid_public_key!).then(api.subscribePush).then(() => setMsg("Notifications are on for this device."))
            .catch((e) => setMsg(e.message));
        }}>Turn on notifications</button></div>
      ) : (
        <p className="hint">{meta.vapid_public_key ? "This browser can't show notifications." : "Notifications aren't set up yet. Everything still shows under Updates."}</p>
      )}
      {msg && <p className="hint" role="status">{msg}</p>}
    </section>
  );
}

function About({ meta }: { meta: Meta }) {
  const [msg, setMsg] = useState<string | null>(null);
  const { busy, run } = useAction();
  const on = meta.sarvam_ready ? "Connected" : "Not connected";
  return (
    <section className="card stack">
      <h2 className="h3">About Kuroko</h2>
      <p className="muted small">In Japanese theatre, a kuroko is the stagehand in black who makes the show work unnoticed. Kuroko does that for your phone calls, and always says it's an AI assistant.</p>
      <ul className="kv">
        <li><span>Listening · Saaras</span><span>{on}</span></li>
        <li><span>Speaking · Bulbul</span><span>{on}</span></li>
        <li><span>Subtitles · Mayura</span><span>{on}</span></li>
        <li><span>Thinking · Sarvam 105B</span><span>{meta.llm_mode === "mock" ? "Offline practice replies" : on}</span></li>
        <li><span>Phone line</span><span>Rehearsal calls for now</span></li>
      </ul>
      <div className="row">
        <button type="button" className="btn btn-sm" disabled={busy} onClick={() => void run(async () => {
          try {
            const h = await api.llmHealth();
            setMsg(h.model_available ? `Sarvam 105B is answering${h.latency_ms != null ? ` (${h.latency_ms} ms)` : ""}.` : `Not answering: ${h.detail}`);
          } catch (e) { setMsg(e instanceof Error ? e.message : "The check failed."); }
        })}>{busy ? "Checking…" : "Check the connection"}</button>
        {msg && <span className="hint" role="status">{msg}</span>}
      </div>
    </section>
  );
}

function Contacts({ meta }: { meta: Meta }) {
  const [list, setList] = useState<Contact[] | null>(null);
  const [name, setName] = useState("");
  const [phone, setPhone] = useState("");
  const [lang, setLang] = useState("");
  const { busy, error, run } = useAction();
  useEffect(() => { api.contacts().then(setList).catch(() => setList([])); }, []);

  return (
    <section className="card stack">
      <h2 className="h3">Saved contacts</h2>
      <p className="muted small">Kuroko doesn't need to double-check the number for people you've saved.</p>
      {list?.length === 0 && <p className="hint">No contacts yet.</p>}
      {!!list?.length && (
        <div>
          {list.map((c) => (
            <div key={c.id} className="rowline">
              <span><b>{c.name}</b><br /><span className="muted small">{c.phone}{c.language ? ` · ${meta.languages[c.language]}` : ""}{c.opted_out ? " · asked not to be called" : ""}</span></span>
              <button className="btn btn-quiet btn-sm" aria-label={`Remove ${c.name}`} disabled={busy}
                onClick={() => void run(async () => { await api.deleteContact(c.id); setList(list.filter((x) => x.id !== c.id)); })}>Remove</button>
            </div>
          ))}
        </div>
      )}
      <form className="stack" onSubmit={(e) => {
        e.preventDefault();
        void run(async () => {
          const c = await api.addContact({ name, phone, language: lang || null });
          setList([...(list ?? []), c]); setName(""); setPhone(""); setLang("");
        });
      }}>
        <div className="grid2">
          <label className="field"><span>Name</span><input className="input" value={name} onChange={(e) => setName(e.target.value)} required maxLength={120} /></label>
          <label className="field"><span>Phone number</span><PhoneInput value={phone} onChange={setPhone} required /></label>
        </div>
        <label className="field"><span>The language they speak (optional)</span>
          <select className="input" value={lang} onChange={(e) => setLang(e.target.value)}>
            <option value="">Not sure</option>
            {Object.entries(meta.languages).map(([c, n]) => <option key={c} value={c}>{n}</option>)}
          </select></label>
        <div className="row"><button className="btn" disabled={busy}><Icon name="plus" size={18} /> Add contact</button></div>
        <ErrorNotice error={error} />
      </form>
    </section>
  );
}
