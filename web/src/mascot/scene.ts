// The 3D Kuroko: a small stage helper in a black hood and veil, built from simple shapes.
// It is drawn with three.js and moved by hand-written poses (no model file, no animation clips).
import {
  AmbientLight, BoxGeometry, CanvasTexture, CapsuleGeometry, CircleGeometry, Color, ConeGeometry, CylinderGeometry,
  DirectionalLight, ExtrudeGeometry, Group, HemisphereLight, LatheGeometry, Mesh, MeshBasicMaterial,
  MeshStandardMaterial, Object3D, PerspectiveCamera, PointLight, Raycaster, Scene, Shape, SphereGeometry,
  TorusGeometry, Vector2, WebGLRenderer,
} from "three";

export type Action = "poke" | "happy" | "wave" | "bow" | "dance" | "spin" | "answer" | "pickup";
export type Accessory = "none" | "headset" | "scarf" | "glasses" | "hat";
export interface Look { accent: string; accessory: Accessory }
export interface Events {
  onPoke: () => void;   // a quick tap on Kuroko
  onPet: () => void;    // a stroke across its head
  onWake: () => void;   // touched while dozing
}
export interface Kuroko {
  setLook: (look: Look) => void;
  play: (action: Action) => void;
  setRinging: (on: boolean) => void;
  dispose: () => void;
}

const DURATION: Record<Action, number> = {
  poke: 0.6, happy: 1.3, wave: 1.9, bow: 1.7, dance: 3.2, spin: 1.1, answer: 2.8, pickup: 0.7,
};
const SLEEP_AFTER = 28; // seconds without a touch before Kuroko dozes off

function glow(inner: string, outer: string) {
  const c = document.createElement("canvas");
  c.width = c.height = 128;
  const g = c.getContext("2d")!;
  const fill = g.createRadialGradient(64, 64, 0, 64, 64, 64);
  fill.addColorStop(0, inner);
  fill.addColorStop(1, outer);
  g.fillStyle = fill;
  g.fillRect(0, 0, 128, 128);
  return new CanvasTexture(c);
}

function roundedPlate(w: number, h: number, r: number, depth: number) {
  const s = new Shape();
  const x = -w / 2, y = -h / 2;
  s.moveTo(x + r, y);
  s.lineTo(x + w - r, y); s.quadraticCurveTo(x + w, y, x + w, y + r);
  s.lineTo(x + w, y + h - r); s.quadraticCurveTo(x + w, y + h, x + w - r, y + h);
  s.lineTo(x + r, y + h); s.quadraticCurveTo(x, y + h, x, y + h - r);
  s.lineTo(x, y + r); s.quadraticCurveTo(x, y, x + r, y);
  return new ExtrudeGeometry(s, { depth, bevelEnabled: true, bevelSize: 0.012, bevelThickness: 0.012, bevelSegments: 3 });
}

