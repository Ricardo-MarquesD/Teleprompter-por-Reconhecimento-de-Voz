import { useEffect, useState } from "react";
import type { ScrollTuning } from "../teleprompter/scrollMotion";
import {
  getScrollTuning,
  resetScrollTuning,
  setScrollTuning,
  subscribeScrollTuning,
} from "../teleprompter/scrollTuning";

type Field = {
  key: keyof ScrollTuning;
  label: string;
  min: number;
  max: number;
  step: number;
};

/** Os ajustes que mais mudam a sensação; os demais ficam nos padrões. */
const FIELDS: Field[] = [
  { key: "correctionGain", label: "Correção (1/s) — quão rápido alcança a voz", min: 0.3, max: 5, step: 0.1 },
  { key: "maxCatchupSpeed", label: "Correção máx. (px/s)", min: 50, max: 1200, step: 10 },
  { key: "maxBackSpeed", label: "Voltar máx. (px/s)", min: 0, max: 200, step: 5 },
  { key: "maxAccel", label: "Aceleração máx. (px/s²)", min: 100, max: 3000, step: 50 },
  { key: "targetSmoothing", label: "Suavização do alvo (s)", min: 0.02, max: 0.8, step: 0.01 },
  { key: "velocitySmoothing", label: "Inércia da mão (s)", min: 0.02, max: 0.8, step: 0.01 },
  { key: "pauseStart", label: "Pausa: começa a parar após (s)", min: 0.1, max: 2.5, step: 0.05 },
  { key: "pauseEnd", label: "Pausa: parado após (s)", min: 0.3, max: 4, step: 0.05 },
  { key: "paceAlpha", label: "Ritmo: peso da medida nova", min: 0.05, max: 1, step: 0.05 },
  { key: "leadWords", label: "Pode adiantar (palavras)", min: 0, max: 2, step: 0.05 },
  { key: "snapViewportFraction", label: "Corte seco acima de (× altura)", min: 0.2, max: 3, step: 0.05 },
];

/** Painel oculto de ajuste do movimento (Ctrl+Shift+M). Vale para todas as janelas. */
export function ScrollTuningPanel() {
  const [open, setOpen] = useState(false);
  const [tuning, setTuning] = useState<ScrollTuning>(getScrollTuning());

  useEffect(() => subscribeScrollTuning(setTuning), []);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.ctrlKey && event.shiftKey && event.key.toLowerCase() === "m") {
        event.preventDefault();
        setOpen((value) => !value);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  if (!open) return null;

  return (
    <div className="fixed right-3 bottom-3 z-[60] w-80 rounded-lg border border-white/20 bg-black/90 p-3 text-xs text-white shadow-2xl">
      <div className="mb-2 flex items-center justify-between">
        <strong>Movimento da rolagem</strong>
        <div className="flex gap-2">
          <button type="button" className="rounded border border-white/30 px-2 py-0.5" onClick={resetScrollTuning}>
            Padrão
          </button>
          <button type="button" className="rounded border border-white/30 px-2 py-0.5" onClick={() => setOpen(false)}>
            Fechar
          </button>
        </div>
      </div>
      <div className="grid gap-2">
        {FIELDS.map((field) => (
          <label key={field.key} className="grid gap-0.5">
            <span className="flex justify-between opacity-80">
              <span>{field.label}</span>
              <span className="tabular-nums">{tuning[field.key]}</span>
            </span>
            <input
              type="range"
              min={field.min}
              max={field.max}
              step={field.step}
              value={tuning[field.key]}
              onChange={(event) =>
                setScrollTuning({ ...getScrollTuning(), [field.key]: Number(event.target.value) })
              }
            />
          </label>
        ))}
      </div>
      <p className="mt-2 opacity-60">Salvo neste computador; vale para as janelas Operador e Ao ar.</p>
    </div>
  );
}
