import { useCallback, useEffect, useRef, useState } from "react";
import { Me, api } from "./api";
import type { Accessory, Action, Kuroko, Look } from "./mascot/scene";
import { Icon, Logo } from "./ui";

// Kuroko's hello in each language it can call in. The backend speaks the same lines with Bulbul.
const HELLO: Record<string, [string, string]> = {
  "en-IN": ["Hello!", "English"], "hi-IN": ["नमस्ते!", "Hindi"], "gu-IN": ["નમસ્તે!", "Gujarati"],
  "ta-IN": ["வணக்கம்!", "Tamil"], "te-IN": ["నమస్కారం!", "Telugu"], "kn-IN": ["ನಮಸ್ಕಾರ!", "Kannada"],
  "ml-IN": ["നമസ്കാരം!", "Malayalam"], "mr-IN": ["नमस्कार!", "Marathi"], "bn-IN": ["নমস্কার!", "Bengali"],
  "pa-IN": ["ਸਤ ਸ੍ਰੀ ਅਕਾਲ!", "Punjabi"], "od-IN": ["ନମସ୍କାର!", "Odia"],
};
const COLOURS = [
  { name: "Persimmon", value: "#ee6a2f", at: 0 }, { name: "Leaf", value: "#4fb06a", at: 5 },
  { name: "Sky", value: "#5aa9e6", at: 15 }, { name: "Wisteria", value: "#a48be0", at: 30 },
  { name: "Gold", value: "#e0b34a", at: 50 },
];
const WEAR: { id: Accessory; name: string; at: number }[] = [
  { id: "none", name: "Nothing", at: 0 }, { id: "headset", name: "Headset", at: 10 }, { id: "scarf", name: "Scarf", at: 20 },
  { id: "glasses", name: "Glasses", at: 35 }, { id: "hat", name: "Party hat", at: 60 },
];
const LEVELS: [number, string][] = [[0, "New friend"], [10, "Friend"], [30, "Good friend"], [60, "Best friend"]];
const MOVES: { id: Action; name: string; say?: string }[] = [
  { id: "wave", name: "Wave" }, { id: "bow", name: "Bow" }, { id: "dance", name: "Dance" }, { id: "spin", name: "Spin" },
];
const ROUND_SECONDS = 30;
const CALL_POINTS = 10;   // for every real call Kuroko finishes for you
const VISIT_POINTS = 5;   // for the first visit of each day

interface Buddy { points: number; look: Look; best: number; day: string; streak: number; calls: number; sound: boolean }
const FRESH: Buddy = { points: 0, look: { accent: COLOURS[0].value, accessory: "none" }, best: 0, day: "", streak: 0, calls: 0, sound: true };

function load(key: string): Buddy {
  try {
    return { ...FRESH, ...JSON.parse(localStorage.getItem(key) || "{}") };
  } catch {
    return FRESH;
  }
}
const today = () => new Date().toLocaleDateString("en-CA");
const yesterday = () => new Date(Date.now() - 86400000).toLocaleDateString("en-CA");

