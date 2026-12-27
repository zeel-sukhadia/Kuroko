import { useCallback, useEffect, useRef, useState } from "react";
import type { ReactNode } from "react";
import { ApiError, Me, Meta, Notice, api, isRealCall } from "./api";
import Home from "./Home";
import Insights from "./Insights";
import Mascot from "./Mascot";
import Settings from "./Settings";
import TaskView from "./TaskView";
import { ErrorNotice, Icon, LanguageGrid, Logo, browserLanguage, fmtTime, useAction } from "./ui";

function useHashRoute() {
  const [hash, setHash] = useState(location.hash.slice(1) || "/");
  useEffect(() => {
    const on = () => { setHash(location.hash.slice(1) || "/"); window.scrollTo(0, 0); };
    addEventListener("hashchange", on);
    return () => removeEventListener("hashchange", on);
  }, []);
  return hash;
}

export default function App() {
  const [meta, setMeta] = useState<Meta | null>(null);
  const [me, setMe] = useState<Me | null | undefined>(undefined);
  const [bootError, setBootError] = useState<string | null>(null);
  const [unread, setUnread] = useState(0);
  const route = useHashRoute();

  useEffect(() => {
    api.meta().then(setMeta).catch((e) => setBootError(e.message));
    api.me().then(setMe).catch((e) => (e instanceof ApiError && e.status === 401 ? setMe(null) : setBootError(e.message)));
  }, []);

  const pollUnread = useCallback(() => {
    api.notifications().then((n) => setUnread(n.filter((x) => !x.read).length)).catch(() => {});
  }, []);
  useEffect(() => {
    if (!me) return;
    pollUnread();
    const t = setInterval(pollUnread, 15000);
    return () => clearInterval(t);
  }, [me, pollUnread]);

  const screen = route.split("/")[1] || "home"; // which screens get used: a name only, never an id
  const signedIn = !!me?.language;
  useEffect(() => { if (signedIn) api.usage("screen", screen === "inbox" ? "updates" : screen); }, [signedIn, screen]);

  if (bootError) {
    return (
      <Shell>
        <div className="notice notice-error" role="alert">{bootError}
          <button className="btn btn-sm" onClick={() => location.reload()}>Try again</button></div>
      </Shell>
    );
  }
  if (!meta || me === undefined) return <Shell><p className="loading">Loading</p></Shell>;
  if (me === null) return <Shell><Welcome meta={meta} onDone={setMe} /></Shell>;
  if (!me.language) return <Shell><Onboarding me={me} meta={meta} onDone={(m) => { setMe(m); window.scrollTo(0, 0); }} /></Shell>;

  let page;
  if (route.startsWith("/task/")) page = <TaskView key={route} id={route.slice(6)} me={me} meta={meta} />;
  else if (route === "/updates" || route === "/inbox") page = <Updates onRead={() => setUnread(0)} />;
  else if (route === "/settings") page = <Settings me={me} meta={meta} onChange={setMe} />;
  else if (route === "/kuroko") page = <Mascot key={me.id} me={me} />;
  else if (route === "/insights" && me.owner) page = <Insights meta={meta} />;
  else page = <Home me={me} meta={meta} />;

  return (
    <Shell nav={<Nav route={route} unread={unread} owner={!!me.owner} />}
      note={meta.llm_mode === "mock" ? "Offline practice mode: replies are canned, not from Sarvam 105B." : undefined}>
      {page}
    </Shell>
  );
}

function Shell({ children, nav, note }: { children: ReactNode; nav?: ReactNode; note?: string }) {
  return (
    <div className="app">
      <div className="curtain" aria-hidden />
      <header className="top">
        <a className="brand" href="#/" aria-label="Kuroko home"><Logo size={34} /><span>Kuroko</span></a>
        {nav}
      </header>
      {note && <p className="devnote" role="note">{note}</p>}
      <main className="page">{children}</main>
    </div>
  );
}

