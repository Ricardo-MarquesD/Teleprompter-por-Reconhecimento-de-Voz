/**
 * Replay de rolagem: alimenta uma sequência realista de eventos de posição
 * (rajadas do ASR, jitter, pausas entre frases) no modelo novo (ScrollMotion)
 * e numa emulação do motor antigo (lerp por quadro até o topo da linha),
 * imprime métricas de suavidade e gera um SVG com posição/velocidade.
 *
 *   npm run replay:scroll            # gera .replay/scroll-replay.svg
 *
 * Roda direto no Node (type stripping), sem DOM.
 */
import { mkdirSync, writeFileSync } from "node:fs";
import { DEFAULT_SCROLL_TUNING, ScrollMotion } from "../src/teleprompter/scrollMotion.ts";

const FPS = 60;
const DURATION = 24;
const VIEWPORT = 600;
const ROW_HEIGHT = 56; // px por linha renderizada (36px * 1.55)
const WORDS_PER_ROW = 7;

type WordEvent = { t: number; word: number };

/** Gerador determinístico (mulberry32) para o replay ser reproduzível. */
function rng(seed: number) {
  return () => {
    seed |= 0;
    seed = (seed + 0x6d2b79f5) | 0;
    let r = Math.imul(seed ^ (seed >>> 15), 1 | seed);
    r = (r + Math.imul(r ^ (r >>> 7), 61 | r)) ^ r;
    return ((r ^ (r >>> 14)) >>> 0) / 4294967296;
  };
}

/** Fala ~2.6 palavras/s, frases de 8–14 palavras, pausas de 0.4–1.8 s, rajadas de 1–3 palavras. */
function speech(): WordEvent[] {
  const rand = rng(42);
  const events: WordEvent[] = [];
  let t = 0.5;
  let word = 0;
  while (t < DURATION - 3) {
    const phrase = 8 + Math.floor(rand() * 7);
    let pending = 0;
    for (let i = 0; i < phrase; i += 1) {
      t += (1 / 2.6) * (0.7 + rand() * 0.6);
      pending += 1;
      // O Vosk entrega parciais em rajadas: às vezes 2–3 palavras de uma vez.
      if (rand() < 0.55 || i === phrase - 1) {
        word += pending;
        events.push({ t: t + rand() * 0.12, word });
        pending = 0;
      }
    }
    t += 0.4 + rand() * 1.4;
  }
  return events;
}

/** scrollTop da palavra sob o ponteiro: linha + progresso horizontal na linha. */
function wordAnchor(word: number): number {
  const row = Math.floor(word / WORDS_PER_ROW);
  const within = (word % WORDS_PER_ROW) / WORDS_PER_ROW;
  return (row + within) * ROW_HEIGHT;
}

/** Topo da linha (o que o motor antigo usava como alvo). */
function lineTop(word: number): number {
  return Math.floor(word / WORDS_PER_ROW) * ROW_HEIGHT;
}

type Trace = { t: number[]; pos: number[]; vel: number[] };

function runNew(events: WordEvent[]): Trace {
  // SCROLL_TUNING='{"correctionGain":2.2}' npm run replay:scroll — para comparar ajustes.
  const overrides = JSON.parse(process.env.SCROLL_TUNING ?? "{}");
  const motion = new ScrollMotion({ ...DEFAULT_SCROLL_TUNING, ...overrides });
  motion.setBounds(0, 1e6);
  motion.snapTo(0);
  const trace: Trace = { t: [], pos: [], vel: [] };
  let next = 0;
  for (let i = 0; i <= DURATION * FPS; i += 1) {
    const now = i / FPS;
    while (next < events.length && events[next].t <= now) {
      motion.pushAnchor(wordAnchor(events[next].word), events[next].t, VIEWPORT);
      next += 1;
    }
    const s = motion.step(1 / FPS, now);
    trace.t.push(now);
    trace.pos.push(s.position);
    trace.vel.push(s.velocity);
  }
  return trace;
}

/** Emulação do LineScrollEngine antigo (constantes copiadas). */
function runOld(events: WordEvent[]): Trace {
  const BASE_SPEED_PX = 2.2;
  const SPEED_PER_LINE_PX = 3.4;
  const MAX_SPEED_PX = 48;
  const MIN_LERP = 0.08;
  const MAX_LERP = 0.28;
  const EPSILON = 0.4;
  let pos = 0;
  let target = 0;
  let maxSpeed = BASE_SPEED_PX;
  let lerp = MIN_LERP;
  let lastLine = 0;
  const trace: Trace = { t: [], pos: [], vel: [] };
  let next = 0;
  for (let i = 0; i <= DURATION * FPS; i += 1) {
    const now = i / FPS;
    while (next < events.length && events[next].t <= now) {
      const line = Math.floor(events[next].word / WORDS_PER_ROW);
      if (line !== lastLine) {
        const delta = Math.abs(line - lastLine);
        target = lineTop(events[next].word);
        maxSpeed = Math.min(MAX_SPEED_PX, BASE_SPEED_PX + Math.max(1, delta) * SPEED_PER_LINE_PX);
        lerp = Math.min(MAX_LERP, MIN_LERP + Math.max(0, delta - 1) * 0.035);
        lastLine = line;
      }
      next += 1;
    }
    const before = pos;
    const delta = target - pos;
    if (Math.abs(delta) <= EPSILON) {
      pos = target;
    } else {
      const stepped = Math.sign(delta) * Math.min(Math.abs(delta), maxSpeed);
      const lerped = pos + delta * lerp;
      pos = Math.abs(stepped) < Math.abs(lerped - pos) ? pos + stepped : lerped;
    }
    trace.t.push(now);
    trace.pos.push(pos);
    trace.vel.push((pos - before) * FPS);
  }
  return trace;
}

