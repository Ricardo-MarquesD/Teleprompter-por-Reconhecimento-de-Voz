import { DEFAULT_SCROLL_TUNING, type ScrollTuning } from "./scrollMotion";

/**
 * Ajustes do movimento de rolagem, compartilhados entre as janelas
 * (main, operador, ao ar): persistidos no localStorage (mesma origem) e
 * sincronizados ao vivo pelo evento `storage`.
 */
const STORAGE_KEY = "teprog.scrollTuning";

const listeners = new Set<(tuning: ScrollTuning) => void>();

function read(): ScrollTuning {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (!raw) return { ...DEFAULT_SCROLL_TUNING };
    const parsed = JSON.parse(raw) as Partial<ScrollTuning>;
    const merged = { ...DEFAULT_SCROLL_TUNING };
    for (const key of Object.keys(merged) as (keyof ScrollTuning)[]) {
      const value = parsed[key];
      if (typeof value === "number" && Number.isFinite(value)) merged[key] = value;
    }
    return merged;
  } catch {
    return { ...DEFAULT_SCROLL_TUNING };
  }
}

let current: ScrollTuning = typeof localStorage === "undefined" ? { ...DEFAULT_SCROLL_TUNING } : read();

if (typeof window !== "undefined") {
  window.addEventListener("storage", (event) => {
    if (event.key !== STORAGE_KEY) return;
    current = read();
    for (const listener of listeners) listener(current);
  });
}

export function getScrollTuning(): ScrollTuning {
  return current;
}

export function setScrollTuning(next: ScrollTuning): void {
  current = { ...next };
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(current));
  } catch {
    /* sem persistência: vale só nesta janela */
  }
  for (const listener of listeners) listener(current);
}

export function resetScrollTuning(): void {
  try {
    localStorage.removeItem(STORAGE_KEY);
  } catch {
    /* ignore */
  }
  setScrollTuning({ ...DEFAULT_SCROLL_TUNING });
}

export function subscribeScrollTuning(listener: (tuning: ScrollTuning) => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}
