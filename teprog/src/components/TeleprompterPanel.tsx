import { useEffect, useRef, useState } from "react";
import type { SlugScript } from "../types/script";
import type { StyleConfig } from "../types/style";
import { LineScrollEngine } from "../teleprompter/lineScrollEngine";
import { pointerPads, type ScrollAnchor } from "../teleprompter/lineMetrics";
import { PointerArrow } from "./PointerArrow";
import { ScriptLines } from "./ScriptLines";

export type ScrollSyncPayload = {
  anchor: ScrollAnchor;
  lineId: string;
};

type TeleprompterPanelProps = {
  script: SlugScript | null;
  style: StyleConfig;
  currentLineId: string | null;
  currentWordId: number | null;
  spokenWordIds: number[];
  fontScale?: number;
  hideScrollbar?: boolean;
  /** Quando definido, ignora alvo de voz e espelha a âncora externa (linha + fração). */
  mirrorAnchor?: ScrollAnchor | null;
  followVoice?: boolean;
  freeScroll?: boolean;
  /**
   * Permite ao usuário rolar à mão mesmo seguindo a voz: o seguimento pausa
   * ("navegando livre") até clicar em "Voltar à voz".
   */
  allowPeek?: boolean;
  /** Muda quando algo externo pede para retomar o seguimento (ex.: jump de lauda). */
  resumeSignal?: number;
  onPeekChange?: (peeking: boolean) => void;
  onScrollSync?: (payload: ScrollSyncPayload) => void;
  onEngineReady?: (engine: LineScrollEngine | null) => void;
};

/** Deslocamento em "linhas" usado para retomar a voz com velocidade alta. */
const RESUME_DELTA_LINES = 12;

const PEEK_KEYS = new Set([
  "ArrowUp",
  "ArrowDown",
  "PageUp",
  "PageDown",
  "Home",
  "End",
  " ",
]);