function Nav({ route, unread, owner }: { route: string; unread: number; owner: boolean }) {
  const cur = (on: boolean) => (on ? "page" : undefined);
  return (
    <nav className="nav" aria-label="Main">
      <a href="#/" aria-current={cur(route === "/" || route.startsWith("/task/"))}><Icon name="phone" /><span>Calls</span></a>
      <a href="#/updates" aria-current={cur(route === "/updates" || route === "/inbox")}>
        <Icon name="bell" /><span>Updates</span>
        {unread > 0 && <b className="count" aria-label={`${unread} unread`}>{unread}</b>}
      </a>
      <a href="#/kuroko" aria-current={cur(route === "/kuroko")}><Icon name="buddy" /><span>Kuroko</span></a>
      {owner && <a href="#/insights" aria-current={cur(route === "/insights")}><Icon name="chart" /><span>Insights</span></a>}
      <a href="#/settings" aria-current={cur(route === "/settings")}><Icon name="sliders" /><span>Settings</span></a>
    </nav>
  );
}

function Welcome({ meta, onDone }: { meta: Meta; onDone: (m: Me) => void }) {
  const [auth, setAuth] = useState<null | "login" | "register">(null);
  const guest = useAction();
  const real = isRealCall(meta.telephony_mode) ? meta.real_calls_per_user : 0; // real calls an account gets
  return (
    <>
      <section className="hero">
        <span className="hero-kanji" lang="ja" aria-hidden>黒子</span>
        <Logo size={128} hero />
        <p className="kicker">Your calls, made for you</p>
        <h1 className="display">You speak your language.<br />Kuroko speaks theirs.</h1>
        <p className="lede">Kuroko is an AI assistant that makes phone calls for you. It talks to the other person in their language and tells you the answer in yours.</p>
        <div className="row center">
          <button className="btn btn-primary btn-lg" disabled={guest.busy}
            onClick={() => void guest.run(async () => onDone(await api.guest()))}>
            {guest.busy ? "Opening…" : "Try it now"} <Icon name="arrow" />
          </button>
          <button className="btn btn-lg" onClick={() => setAuth(auth ? null : "login")} aria-expanded={!!auth}>Sign in</button>
        </div>
        {real > 0 ? (
          <ul className="ways">
            <li><b>Try it now</b><span>No sign-up. Kuroko runs a rehearsal call, so you see every step, but no real phone rings.</span></li>
            <li><b>With a free account</b><span>Kuroko calls the real phone number. You get {real} real {real === 1 ? "call" : "calls"}.{" "}
              <button type="button" className="linklike" onClick={() => setAuth("register")}>Create an account</button></span></li>
          </ul>
        ) : <p className="hint">No sign-up needed to try it.</p>}
        <ErrorNotice error={guest.error} />
      </section>

      {auth && <AuthCard mode={auth} setMode={setAuth} onDone={onDone} />}

      <section className="how" aria-label="How it works">
        <article className="card how-step"><b lang="ja" aria-hidden>一</b><h2 className="h3">Tell Kuroko</h2>
          <p className="muted">Say or type what you need, in your own language.</p></article>
        <article className="card how-step"><b lang="ja" aria-hidden>二</b><h2 className="h3">Kuroko makes the call</h2>
          <p className="muted">It speaks their language and keeps asking until the answer is clear.</p></article>
        <article className="card how-step"><b lang="ja" aria-hidden>三</b><h2 className="h3">You get the answer</h2>
          <p className="muted">A short report in your language: what's confirmed, and what isn't.</p></article>
      </section>

      <section className="card story">
        <p className="kicker">Why “Kuroko”?</p>
        <p><i lang="ja-Latn">Kuroko</i> (<span lang="ja">黒子</span>) is the Japanese word for a helper who works behind the scenes. This app is that helper for your phone calls: it makes the call, asks your questions, and brings you the answer.</p>
      </section>

      <ul className="trust">
        <li><Icon name="check" size={16} /> Always says it's an AI assistant</li>
        <li><Icon name="check" size={16} /> Asks you before it calls</li>
        <li><Icon name="check" size={16} /> Stops if the other person asks</li>
      </ul>
      <p className="credit">Built with Sarvam AI: Saaras, Sarvam 105B, Sarvam Prism, Bulbul and Mayura.</p>
    </>
  );
}