export function createKuroko(canvas: HTMLCanvasElement, look: Look, events: Events): Kuroko {
  const renderer = new WebGLRenderer({ canvas, antialias: true, alpha: true });
  renderer.setPixelRatio(Math.min(devicePixelRatio || 1, 2));
  const scene = new Scene();
  const camera = new PerspectiveCamera(30, 1, 0.1, 50);

  scene.add(new AmbientLight(0xffffff, 0.35));
  scene.add(new HemisphereLight(0xfff1e0, 0x15151c, 1.1));
  const key = new DirectionalLight(0xffffff, 2.2);
  key.position.set(2.2, 4, 4.5);
  scene.add(key);
  const rim = new PointLight(0xee6a2f, 26, 12);   // the stage light behind it: this is what outlines a black figure
  rim.position.set(-2.1, 2.4, -2.4);
  scene.add(rim);
  const cool = new PointLight(0x8fbcff, 14, 12);
  cool.position.set(2.4, 1.6, -2);
  scene.add(cool);

  // Black cloth is drawn as a dark blue-grey, or it would have no shading at all.
  const cloth = new MeshStandardMaterial({ color: 0x24242e, roughness: 0.55, metalness: 0.05 });
  const glove = new MeshStandardMaterial({ color: 0x40404e, roughness: 0.5 });
  const hoodRim = new MeshStandardMaterial({ color: 0x30303c, roughness: 0.5 });
  const veilMat = new MeshStandardMaterial({ color: 0x3d3d49, roughness: 0.35, metalness: 0.1 });
  const eyeMat = new MeshBasicMaterial({ color: 0xf4efe6 });
  const accent = new MeshStandardMaterial({ color: look.accent, roughness: 0.45, emissive: look.accent, emissiveIntensity: 0.25 });
  const voiceMat = new MeshBasicMaterial({ color: look.accent });
  const gold = new MeshStandardMaterial({ color: 0xe0b34a, roughness: 0.3, metalness: 0.6 });
  const dark = new MeshStandardMaterial({ color: 0x15151a, roughness: 0.4 });
  const screen = new MeshBasicMaterial({ color: 0x4fb06a });

  const rig = new Group();   // turned by dragging
  const body = new Group();  // hops, squashes, leans
  rig.add(body);
  scene.add(rig);

  const add = (parent: Object3D, mesh: Object3D, x = 0, y = 0, z = 0) => { mesh.position.set(x, y, z); parent.add(mesh); return mesh; };

  // Robe: short and round, so the head is the biggest thing about it.
  const profile = [[0, 0], [0.56, 0], [0.66, 0.07], [0.69, 0.28], [0.64, 0.52], [0.52, 0.76], [0.36, 0.92], [0, 0.99]]
    .map(([x, y]) => new Vector2(x, y));
  add(body, new Mesh(new LatheGeometry(profile, 56), cloth));
  const sash = add(body, new Mesh(new TorusGeometry(0.655, 0.042, 12, 56), accent), 0, 0.46, 0);
  sash.rotation.x = Math.PI / 2;
  sash.scale.z = 1.9;

  // Head: a round hood, the opening around the face, and the veil that hides it.
  const head = new Group();   // turns about the neck
  add(body, head, 0, 0.9, 0);
  const H = 0.48;             // height of the head's centre above the neck
  add(head, new Mesh(new SphereGeometry(0.56, 48, 36), cloth), 0, H, 0);
  const rimRing = add(head, new Mesh(new TorusGeometry(0.385, 0.05, 12, 48), hoodRim), 0, H, 0.4);
  rimRing.scale.set(1, 0.86, 0.7);
  const band = add(head, new Mesh(new TorusGeometry(0.5, 0.036, 12, 56), accent), 0, H + 0.27, 0);
  band.rotation.x = Math.PI / 2;
  band.scale.z = 1.5;
  for (const side of [-1, 1]) {  // the knot's two tails at the back
    const tail = add(head, new Mesh(new BoxGeometry(0.085, 0.3, 0.02), accent), side * 0.08, H + 0.13, -0.53);
    tail.rotation.set(0.3, 0, side * 0.32);
  }
  const veil = add(head, new Mesh(roundedPlate(0.56, 0.4, 0.09, 0.05), veilMat), 0, H - 0.02, 0.5);
  veil.rotation.x = -0.03;
  const EYE = { x: 0.135, y: H + 0.045, z: 0.585 };
  const eyeGeo = new SphereGeometry(0.068, 22, 16);
  const eyes = [-1, 1].map((side) => {
    const e = add(head, new Mesh(eyeGeo, eyeMat), side * EYE.x, EYE.y, EYE.z) as Mesh;
    e.scale.z = 0.3;
    return e;
  });
  const voice = [-1, 0, 1].map((i) => add(head, new Mesh(new BoxGeometry(0.036, 0.05, 0.02), voiceMat), i * 0.062, H - 0.12, 0.578) as Mesh);

  // Arms: short, gloved, and turning about the shoulders.
  const arms = [-1, 1].map((side) => {
    const arm = new Group();
    add(body, arm, side * 0.5, 0.8, 0.06);
    add(arm, new Mesh(new CapsuleGeometry(0.09, 0.2, 6, 14), cloth), 0, -0.15, 0);
    add(arm, new Mesh(new SphereGeometry(0.115, 22, 16), glove), 0, -0.36, 0);
    return arm;
  });
  const [armL, armR] = arms;

  // Things to wear. All are built once and shown or hidden.
  const wear: Record<Exclude<Accessory, "none">, Group> = { headset: new Group(), scarf: new Group(), glasses: new Group(), hat: new Group() };
  add(wear.headset, new Mesh(new TorusGeometry(0.6, 0.03, 10, 44, Math.PI), dark), 0, H, 0);
  for (const side of [-1, 1]) {
    const cup = add(wear.headset, new Mesh(new CylinderGeometry(0.12, 0.12, 0.08, 26), dark), side * 0.59, H - 0.02, 0);
    cup.rotation.z = Math.PI / 2;
    const ring = add(wear.headset, new Mesh(new TorusGeometry(0.09, 0.018, 8, 26), accent), side * 0.635, H - 0.02, 0);
    ring.rotation.y = Math.PI / 2;
  }
  const boom = add(wear.headset, new Mesh(new CylinderGeometry(0.014, 0.014, 0.5, 8), dark), -0.5, H - 0.17, 0.24);
  boom.rotation.set(1.05, 0, 0.4);
  add(wear.headset, new Mesh(new SphereGeometry(0.045, 14, 12), accent), -0.4, H - 0.29, 0.46);
  head.add(wear.headset);

  add(wear.scarf, new Mesh(new TorusGeometry(0.4, 0.095, 14, 44), accent), 0, 0.93, 0.03).rotation.x = Math.PI / 2;
  const end = add(wear.scarf, new Mesh(new BoxGeometry(0.16, 0.36, 0.05), accent), 0.22, 0.72, 0.5);
  end.rotation.set(-0.3, 0, -0.12);
  body.add(wear.scarf);

  for (const side of [-1, 1]) add(wear.glasses, new Mesh(new TorusGeometry(0.105, 0.015, 8, 30), gold), side * EYE.x, EYE.y, EYE.z + 0.02);
  const bridge = add(wear.glasses, new Mesh(new CylinderGeometry(0.011, 0.011, 0.07, 8), gold), 0, EYE.y, EYE.z + 0.02);
  bridge.rotation.z = Math.PI / 2;
  head.add(wear.glasses);

  add(wear.hat, new Mesh(new ConeGeometry(0.2, 0.44, 30), accent), 0, H + 0.74, 0);
  add(wear.hat, new Mesh(new TorusGeometry(0.19, 0.03, 8, 30), gold), 0, H + 0.53, 0).rotation.x = Math.PI / 2;
  add(wear.hat, new Mesh(new SphereGeometry(0.055, 14, 12), gold), 0, H + 0.98, 0);
  wear.hat.rotation.z = -0.1;
  head.add(wear.hat);

  // A phone that rings beside Kuroko, and the same phone held to its ear once it picks up.
  const makePhone = () => {
    const p = new Group();
    p.add(new Mesh(new BoxGeometry(0.2, 0.36, 0.035), dark));
    add(p, new Mesh(new BoxGeometry(0.16, 0.29, 0.01), screen), 0, 0.01, 0.02);
    return p;
  };
  const ringing = makePhone();
  ringing.position.set(1.05, 1.3, 0.25);
  ringing.visible = false;
  scene.add(ringing);
  const held = makePhone();
  held.scale.setScalar(0.75);
  held.position.set(0.02, -0.44, 0.1);
  held.rotation.z = Math.PI;
  held.visible = false;
  armR.add(held);

  // The floor: a pool of stage light, and a soft shadow that shrinks when Kuroko hops.
  const pool = new Mesh(new CircleGeometry(1.7, 48), new MeshBasicMaterial({ map: glow("rgba(255,255,255,.55)", "rgba(255,255,255,0)"), transparent: true, depthWrite: false, color: look.accent }));
  pool.rotation.x = -Math.PI / 2;
  scene.add(pool);
  const shadow = new Mesh(new CircleGeometry(0.85, 40), new MeshBasicMaterial({ map: glow("rgba(0,0,0,.6)", "rgba(0,0,0,0)"), transparent: true, depthWrite: false }));
  shadow.rotation.x = -Math.PI / 2;
  shadow.position.y = 0.01;
  scene.add(shadow);

  function setLook(next: Look) {
    const c = new Color(next.accent);
    accent.color.copy(c);
    accent.emissive.copy(c);
    voiceMat.color.copy(c);
    (pool.material as MeshBasicMaterial).color.copy(c);
    for (const [name, group] of Object.entries(wear)) group.visible = name === next.accessory;
  }
  setLook(look);

  // ---------------------------------------------------------------- touch

  const reduced = matchMedia("(prefers-reduced-motion: reduce)").matches;
  const ray = new Raycaster();
  const pointer = { x: 0, y: 0 };      // where the pointer is, -1..1, for the eyes to follow
  let yaw = 0, spinSpeed = 0;
  let press: { x: number; y: number; at: number; moved: number; onHead: boolean; stroke: number } | null = null;
  let lastTouch = performance.now() / 1000;
  let asleep = false;

  function hit(e: PointerEvent): "head" | "body" | null {
    const r = canvas.getBoundingClientRect();
    ray.setFromCamera(new Vector2(((e.clientX - r.left) / r.width) * 2 - 1, -((e.clientY - r.top) / r.height) * 2 + 1), camera);
    const first = ray.intersectObject(body, true)[0];
    if (!first) return null;
    return first.point.y > 0.92 ? "head" : "body";
  }
  function touched() {
    lastTouch = performance.now() / 1000;
    if (asleep) { asleep = false; events.onWake(); }
  }
  const down = (e: PointerEvent) => {
    press = { x: e.clientX, y: e.clientY, at: performance.now(), moved: 0, onHead: hit(e) === "head", stroke: 0 };
    try { canvas.setPointerCapture(e.pointerId); } catch { /* the drag still works inside the stage */ }
    touched();
  };
  const move = (e: PointerEvent) => {
    const r = canvas.getBoundingClientRect();
    pointer.x = Math.max(-1, Math.min(1, ((e.clientX - r.left) / r.width) * 2 - 1));
    pointer.y = Math.max(-1, Math.min(1, ((e.clientY - r.top) / r.height) * 2 - 1));
    if (!press) return;
    const dx = e.clientX - press.x, dy = e.clientY - press.y;
    press.x = e.clientX; press.y = e.clientY;
    press.moved += Math.abs(dx) + Math.abs(dy);
    if (press.onHead) {              // stroking the head pets it; it does not turn
      press.stroke += Math.abs(dx) + Math.abs(dy);
      if (press.stroke > 90) { press.stroke = 0; events.onPet(); }
    } else if (press.moved > 6) {    // dragging anywhere else turns it
      yaw += dx * 0.012;
      spinSpeed = dx * 0.012 * 60;
    }
  };
  const up = (e: PointerEvent) => {
    const p = press;
    press = null;
    if (p && p.moved < 8 && performance.now() - p.at < 450 && hit(e)) events.onPoke();
  };
  const cancel = () => { press = null; };
  canvas.addEventListener("pointerdown", down);
  canvas.addEventListener("pointermove", move);
  canvas.addEventListener("pointerup", up);
  canvas.addEventListener("pointercancel", cancel);

  // ---------------------------------------------------------------- poses

  let action: { name: Action; t: number } | null = null;
  let isRinging = false;
  let blinkAt = 2, blinkFor = 0;
  const pose = { armL: -0.38, armR: 0.38, armRx: 0, armLx: 0, tilt: 0, nod: 0, turn: 0, lean: 0, sway: 0, open: 1, wide: 1, talk: 0 };
  const ease = (p: number) => (p < 0.5 ? 2 * p * p : 1 - Math.pow(-2 * p + 2, 2) / 2);
  const inOut = (p: number, edge = 0.18) => Math.min(1, p / edge, (1 - p) / edge); // rises, holds, falls

  function frame(t: number, dt: number) {
    const idle = reduced ? 0 : 1;
    const want = { armL: -0.38 - Math.sin(t * 1.8) * 0.04 * idle, armR: 0.38 + Math.sin(t * 1.8) * 0.04 * idle, armRx: 0, armLx: 0,
      tilt: 0, nod: pointer.y * 0.12, turn: pointer.x * 0.3, lean: 0, sway: 0, open: 1, wide: 1, talk: 0 };
    let hop = Math.sin(t * 1.8) * 0.018 * idle, stretch = 1 + Math.sin(t * 1.8) * 0.008 * idle, twirl = 0, happy = false;

    if (!action && !asleep && !isRinging && !reduced && t - lastTouch > SLEEP_AFTER) asleep = true;
    if (asleep) { want.open = 0.06; want.nod = 0.22; want.turn = 0; hop = Math.sin(t * 0.9) * 0.012; }

    if (action) {
      action.t += dt;
      const p = Math.min(1, action.t / DURATION[action.name]);
      const beat = action.t * 8;
      switch (action.name) {
        case "poke":
          hop = Math.sin(p * Math.PI) * 0.3; stretch = 1 + Math.sin(p * Math.PI * 2) * 0.13; want.wide = 1.3;
          want.armL = -0.9; want.armR = 0.9; break;
        case "pickup":
          hop = Math.sin(p * Math.PI) * 0.14; want.armR = 2.95 * inOut(p, 0.3); want.talk = 1; happy = true; break;
        case "happy":
          happy = true; want.tilt = Math.sin(action.t * 11) * 0.09; hop = Math.abs(Math.sin(action.t * 9)) * 0.05;
          want.armL = -0.6; want.armR = 0.6; break;
        case "wave":
          want.armR = (2.45 + Math.sin(action.t * 13) * 0.32) * inOut(p); want.tilt = -0.12 * inOut(p); want.talk = 1; break;
        case "bow":
          want.lean = Math.sin(p * Math.PI) ** 2 * 0.62; want.open = p > 0.25 && p < 0.75 ? 0.08 : 1; want.turn = 0; want.nod = 0;
          want.armL = -0.2; want.armR = 0.2; break;
        case "dance":
          want.sway = Math.sin(beat) * 0.15 * inOut(p, 0.1); hop = Math.abs(Math.sin(beat)) * 0.13 * inOut(p, 0.1);
          want.armR = (1.5 + Math.sin(beat) * 0.85) * inOut(p, 0.1); want.armL = -(1.5 - Math.sin(beat) * 0.85) * inOut(p, 0.1);
          twirl = Math.sin(beat / 2) * 0.5 * inOut(p, 0.1); happy = true; break;
        case "spin":
          twirl = ease(p) * Math.PI * 2; hop = Math.sin(p * Math.PI) * 0.16; want.armL = -1.25; want.armR = 1.25; happy = true; break;
        case "answer":
          want.armR = 2.95 * inOut(p, 0.14); want.tilt = -0.1 * inOut(p, 0.14); want.talk = 1; want.turn = 0.15; break;
      }
      held.visible = (action.name === "answer" || action.name === "pickup") && p > 0.1 && p < 0.92;
      if (p >= 1) { action = null; held.visible = false; }
    }

    // Blink now and then.
    blinkAt -= dt;
    if (blinkAt < 0) { blinkFor = 0.13; blinkAt = 2.4 + Math.random() * 3; }
    if (blinkFor > 0) { blinkFor -= dt; if (want.open > 0.1) want.open = 0.08; }

    const k = 1 - Math.exp(-dt * 13);
    for (const name of Object.keys(pose) as (keyof typeof pose)[]) pose[name] += (want[name] - pose[name]) * k;

    // Turning: a dragged spin slows down, then Kuroko drifts back to face you.
    if (!press) {
      yaw += spinSpeed * dt;
      spinSpeed *= Math.exp(-dt * 3);
      if (Math.abs(spinSpeed) < 0.4) {
        const home = Math.round(yaw / (Math.PI * 2)) * Math.PI * 2;
        yaw += (home - yaw) * (1 - Math.exp(-dt * 2.2));
      }
    }
    rig.rotation.y = yaw + twirl;
    body.position.y = hop;
    body.scale.set(1 / Math.sqrt(stretch), stretch, 1 / Math.sqrt(stretch));
    body.rotation.set(pose.lean, 0, pose.sway);
    head.rotation.set(pose.nod, pose.turn, pose.tilt);
    armL.rotation.set(pose.armLx, 0, pose.armL);
    armR.rotation.set(pose.armRx, 0, pose.armR);

    const squint = happy ? 0.3 : pose.open;
    eyes.forEach((e, i) => {
      e.scale.set((happy ? 1.25 : 1) * pose.wide, Math.max(0.06, squint) * pose.wide, 0.3);
      e.position.x = (i ? 1 : -1) * EYE.x + pointer.x * 0.024;
      e.position.y = EYE.y - pointer.y * 0.014;
    });
    voice.forEach((bar, i) => {
      const talking = pose.talk > 0.05 ? 0.4 + Math.abs(Math.sin(t * (11 + i * 3) + i * 1.7)) * 1.9 * pose.talk : [0.6, 1, 0.6][i];
      bar.scale.y = talking;
    });

    ringing.visible = isRinging;
    if (isRinging) {
      ringing.rotation.z = Math.sin(t * 42) * 0.2;
      ringing.position.y = 1.3 + Math.abs(Math.sin(t * 10)) * 0.07;
    }
    const lift = Math.max(0, hop);
    shadow.scale.setScalar(1 - lift * 1.4);
    (shadow.material as MeshBasicMaterial).opacity = 1 - lift * 1.6;
  }

  // ---------------------------------------------------------------- loop

  function resize() {
    const w = canvas.clientWidth, h = canvas.clientHeight;
    if (!w || !h) return;
    renderer.setSize(w, h, false);
    camera.aspect = w / h;
    // Fit the whole figure, raised arms and party hat included, whatever shape the stage is.
    const distance = Math.max(6, 5 / camera.aspect);
    camera.position.set(0, 1.3, distance);
    camera.lookAt(0, 1.04, 0);
    camera.updateProjectionMatrix();
  }
  const watcher = new ResizeObserver(resize);
  watcher.observe(canvas);
  resize();

  let onScreen = true, raf = 0, last = performance.now();
  const seen = new IntersectionObserver(([entry]) => { onScreen = entry.isIntersecting; });
  seen.observe(canvas);
  const loop = (now: number) => {
    raf = requestAnimationFrame(loop);
    const dt = Math.min(0.05, (now - last) / 1000);
    last = now;
    if (!onScreen || document.hidden) return;  // nothing is drawn while nobody can see it
    frame(now / 1000, dt);
    renderer.render(scene, camera);
  };
  raf = requestAnimationFrame(loop);

  return {
    setLook,
    play(name) { action = { name, t: 0 }; touched(); },
    setRinging(on) { isRinging = on; if (on) touched(); },
    dispose() {
      cancelAnimationFrame(raf);
      watcher.disconnect();
      seen.disconnect();
      canvas.removeEventListener("pointerdown", down);
      canvas.removeEventListener("pointermove", move);
      canvas.removeEventListener("pointerup", up);
      canvas.removeEventListener("pointercancel", cancel);
      scene.traverse((o) => {
        const m = o as Mesh;
        if (m.geometry) m.geometry.dispose();
      });
      renderer.dispose();
    },
  };
}