export function TeleprompterPanel({
  script,
  style,
  currentLineId,
  currentWordId,
  spokenWordIds,
  fontScale = 1,
  hideScrollbar = false,
  mirrorAnchor = null,
  followVoice = true,
  freeScroll = false,
  allowPeek = false,
  resumeSignal = 0,
  onPeekChange,
  onScrollSync,
  onEngineReady,
}: TeleprompterPanelProps) {
  const scrollerRef = useRef<HTMLDivElement>(null);
  const contentRef = useRef<HTMLDivElement>(null);
  const engineRef = useRef<LineScrollEngine | null>(null);
  const lastLineRef = useRef<string | null>(null);
  const onScrollSyncRef = useRef(onScrollSync);
  const onEngineReadyRef = useRef(onEngineReady);
  onScrollSyncRef.current = onScrollSync;
  onEngineReadyRef.current = onEngineReady;
  const [pads, setPads] = useState({ top: 120, bottom: 200 });
  const [peeking, setPeeking] = useState(false);
  const peekingRef = useRef(false);
  const resumingRef = useRef(false);
  const lastResumeSignalRef = useRef(resumeSignal);
  const onPeekChangeRef = useRef(onPeekChange);
  peekingRef.current = peeking;
  onPeekChangeRef.current = onPeekChange;

  const resumeFollow = () => {
    if (!peekingRef.current) return;
    resumingRef.current = true;
    setPeeking(false);
  };

  useEffect(() => {
    onPeekChangeRef.current?.(peeking);
  }, [peeking]);

  // Entrar/sair do modo operador sempre reinicia o estado de navegação livre.
  useEffect(() => {
    setPeeking(false);
  }, [followVoice, freeScroll]);

  useEffect(() => {
    if (lastResumeSignalRef.current === resumeSignal) return;
    lastResumeSignalRef.current = resumeSignal;
    resumeFollow();
  }, [resumeSignal]);

  useEffect(() => {
    const scroller = scrollerRef.current;
    const content = contentRef.current;
    if (!scroller || !content) return;

    const engine = new LineScrollEngine({ pointerRatio: style.pointerRatio });
    engine.attach(scroller, content);
    engineRef.current = engine;
    onEngineReadyRef.current?.(engine);

    const updatePads = () => setPads(pointerPads(scroller.clientHeight, style.pointerRatio));
    updatePads();
    const ro = new ResizeObserver(updatePads);
    ro.observe(scroller);

    return () => {
      ro.disconnect();
      engine.detach();
      engineRef.current = null;
      onEngineReadyRef.current?.(null);
    };
  }, [style.pointerRatio]);

  useEffect(() => {
    engineRef.current?.setPointerRatio(style.pointerRatio);
  }, [style.pointerRatio]);

  useEffect(() => {
    engineRef.current?.rebuildMetrics();
  }, [script, style.fontSizePx, style.fontFamily, style.textAlign, fontScale]);

  useEffect(() => {
    const engine = engineRef.current;
    if (!engine) return;

    if (mirrorAnchor) {
      engine.setAnchorImmediate(mirrorAnchor);
      return;
    }
    engine.clearMirror();

    if (!followVoice || freeScroll || !currentLineId || peeking) return;

    const previous = lastLineRef.current;
    const metrics = engine.getMetrics();
    const prevIndex = previous
      ? metrics.findIndex((m) => m.lineId === previous)
      : -1;
    const nextIndex = metrics.findIndex((m) => m.lineId === currentLineId);
    const computedDelta =
      prevIndex >= 0 && nextIndex >= 0 ? Math.abs(nextIndex - prevIndex) : 1;
    const deltaLines = resumingRef.current ? RESUME_DELTA_LINES : computedDelta;
    resumingRef.current = false;

    engine.setTargetLine(currentLineId, {
      instant: previous === null,
      deltaLines: Math.max(1, deltaLines),
    });
    lastLineRef.current = currentLineId;
  }, [
    currentLineId,
    followVoice,
    freeScroll,
    mirrorAnchor,
    style.pointerRatio,
    peeking,
  ]);

  // Navegação livre: scroll manual do usuário pausa o seguimento por voz.
  useEffect(() => {
    const scroller = scrollerRef.current;
    if (!scroller || !allowPeek || !followVoice || freeScroll) return;

    const enterPeek = () => {
      if (peekingRef.current) return;
      engineRef.current?.release();
      setPeeking(true);
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (PEEK_KEYS.has(event.key)) enterPeek();
    };
    const onPointerDown = (event: PointerEvent) => {
      // Clique na região da scrollbar (fora da área de conteúdo).
      if (event.target !== scroller) return;
      const rect = scroller.getBoundingClientRect();
      if (event.clientX >= rect.left + scroller.clientWidth) enterPeek();
    };

    scroller.addEventListener("wheel", enterPeek, { passive: true });
    scroller.addEventListener("touchmove", enterPeek, { passive: true });
    scroller.addEventListener("keydown", onKeyDown);
    scroller.addEventListener("pointerdown", onPointerDown);
    return () => {
      scroller.removeEventListener("wheel", enterPeek);
      scroller.removeEventListener("touchmove", enterPeek);
      scroller.removeEventListener("keydown", onKeyDown);
      scroller.removeEventListener("pointerdown", onPointerDown);
    };
  }, [allowPeek, followVoice, freeScroll]);

  // Modo operador (scroll livre): publica a âncora (linha + fração) sob o ponteiro.
  useEffect(() => {
    const scroller = scrollerRef.current;
    if (!scroller || !freeScroll) return;

    // Scroll livre: esquece o alvo da voz para remedições não puxarem a tela de volta.
    engineRef.current?.release();

    let rafId: number | null = null;
    const publish = () => {
      rafId = null;
      const anchor = engineRef.current?.getAnchor();
      if (!anchor) return;
      onScrollSyncRef.current?.({ anchor, lineId: anchor.lineId });
    };
    const schedule = () => {
      if (rafId === null) rafId = requestAnimationFrame(publish);
    };

    scroller.addEventListener("scroll", schedule, { passive: true });
    // Sincronização inicial ao ativar o modo operador.
    publish();

    return () => {
      scroller.removeEventListener("scroll", schedule);
      if (rafId !== null) cancelAnimationFrame(rafId);
    };
  }, [freeScroll, style.pointerRatio]);

  return (
    <div className="relative h-full min-h-0 bg-panel text-white">
      <PointerArrow
        color={style.pointerColor}
        topPercent={style.pointerRatio}
        visible={style.showPointer && Boolean(style.pointerColor)}
      />
      {allowPeek && peeking ? (
        <button
          type="button"
          className="absolute bottom-4 left-1/2 z-20 -translate-x-1/2 rounded-full border border-current/30 bg-black/80 px-4 py-1.5 text-xs font-semibold shadow-lg hover:bg-black"
          onClick={resumeFollow}
        >
          Voltar à voz
        </button>
      ) : null}
      <div
        ref={scrollerRef}
        tabIndex={allowPeek ? -1 : undefined}
        className={`h-full overflow-y-auto outline-none ${hideScrollbar ? "scrollbar-none" : "scrollbar-sm"}`}
      >
        <div
          ref={contentRef}
          style={{ paddingTop: pads.top, paddingBottom: pads.bottom }}
        >
          {script ? (
            <ScriptLines
              lines={script.visual_lines}
              matchingWords={script.matching_words}
              style={style}
              currentLineId={currentLineId}
              currentWordId={currentWordId}
              spokenWordIds={spokenWordIds}
              fontScale={fontScale}
            />
          ) : (
            <p className="px-6 py-16 text-center text-sm opacity-60">
              Importe um roteiro em File para começar.
            </p>
          )}
        </div>
      </div>
    </div>
  );
}