function AuthCard({ mode, setMode, onDone }: {
  mode: "login" | "register"; setMode: (m: "login" | "register") => void; onDone: (m: Me) => void;
}) {
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [name, setName] = useState("");
  const { busy, error, run } = useAction();
  const ref = useRef<HTMLFormElement>(null);
  useEffect(() => { // bring the form into view and put the cursor in its first box: nothing to hunt for
    ref.current?.scrollIntoView({ block: "nearest", behavior: "smooth" });
    ref.current?.querySelector("input")?.focus({ preventScroll: true });
  }, [mode]);
  const register = mode === "register";
  return (
    <form ref={ref} className="card narrow stack" onSubmit={(e) => {
      e.preventDefault();
      void run(async () => onDone(register ? await api.register(email, password, name) : await api.login(email, password)));
    }}>
      <h2 className="h2">{register ? "Create your account" : "Sign in"}</h2>
      {register && (
        <label className="field"><span>Your name</span>
          <input className="input" value={name} onChange={(e) => setName(e.target.value)} autoComplete="name" required maxLength={100} />
          <small className="hint">Kuroko says it's calling on your behalf.</small></label>
      )}
      <label className="field"><span>Email</span>
        <input className="input" type="email" value={email} onChange={(e) => setEmail(e.target.value)} autoComplete="email" required /></label>
      <label className="field"><span>Password{register && " (8 or more characters)"}</span>
        <input className="input" type="password" minLength={8} value={password} onChange={(e) => setPassword(e.target.value)}
          autoComplete={register ? "new-password" : "current-password"} required /></label>
      <ErrorNotice error={error} />
      <div className="row">
        <button className="btn btn-primary" disabled={busy}>{register ? "Create account" : "Sign in"}</button>
        <button type="button" className="btn btn-quiet" onClick={() => setMode(register ? "login" : "register")}>
          {register ? "I already have an account" : "New here? Create an account"}
        </button>
      </div>
    </form>
  );
}

function Onboarding({ me, meta, onDone }: { me: Me; meta: Meta; onDone: (m: Me) => void }) {
  const [lang, setLang] = useState<string | null>(() => browserLanguage(meta.languages));
  const [name, setName] = useState(me.display_name);
  const { busy, error, run } = useAction();
  return (
    <form className="card narrow stack" onSubmit={(e) => e.preventDefault()}>
      <p className="kicker">Before your first call</p>
      <h1 className="h1">Which language do you speak?</h1>
      <p className="muted">Kuroko listens to you and reports back in this language. You can change it later.</p>
      <LanguageGrid languages={meta.languages} value={lang} onChange={setLang} />
      <label className="field"><span>Your name</span>
        <input className="input" value={name} onChange={(e) => setName(e.target.value)} maxLength={100} autoComplete="name" placeholder="e.g. Asha" />
        <small className="hint">Kuroko tells the other person it's calling on your behalf.</small></label>
      <ErrorNotice error={error} />
      <button className="btn btn-primary btn-lg" disabled={!lang || busy} onClick={() => void run(async () => onDone(await api.updateMe({
        language: lang, display_name: name.trim(), timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
      })))}>Continue <Icon name="arrow" /></button>
    </form>
  );
}

function Updates({ onRead }: { onRead: () => void }) {
  const [items, setItems] = useState<Notice[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    api.notifications().then((n) => { setItems(n); return api.markRead(); }).then(onRead).catch((e) => setError(e.message));
  }, [onRead]);
  return (
    <>
      <section className="lead">
        <p className="jp" lang="ja" aria-hidden>通知</p>
        <h1 className="h1">Updates</h1>
        <p className="muted">Finished calls, answers, and anything that needs your OK.</p>
      </section>
      <ErrorNotice error={error} />
      {items === null && !error && <p className="loading">Loading</p>}
      {items?.length === 0 && <p className="empty">Nothing yet. Updates appear here once Kuroko makes a call.</p>}
      <div className="calls">
        {items?.map((n) => (
          <a key={n.id} className="update-row" data-unread={!n.read} href={n.task_id ? `#/task/${n.task_id}` : "#/updates"}>
            <b>{n.title}</b>
            <span className="muted clamp">{n.body}</span>
            <small>{fmtTime(n.created_at)}</small>
          </a>
        ))}
      </div>
    </>
  );
}
