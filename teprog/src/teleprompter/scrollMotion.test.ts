import { describe, expect, it } from "vitest";
import { DEFAULT_SCROLL_TUNING, ScrollMotion } from "./scrollMotion";

const VIEWPORT = 600;

type Event = { t: number; px: number };
type Sample = { t: number; position: number; velocity: number; anchor: number };

/** Fala regular: `wps` palavras/s, `pxPerWord` px por palavra, entre t0 e t1. */
function steadySpeech(t0: number, t1: number, wps: number, pxPerWord: number, startPx = 0): Event[] {
  const events: Event[] = [];
  let px = startPx;
  for (let t = t0; t < t1; t += 1 / wps) {
    px += pxPerWord;
    events.push({ t, px });
  }
  return events;
}

/** Roda o modelo com eventos de âncora a uma taxa de quadros fixa. */
function simulate(events: Event[], fps: number, duration: number, motion = new ScrollMotion()): Sample[] {
  motion.setBounds(0, 1e6);
  motion.snapTo(0);
  const samples: Sample[] = [];
  const dt = 1 / fps;
  let next = 0;
  for (let i = 0; i * dt <= duration; i += 1) {
    const now = i * dt;
    while (next < events.length && events[next].t <= now) {
      motion.pushAnchor(events[next].px, events[next].t, VIEWPORT);
      next += 1;
    }
    const snap = motion.step(dt, now);
    samples.push({ t: now, position: snap.position, velocity: snap.velocity, anchor: snap.anchor });
  }
  return samples;
}

function at(samples: Sample[], t: number): Sample {
  return samples.reduce((best, s) => (Math.abs(s.t - t) < Math.abs(best.t - t) ? s : best));
}

describe("ScrollMotion", () => {
  it("settles into the reading pace during steady speech", () => {
    // 2.5 palavras/s, 8 px por palavra ⇒ 20 px/s.
    const samples = simulate(steadySpeech(0, 10, 2.5, 8), 60, 10);
    const late = samples.filter((s) => s.t > 5 && s.t < 9.5);
    const mean = late.reduce((sum, s) => sum + s.velocity, 0) / late.length;
    expect(mean).toBeGreaterThan(16);
    expect(mean).toBeLessThan(24);
    // Sem paradas no meio da fala: a velocidade nunca zera.
    expect(Math.min(...late.map((s) => s.velocity))).toBeGreaterThan(5);
  });

  it("eases in instead of jumping to full speed", () => {
    const samples = simulate(steadySpeech(0, 5, 2.5, 8), 60, 5);
    const first = samples.filter((s) => s.t <= 0.2);
    expect(Math.max(...first.map((s) => s.velocity))).toBeLessThan(20);
  });

  it("never moves backwards while reading forward", () => {
    const samples = simulate(steadySpeech(0, 8, 3, 10), 60, 8);
    for (let i = 1; i < samples.length; i += 1) {
      expect(samples[i].position).toBeGreaterThanOrEqual(samples[i - 1].position - 1e-6);
    }
  });

  it("does not run far past the last spoken word", () => {
    const samples = simulate(steadySpeech(0, 8, 2.5, 8), 60, 12);
    for (const s of samples) expect(s.position - s.anchor).toBeLessThan(8);
  });

  it("drifts to a full stop during a pause, without creeping", () => {
    const samples = simulate(steadySpeech(0, 5, 2.5, 8), 60, 9);
    const atStop = at(samples, 7.5);
    const end = at(samples, 9);
    expect(Math.abs(atStop.velocity)).toBeLessThan(0.5);
    expect(Math.abs(end.position - atStop.position)).toBeLessThan(0.5);
    // Desacelera aos poucos: logo após a última palavra ainda está em movimento.
    expect(at(samples, 5.3).velocity).toBeGreaterThan(5);
  });

  it("is frame-rate independent (30, 60 and 144 Hz follow the same path)", () => {
    const events = steadySpeech(0, 6, 2.7, 9);
    const runs = [30, 60, 144].map((fps) => simulate(events, fps, 8));
    for (const t of [1, 3, 5, 7]) {
      const positions = runs.map((run) => at(run, t).position);
      expect(Math.max(...positions) - Math.min(...positions)).toBeLessThan(3);
    }
  });

  it("makes backward corrections slowly", () => {
    const motion = new ScrollMotion();
    motion.setBounds(0, 1e6);
    motion.snapTo(300);
    motion.pushAnchor(200, 0, VIEWPORT, false);
    let minVelocity = 0;
    for (let i = 1; i <= 120; i += 1) {
      minVelocity = Math.min(minVelocity, motion.step(1 / 60, i / 60).velocity);
    }
    expect(minVelocity).toBeGreaterThanOrEqual(-DEFAULT_SCROLL_TUNING.maxBackSpeed - 1e-6);
  });

  it("snaps (instant cut) on large jumps and restarts the pace", () => {
    const motion = new ScrollMotion();
    motion.setBounds(0, 1e6);
    motion.snapTo(0);
    for (const e of steadySpeech(0, 3, 2.5, 8)) motion.pushAnchor(e.px, e.t, VIEWPORT);
    const snapped = motion.pushAnchor(5000, 3.1, VIEWPORT);
    const snap = motion.snapshot(3.1);
    expect(snapped).toBe(true);
    expect(snap.position).toBe(5000);
    expect(snap.velocity).toBe(0);
    expect(snap.pace).toBe(0);
  });

  it("respects scroll bounds", () => {
    const motion = new ScrollMotion();
    motion.setBounds(0, 100);
    motion.snapTo(90);
    motion.pushAnchor(100, 0, VIEWPORT);
    for (let i = 1; i < 300; i += 1) motion.step(1 / 60, i / 60);
    expect(motion.snapshot(5).position).toBeLessThanOrEqual(100);
  });

  it("clamps huge frame gaps", () => {
    const motion = new ScrollMotion();
    motion.setBounds(0, 1e6);
    motion.snapTo(0);
    motion.pushAnchor(200, 0, VIEWPORT);
    const snap = motion.step(5, 5); // janela ficou pausada 5 s
    expect(snap.position).toBeLessThan(50);
  });
});