export default function Mascot({ me }: { me: Me }) {
  const key = `kuroko_buddy_${me.id}`;
  const [buddy, setBuddy] = useState<Buddy>(() => load(key));
  const [say, setSay] = useState<{ text: string; note?: string; lang?: string } | null>(null);
  const [game, setGame] = useState<{ left: number; score: number } | null>(null);
  const [result, setResult] = useState<number | null>(null);
  const [failed, setFailed] = useState(false);
  const canvas = useRef<HTMLCanvasElement>(null);
  const kuroko = useRef<Kuroko | null>(null);
  const live = useRef({ buddy, game: null as { endsAt: number; score: number; ringing: boolean } | null, lastPoint: 0 });
  const timers = useRef<{ say?: number; ring?: number; tick?: number }>({});
  const voices = useRef(new Map<string, HTMLAudioElement>());
  live.current.buddy = buddy;

  const update = useCallback((change: (b: Buddy) => Buddy) => {
    setBuddy((b) => {
      const next = change(b);
      try { localStorage.setItem(key, JSON.stringify(next)); } catch { /* private mode: it still works for this visit */ }
      return next;
    });
  }, [key]);

  const speak = useCallback((text: string, note?: string, lang?: string) => {
    setSay({ text, note, lang });
    clearTimeout(timers.current.say);
    timers.current.say = window.setTimeout(() => setSay(null), 2800);
  }, []);

  const hello = useCallback((code?: string) => {
    const codes = Object.keys(HELLO);
    const lang = code && HELLO[code] ? code : codes[Math.floor(Math.random() * codes.length)];
    speak(HELLO[lang][0], HELLO[lang][1], lang.slice(0, 2));
    if (!live.current.buddy.sound) return;
    let a = voices.current.get(lang);
    if (!a) voices.current.set(lang, (a = new Audio(api.kurokoHelloUrl(lang))));
    a.currentTime = 0;
    a.play().catch(() => { /* no sound is fine: the greeting is on screen */ });
  }, [speak]);

  /** A point for playing, at most one a second so it has to be earned. */
  const earn = useCallback(() => {
    const now = Date.now();
    if (now - live.current.lastPoint < 1000) return;
    live.current.lastPoint = now;
    update((b) => ({ ...b, points: b.points + 1 }));
  }, [update]);

  // ---- the game: the phone rings, tap Kuroko to pick up before it stops

  const ringLater = useCallback(() => {
    clearTimeout(timers.current.ring);
    timers.current.ring = window.setTimeout(() => {
      const g = live.current.game;
      if (!g) return;
      g.ringing = true;
      kuroko.current?.setRinging(true);
      timers.current.ring = window.setTimeout(() => {   // nobody picked up: it stops, and rings again soon
        g.ringing = false;
        kuroko.current?.setRinging(false);
        ringLater();
      }, 1500);
    }, 500 + Math.random() * 1100);
  }, []);

  const endGame = useCallback(() => {
    const g = live.current.game;
    live.current.game = null;
    clearTimeout(timers.current.ring);
    clearInterval(timers.current.tick);
    kuroko.current?.setRinging(false);
    setGame(null);
    if (!g) return;
    setResult(g.score);
    update((b) => ({ ...b, points: b.points + g.score, best: Math.max(b.best, g.score) }));
    if (g.score) kuroko.current?.play("dance");
  }, [update]);

  const startGame = useCallback(() => {
    live.current.game = { endsAt: Date.now() + ROUND_SECONDS * 1000, score: 0, ringing: false };
    setResult(null);
    setGame({ left: ROUND_SECONDS, score: 0 });
    canvas.current?.scrollIntoView({ block: "center", behavior: "smooth" });  // on a phone the button sits below the stage
    speak("Ready!", "Tap me when the phone rings");
    ringLater();
    clearInterval(timers.current.tick);
    timers.current.tick = window.setInterval(() => {
      const g = live.current.game;
      if (!g) return;
      const left = Math.max(0, Math.ceil((g.endsAt - Date.now()) / 1000));
      setGame({ left, score: g.score });
      if (!left) endGame();
    }, 250);
  }, [endGame, ringLater, speak]);

  // ---- touch

  const handlers = useRef({ onPoke: () => {}, onPet: () => {}, onWake: () => {} });
  handlers.current = {
    onPoke() {
      const g = live.current.game;
      if (g) {
        if (!g.ringing) { kuroko.current?.play("poke"); return; }
        g.ringing = false;
        g.score += 1;
        kuroko.current?.setRinging(false);
        kuroko.current?.play("pickup");
        setGame({ left: Math.max(0, Math.ceil((g.endsAt - Date.now()) / 1000)), score: g.score });
        ringLater();
        return;
      }
      kuroko.current?.play("poke");
      hello();
      earn();
    },
    onPet() {
      if (live.current.game) return;
      kuroko.current?.play("happy");
      speak("That feels nice.");
      earn();
    },
    onWake() { speak("Oh! I'm awake."); },
  };

  // ---- the 3D scene loads on its own, so the rest of the app stays light

  useEffect(() => {
    let gone = false;
    import("./mascot/scene").then(({ createKuroko }) => {
      if (gone || !canvas.current) return;
      try {
        kuroko.current = createKuroko(canvas.current, live.current.buddy.look, {
          onPoke: () => handlers.current.onPoke(), onPet: () => handlers.current.onPet(), onWake: () => handlers.current.onWake(),
        });
      } catch {
        setFailed(true);   // no WebGL on this device
      }
    }).catch(() => setFailed(true));
    const t = timers.current;
    return () => {
      gone = true;
      clearTimeout(t.say); clearTimeout(t.ring); clearInterval(t.tick);
      live.current.game = null;
      kuroko.current?.dispose();
      kuroko.current = null;
    };
  }, []);
  useEffect(() => { kuroko.current?.setLook(buddy.look); }, [buddy.look]);

  // ---- points that come from using the app: a visit a day, and every call Kuroko finishes for you

  useEffect(() => {
    const first = load(key);
    const greet = window.setTimeout(() => {
      const [word] = HELLO[me.language ?? "en-IN"] ?? HELLO["en-IN"];
      speak(me.display_name ? `${word.replace("!", ",")} ${me.display_name}!` : word, undefined, (me.language ?? "en").slice(0, 2));
      kuroko.current?.play("wave");
    }, 700);
    if (first.day !== today()) {
      update((b) => ({ ...b, day: today(), streak: b.day === yesterday() ? b.streak + 1 : 1, points: b.points + VISIT_POINTS }));
    }
    api.tasks().then((tasks) => {
      const done = tasks.filter((t) => t.state === "COMPLETED" || t.state === "WAITING_FOLLOW_UP").length;
      update((b) => (done > b.calls ? { ...b, calls: done, points: b.points + (done - b.calls) * CALL_POINTS } : b));
    }).catch(() => {});
    return () => clearTimeout(greet);
  }, [key, me.display_name, me.language, speak, update]);

  const level = [...LEVELS].reverse().find(([at]) => buddy.points >= at)!;
  const next = [...COLOURS.map((c) => ({ at: c.at, name: `${c.name} colour` })), ...WEAR.map((w) => ({ at: w.at, name: w.name }))]
    .filter((u) => u.at > buddy.points).sort((a, b) => a.at - b.at)[0];
  const from = next ? Math.max(0, ...[...COLOURS, ...WEAR].map((u) => u.at).filter((at) => at <= buddy.points)) : 0;
  const filled = next ? Math.round(((buddy.points - from) / (next.at - from)) * 100) : 100;

  function move(m: Action) {
    if (game) return;
    kuroko.current?.play(m);
    api.usage("mascot", m);
    if (m === "wave") hello(me.language ?? undefined);
    if (m === "bow") speak("At your service.");
    earn();
  }

  return (
    <>
      <section className="lead">
        <p className="jp" lang="ja" aria-hidden>黒子</p>
        <h1 className="h1">Kuroko</h1>
        <p className="muted">Your helper, off duty. Tap it, stroke its head, or drag to spin it around.</p>
      </section>

      <div className="buddy">
        <section className="card buddy-stage" data-ringing={game ? true : undefined}>
          {failed ? (
            <div className="buddy-flat"><Logo size={140} hero /><p className="hint">This device can't show 3D, so here is Kuroko's portrait.</p></div>
          ) : (
            <canvas ref={canvas} className="buddy-canvas" role="img"
              aria-label="Kuroko, a small helper in a black hood and veil. Tap it, stroke its head or drag to turn it." />
          )}
          <p className="buddy-say" role="status" aria-live="polite" data-on={say ? true : undefined}>
            {say && <><b lang={say.lang}>{say.text}</b>{say.note && <small>{say.note}</small>}</>}
          </p>
          {game && <p className="buddy-score"><span>{game.left}s</span><b>{game.score}</b><span>answered</span></p>}
          <div className="buddy-moves">
            {MOVES.map((m) => <button key={m.id} className="btn btn-sm" disabled={!!game || failed} onClick={() => move(m.id)}>{m.name}</button>)}
            <button className="btn btn-sm buddy-sound" aria-pressed={buddy.sound} title="Kuroko says hello out loud (Bulbul)"
              onClick={() => update((b) => ({ ...b, sound: !b.sound }))}>
              <Icon name="volume" size={16} /> {buddy.sound ? "Voice on" : "Voice off"}
            </button>
          </div>
        </section>

        <div className="stack">
          <section className="card stack-sm">
            <p className="kicker">Friendship</p>
            <h2 className="h3">{level[1]} · {buddy.points} points</h2>
            <div className="meter" role="progressbar" aria-valuemin={0} aria-valuemax={100} aria-valuenow={filled}
              aria-label="Progress to the next unlock"><span style={{ width: `${filled}%` }} /></div>
            <p className="hint">{next ? `${next.at - buddy.points} more to unlock: ${next.name}.` : "Everything is unlocked."}</p>
            <ul className="pills">
              <li>{buddy.streak} day{buddy.streak === 1 ? "" : "s"} in a row</li>
              <li>{buddy.calls} call{buddy.calls === 1 ? "" : "s"} finished</li>
            </ul>
            <p className="hint">Playing earns 1 point, a visit each day {VISIT_POINTS}, and every call Kuroko finishes for you {CALL_POINTS}.</p>
          </section>

          <section className="card stack-sm">
            <p className="kicker">Play</p>
            <h2 className="h3">Pick up the phone</h2>
            <p className="hint">The phone rings beside Kuroko. Tap Kuroko before it stops. You have {ROUND_SECONDS} seconds.</p>
            {result != null && !game && <p role="status"><b>{result} answered.</b> {result >= buddy.best && result > 0 ? "That's your best!" : `Your best is ${buddy.best}.`}</p>}
            <div className="row">
              {game
                ? <button className="btn btn-sm" onClick={endGame}>Stop</button>
                : <button className="btn btn-primary btn-sm" disabled={failed} onClick={startGame}>{result == null ? "Start" : "Play again"}</button>}
              {buddy.best > 0 && !game && result == null && <span className="hint">Best: {buddy.best}</span>}
            </div>
          </section>

          <section className="card stack">
            <div className="stack-sm">
              <p className="kicker">Dress up</p>
              <h2 className="h3">Colour</h2>
              <div className="swatches">
                {COLOURS.map((c) => {
                  const locked = buddy.points < c.at;
                  return (
                    <button key={c.value} className="swatch" style={{ ["--c" as string]: c.value }} disabled={locked}
                      aria-pressed={buddy.look.accent === c.value} aria-label={locked ? `${c.name}, unlocks at ${c.at} points` : c.name}
                      title={locked ? `Unlocks at ${c.at} points` : c.name}
                      onClick={() => update((b) => ({ ...b, look: { ...b.look, accent: c.value } }))}>
                      {locked && <span aria-hidden>{c.at}</span>}
                    </button>
                  );
                })}
              </div>
            </div>
            <div className="stack-sm">
              <h2 className="h3">Wearing</h2>
              <div className="wear">
                {WEAR.map((w) => {
                  const locked = buddy.points < w.at;
                  return (
                    <button key={w.id} className="wear-item" disabled={locked} aria-pressed={buddy.look.accessory === w.id}
                      onClick={() => update((b) => ({ ...b, look: { ...b.look, accessory: w.id } }))}>
                      {w.name}{locked && <small>{w.at} points</small>}
                    </button>
                  );
                })}
              </div>
            </div>
          </section>
        </div>
      </div>
    </>
  );
}
