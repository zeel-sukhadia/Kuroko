import { useEffect, useState } from "react";
import { Me, WhatsApp, WhatsAppLink, api } from "./api";
import { ErrorNotice, useAction } from "./ui";

/** Connect a WhatsApp number to this account. Nobody types a number: Kuroko reads it from the message they send.
 *  untilLinked: on the home screen, where the card goes away once a number is connected. */
export default function WhatsAppCard({ me, untilLinked = false }: { me: Me; untilLinked?: boolean }) {
  const [wa, setWa] = useState<WhatsApp | null>(null);
  const [link, setLink] = useState<WhatsAppLink | null>(null);
  const [justLinked, setJustLinked] = useState(false);
  const { busy, error, run } = useAction();

  useEffect(() => { api.whatsapp().then(setWa).catch(() => {}); }, []);
  useEffect(() => { // the message is sent in another app: look for the result until the code runs out
    if (!link) return;
    const t = setInterval(() => {
      if (Date.now() > Date.parse(link.expires_at)) { setLink(null); return; }
      if (document.hidden) return;
      api.whatsapp().then((w) => {
        setWa(w);
        if (w.linked) { setLink(null); setJustLinked(true); }
      }).catch(() => {});
    }, 3000);
    return () => clearInterval(t);
  }, [link]);

  if (!wa?.enabled || (untilLinked && wa.linked && !justLinked)) return null;
  const outside = { target: "_blank", rel: "noreferrer" };
  return (
    <section className="card stack">
      <h2 className="h3">Kuroko on WhatsApp</h2>
      {me.guest ? (
        <p className="muted small">Create an account first. Then you can ask for calls and get the answers in WhatsApp.</p>
      ) : wa.linked ? (
        <>
          <p className="muted small" role="status">Connected{wa.phone && ` to ${wa.phone}`}. Ask for a call in the chat and the answer comes back there.</p>
          <div className="row">
            <a className="btn" href={wa.chat_url!} {...outside}>Open the chat</a>
            {!untilLinked && <button className="btn btn-quiet" disabled={busy}
              onClick={() => void run(async () => setWa(await api.whatsappUnlink()))}>Disconnect</button>}
          </div>
        </>
      ) : link ? (
        <>
          <p className="muted small">WhatsApp opens with a message ready. Send it exactly as it is. It works once, for 10 minutes, so don't share it.</p>
          <div className="row"><a className="btn btn-primary" href={link.link_url} {...outside}>Open WhatsApp</a></div>
          <p className="hint" role="status">Waiting for your message…</p>
        </>
      ) : (
        <>
          <p className="muted small">Ask for a call in a WhatsApp chat, approve it there, and get the answer there. No need to keep Kuroko open.</p>
          {wa.test_number && <p className="hint">This is a test number: it only answers phones that Kuroko's owner has added.</p>}
          <div className="row"><button className="btn btn-primary" disabled={busy}
            onClick={() => void run(async () => setLink(await api.whatsappLink()))}>Continue on WhatsApp</button></div>
        </>
      )}
      <ErrorNotice error={error} />
    </section>
  );
}