function metrics(trace: Trace, events: WordEvent[]) {
  const accel = trace.vel.slice(1).map((v, i) => (v - trace.vel[i]) * FPS);
  const speaking = (t: number) =>
    events.some((e, i) => i > 0 && events[i - 1].t <= t && t <= e.t && e.t - events[i - 1].t < 0.9);
  let stops = 0;
  let wasMoving = false;
  let stoppedWhileSpeaking = 0;
  let speakingFrames = 0;
  let maxLag = 0;
  for (let i = 0; i < trace.t.length; i += 1) {
    const moving = Math.abs(trace.vel[i]) > 1;
    if (wasMoving && !moving) stops += 1;
    wasMoving = moving;
    if (speaking(trace.t[i])) {
      speakingFrames += 1;
      if (!moving) stoppedWhileSpeaking += 1;
    }
    const spoken = events.filter((e) => e.t <= trace.t[i]).at(-1);
    if (spoken) maxLag = Math.max(maxLag, wordAnchor(spoken.word) - trace.pos[i]);
  }
  const sorted = accel.map(Math.abs).sort((a, b) => a - b);
  return {
    "stop/start cycles": stops,
    "stopped while speaking (%)": Math.round((100 * stoppedWhileSpeaking) / Math.max(1, speakingFrames)),
    "peak |accel| (px/s²)": Math.round(sorted.at(-1) ?? 0),
    "p95 |accel| (px/s²)": Math.round(sorted[Math.floor(sorted.length * 0.95)] ?? 0),
    "peak speed (px/s)": Math.round(Math.max(...trace.vel)),
    "max lag behind voice (px)": Math.round(maxLag),
  };
}

function svg(oldT: Trace, newT: Trace, events: WordEvent[]): string {
  const W = 1100;
  const H = 520;
  const pad = 48;
  const half = (H - pad * 3) / 2;
  const maxPos = Math.max(...newT.pos, ...oldT.pos, 1);
  const maxVel = Math.max(...newT.vel, ...oldT.vel, 1);
  const x = (t: number) => pad + (t / DURATION) * (W - pad * 2);
  const yPos = (p: number) => pad + half - (p / maxPos) * half;
  const yVel = (v: number) => pad * 2 + half * 2 - (Math.max(0, v) / maxVel) * half;
  const path = (trace: Trace, key: "pos" | "vel", y: (v: number) => number) =>
    trace.t.map((t, i) => `${i ? "L" : "M"}${x(t).toFixed(1)},${y(trace[key][i]).toFixed(1)}`).join("");
  const anchors = events
    .map((e) => `<circle cx="${x(e.t).toFixed(1)}" cy="${yPos(wordAnchor(e.word)).toFixed(1)}" r="2.2" fill="#9ca3af"/>`)
    .join("");
  return `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" font-family="sans-serif" font-size="13">
<rect width="100%" height="100%" fill="#ffffff"/>
<text x="${pad}" y="${pad - 14}" fill="#111">Posição (px) — pontos: palavras reconhecidas</text>
<text x="${pad}" y="${pad * 2 + half - 14}" fill="#111">Velocidade (px/s)</text>
<line x1="${pad}" y1="${pad + half}" x2="${W - pad}" y2="${pad + half}" stroke="#e5e7eb"/>
<line x1="${pad}" y1="${pad * 2 + half * 2}" x2="${W - pad}" y2="${pad * 2 + half * 2}" stroke="#e5e7eb"/>
${anchors}
<path d="${path(oldT, "pos", yPos)}" fill="none" stroke="#d97706" stroke-width="1.6"/>
<path d="${path(newT, "pos", yPos)}" fill="none" stroke="#2563eb" stroke-width="2"/>
<path d="${path(oldT, "vel", yVel)}" fill="none" stroke="#d97706" stroke-width="1.2"/>
<path d="${path(newT, "vel", yVel)}" fill="none" stroke="#2563eb" stroke-width="1.8"/>
<text x="${W - pad - 260}" y="${pad - 14}" fill="#d97706">— motor antigo (linha a linha)</text>
<text x="${W - pad - 260}" y="${pad + 4}" fill="#2563eb">— novo (ScrollMotion)</text>
<text x="${pad}" y="${H - 12}" fill="#6b7280">0 s</text>
<text x="${W - pad - 24}" y="${H - 12}" fill="#6b7280">${DURATION} s</text>
</svg>`;
}

const events = speech();
const oldTrace = runOld(events);
const newTrace = runNew(events);

console.log(`${events.length} eventos de posição em ${DURATION}s\n`);
const oldM = metrics(oldTrace, events);
const newM = metrics(newTrace, events);
const label = (k: string) => k.padEnd(30);
console.log(`${label("")}${"antigo".padStart(10)}${"novo".padStart(10)}`);
for (const key of Object.keys(oldM) as (keyof typeof oldM)[]) {
  console.log(`${label(key)}${String(oldM[key]).padStart(10)}${String(newM[key]).padStart(10)}`);
}

mkdirSync(".replay", { recursive: true });
writeFileSync(".replay/scroll-replay.svg", svg(oldTrace, newTrace, events));
console.log("\nGráfico: .replay/scroll-replay.svg");
