import { useEffect, useState } from "react";
import { Contact, Me, Meta, TaskSummary, api } from "./api";
import { ErrorNotice, Icon, PhoneInput, StateTag, VoiceButton, fmtTime, initials, useAction } from "./ui";

const EXAMPLES = [
  "Ask the plumber when he can come to fix the kitchen tap",
  "Ask the bus conductor what time the bus reaches my stop",
  "Check with the clinic whether my appointment is confirmed",
];

export default function Home({ me, meta }: { me: Me; meta: Meta }) {
  const [request, setRequest] = useState("");
  const [contactId, setContactId] = useState("");
  const [name, setName] = useState("");
  const [phone, setPhone] = useState("");
  const [lang, setLang] = useState("");
  const [contacts, setContacts] = useState<Contact[]>([]);
  const [tasks, setTasks] = useState<TaskSummary[] | null>(null);
  const [listError, setListError] = useState<string | null>(null);
  const { busy, error, run } = useAction();

  useEffect(() => {
    api.contacts().then(setContacts).catch(() => {});
    api.tasks().then(setTasks).catch((e) => setListError(e.message));
  }, []);

  const saved = contacts.filter((c) => !c.opted_out);
  const badPhone = phone.length > 0 && phone.length !== 10;

  return (
    <>
      <section className="lead">
        <h1 className="h1">What call are you putting off?</h1>
        <p className="muted">Tell Kuroko in {meta.languages[me.language!] ?? "your language"}. It makes the call and reports back to you.</p>
      </section>

      <form className="card composer stack" onSubmit={(e) => {
        e.preventDefault();
        void run(async () => {
          const t = await api.createTask({
            request, recipient_language: lang || undefined,
            ...(contactId ? { contact_id: contactId } : { contact_name: name || undefined, contact_phone: phone || undefined }),
          });
          location.hash = `#/task/${t.id}`;
        });
      }}>
        <div className="field">
          <label htmlFor="ask">What do you need?</label>
          <textarea id="ask" className="input" value={request} onChange={(e) => setRequest(e.target.value)}
            required minLength={5} maxLength={3000} lang={me.language!.slice(0, 2)} placeholder={`e.g. ${EXAMPLES[0]}`} />
          <VoiceButton language={me.language!} onText={(t) => setRequest((r) => (r ? r + " " : "") + t)}
            enabled={meta.sarvam_ready} label="Or say it" />
        </div>
        {!request && (
          <div className="chips" role="group" aria-label="Examples">
            {EXAMPLES.map((x) => <button key={x} type="button" className="chip" onClick={() => setRequest(x)}>{x}</button>)}
          </div>
        )}

        <fieldset className="who">
          <legend className="sr-only">Who should Kuroko call?</legend>
          <h2 className="h3" aria-hidden>Who should Kuroko call?</h2>
          {saved.length > 0 && (
            <label className="field"><span>Saved contact</span>
              <select className="input" value={contactId} onChange={(e) => setContactId(e.target.value)}>
                <option value="">Someone new</option>
                {saved.map((c) => <option key={c.id} value={c.id}>{c.name} · {c.phone}</option>)}
              </select></label>
          )}
          {!contactId && (
            <div className="grid2">
              <label className="field"><span>Their name</span>
                <input className="input" value={name} onChange={(e) => setName(e.target.value)} maxLength={120} placeholder="e.g. Ravi" /></label>
              <label className="field"><span>Their phone number</span><PhoneInput value={phone} onChange={setPhone} /></label>
            </div>
          )}
          <label className="field"><span>The language they speak</span>
            <select className="input" value={lang} onChange={(e) => setLang(e.target.value)}>
              <option value="">Not sure</option>
              {Object.entries(meta.languages).map(([c, n]) => <option key={c} value={c}>{n}</option>)}
            </select></label>
        </fieldset>

        <ErrorNotice error={error} />
        <div className="row">
          <button className="btn btn-primary btn-lg" disabled={busy || request.trim().length < 5 || badPhone}>
            {busy ? "Planning…" : "Plan the call"} <Icon name="arrow" />
          </button>
          <p className="hint">{badPhone ? "The phone number needs exactly 10 digits."
            : me.approve_every_call ? "You'll see the plan first. Nothing is called until you say yes."
            : "Kuroko still asks first for new numbers, payments, bookings and personal details."}</p>
        </div>
      </form>

      <section className="stack">
        <h2 className="h2">Your calls</h2>
        <ErrorNotice error={listError} />
        {tasks === null && !listError && <p className="loading">Loading your calls</p>}
        {tasks?.length === 0 && <p className="empty">No calls yet. Your first one will show up here.</p>}
        <div className="calls">
          {tasks?.map((t) => {
            const who = t.contact.name || t.contact.phone || "Someone";
            return (
              <a key={t.id} className="call-row" href={`#/task/${t.id}`}>
                <span className="avatar sm" aria-hidden>{initials(who)}</span>
                <span className="call-row-main">
                  <b>{who}</b>
                  <span className="muted small clamp">{t.goal_for_requester || t.original_request}</span>
                </span>
                <span className="call-row-side"><StateTag state={t.state} /><small>{fmtTime(t.updated_at)}</small></span>
              </a>
            );
          })}
        </div>
      </section>
    </>
  );
}
