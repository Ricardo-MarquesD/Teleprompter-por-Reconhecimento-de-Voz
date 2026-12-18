import {
  anchorAtPointer,
  measureLineMetrics,
  scrollTopForAnchor,
  scrollTopForLine,
  type LineMetric,
  type ScrollAnchor,
} from "./lineMetrics";
import { ScrollMotion } from "./scrollMotion";
import { getScrollTuning, subscribeScrollTuning } from "./scrollTuning";

function maxScrollTop(scroller: HTMLElement): number {
  return Math.max(0, scroller.scrollHeight - scroller.clientHeight);
}

function nowSeconds(): number {
  return performance.now() / 1000;
}

export type LineScrollEngineOptions = {
  pointerRatio: number;
  onFrame?: (scrollTop: number, targetLineId: string | null) => void;
};

type FollowTarget =
  | { kind: "word"; wordId: number; lineId: string | null }
  | { kind: "line"; lineId: string };

/** Quantos ids para trás procurar o span (tokens com hífen agrupam várias palavras). */
const WORD_LOOKBACK = 4;

/**
 * Rolagem do teleprompter.
 *
 * Seguindo a voz, o movimento vem do ScrollMotion (ritmo de leitura +
 * correção suave, por tempo real) mirando a palavra falada — a linha
 * renderizada onde ela está e o progresso horizontal dentro dela — em vez de
 * pular para o topo da próxima linha.
 *
 * Saltos (lauda, início, retomar após navegar) são cortes secos.
 * O espelhamento por âncora (modo operador) continua exato, sem suavização.
 */
export class LineScrollEngine {
  private scroller: HTMLElement | null = null;
  private contentRoot: HTMLElement | null = null;
  private metrics: LineMetric[] = [];
  private pointerRatio: number;
  private rafId: number | null = null;
  private lastFrameAt: number | null = null;
  private target: FollowTarget | null = null;
  private mirrorAnchor: ScrollAnchor | null = null;
  private motion = new ScrollMotion(getScrollTuning());
  private unsubscribeTuning: (() => void) | null = null;
  private onFrame?: (scrollTop: number, targetLineId: string | null) => void;
  private resizeObserver: ResizeObserver | null = null;
  private onFontsChange = () => this.remeasure();

  constructor(options: LineScrollEngineOptions) {
    this.pointerRatio = options.pointerRatio;
    this.onFrame = options.onFrame;
  }

  attach(scroller: HTMLElement, contentRoot: HTMLElement): void {
    this.detach();
    this.scroller = scroller;
    this.contentRoot = contentRoot;
    this.measure();
    this.motion.snapTo(scroller.scrollTop);
    this.unsubscribeTuning = subscribeScrollTuning((tuning) => this.motion.setTuning(tuning));
    this.resizeObserver = new ResizeObserver(() => this.remeasure());
    this.resizeObserver.observe(scroller);
    this.resizeObserver.observe(contentRoot);

    const fonts = typeof document !== "undefined" ? document.fonts : undefined;
    if (fonts) {
      fonts.addEventListener?.("loadingdone", this.onFontsChange);
      void fonts.ready.then(() => {
        if (this.scroller === scroller) this.remeasure();
      });
    }
  }

  detach(): void {
    this.stop();
    this.resizeObserver?.disconnect();
    this.resizeObserver = null;
    this.unsubscribeTuning?.();
    this.unsubscribeTuning = null;
    if (typeof document !== "undefined") {
      document.fonts?.removeEventListener?.("loadingdone", this.onFontsChange);
    }
    this.scroller = null;
    this.contentRoot = null;
    this.metrics = [];
    this.mirrorAnchor = null;
    this.target = null;
  }

  setPointerRatio(ratio: number): void {
    this.pointerRatio = ratio;
    this.reapplyPosition();
  }

  /** Re-mede as linhas (novo script/estilo/resize) e reaplica a posição atual. */
  rebuildMetrics(): void {
    this.remeasure();
  }

  getMetrics(): LineMetric[] {
    return this.metrics;
  }

  /**
   * Segue a palavra falada. Movimento contínuo no ritmo da fala;
   * `instant` = corte seco (salto de lauda, início, retomar a voz).
   */
  followWord(wordId: number, lineId: string | null, options: { instant?: boolean } = {}): void {
    const scroller = this.scroller;
    if (!scroller) return;
    this.mirrorAnchor = null;
    this.target = { kind: "word", wordId, lineId };

    const next = this.scrollTopForWord(wordId, lineId, scroller);
    if (next === null) return;
    this.pushTarget(next, scroller, { instant: options.instant, countsForPace: true });
  }

  /** Mira o topo de uma linha (sem palavra: técnica/início). Não altera o ritmo. */
  setTargetLine(lineId: string, options: { instant?: boolean } = {}): void {
    const scroller = this.scroller;
    if (!scroller) return;
    this.mirrorAnchor = null;
    this.target = { kind: "line", lineId };

    let next = this.scrollTopForLineId(lineId, scroller);
    if (next === null) {
      // Métricas possivelmente desatualizadas: mede de novo uma vez.
      this.measure();
      next = this.scrollTopForLineId(lineId, scroller);
    }
    if (next === null) return;
    this.pushTarget(next, scroller, { instant: options.instant, countsForPace: false });
  }

  /**
   * Espelha uma âncora (linha + fração) imediatamente, convertendo-a no
   * scrollTop desta tela. Fica guardada para ser reaplicada em resize/remedição.
   */
  setAnchorImmediate(anchor: ScrollAnchor): void {
    this.mirrorAnchor = anchor;
    this.target = { kind: "line", lineId: anchor.lineId };
    this.applyMirror();
  }

  /** Âncora (linha + fração) correspondente ao scrollTop atual. */
  getAnchor(): ScrollAnchor | null {
    const scroller = this.scroller;
    if (!scroller) return null;
    return anchorAtPointer(
      this.metrics,
      scroller.scrollTop,
      scroller.clientHeight,
      this.pointerRatio,
    );
  }

  clearMirror(): void {
    this.mirrorAnchor = null;
  }

  /**
   * Solta o controle do scroll: para a animação e esquece alvo/espelho,
   * para que remedições não puxem a tela de volta (scroll manual do usuário).
   */
  release(): void {
    this.stop();
    this.target = null;
    this.mirrorAnchor = null;
    if (this.scroller) this.motion.snapTo(this.scroller.scrollTop);
  }

  stop(): void {
    if (this.rafId !== null) {
      cancelAnimationFrame(this.rafId);
      this.rafId = null;
    }
    this.lastFrameAt = null;
  }

  private pushTarget(
    next: number,
    scroller: HTMLElement,
    options: { instant?: boolean; countsForPace: boolean },
  ): void {
    this.motion.setBounds(0, maxScrollTop(scroller));
    if (this.rafId === null) {
      // Parado: alguém (usuário/resize) pode ter mexido no scroll.
      this.motion.syncPosition(scroller.scrollTop);
    }

    const snapped = options.instant
      ? (this.motion.snapTo(next), true)
      : this.motion.pushAnchor(next, nowSeconds(), scroller.clientHeight, options.countsForPace);

    if (snapped) {
      this.stop();
      scroller.scrollTop = next;
      this.onFrame?.(scroller.scrollTop, this.targetLineId());
      return;
    }
    this.start();
  }

  private targetLineId(): string | null {
    return this.target?.lineId ?? null;
  }

  private measure(): void {
    this.metrics = this.contentRoot ? measureLineMetrics(this.contentRoot) : [];
  }

  private remeasure(): void {
    this.measure();
    this.reapplyPosition();
  }

  /** Layout mudou (resize, fonte, roteiro): reposiciona no alvo atual com corte seco. */
  private reapplyPosition(): void {
    if (this.mirrorAnchor) {
      this.applyMirror();
      return;
    }
    const scroller = this.scroller;
    const target = this.target;
    if (!scroller || !target) return;
    const next =
      target.kind === "word"
        ? this.scrollTopForWord(target.wordId, target.lineId, scroller)
        : this.scrollTopForLineId(target.lineId, scroller);
    if (next === null) return;
    this.pushTarget(next, scroller, { instant: true, countsForPace: false });
  }

  private applyMirror(): void {
    const scroller = this.scroller;
    const anchor = this.mirrorAnchor;
    if (!scroller || !anchor) return;

    let next = scrollTopForAnchor(
      this.metrics,
      anchor,
      scroller.clientHeight,
      this.pointerRatio,
    );
    if (next === null) {
      this.measure();
      next = scrollTopForAnchor(
        this.metrics,
        anchor,
        scroller.clientHeight,
        this.pointerRatio,
      );
    }
    if (next === null) return;

    this.stop();
    this.motion.snapTo(next);
    scroller.scrollTop = next;
    this.onFrame?.(scroller.scrollTop, this.targetLineId());
  }

  private scrollTopForLineId(lineId: string, scroller: HTMLElement): number | null {
    const top = scrollTopForLine(
      this.metrics,
      lineId,
      scroller.clientHeight,
      this.pointerRatio,
    );
    if (top === null) return null;
    return Math.min(top, maxScrollTop(scroller));
  }

  /**
   * scrollTop que põe a palavra sob o ponteiro: topo da linha renderizada
   * (linha de texto quebrada, não o bloco inteiro) + fração horizontal
   * da palavra nessa linha, para o alvo avançar continuamente.
   */
  private scrollTopForWord(
    wordId: number,
    lineId: string | null,
    scroller: HTMLElement,
  ): number | null {
    const root = this.contentRoot;
    if (!root) return null;

    let span: HTMLElement | null = null;
    for (let id = wordId; id >= Math.max(0, wordId - WORD_LOOKBACK) && !span; id -= 1) {
      span = root.querySelector<HTMLElement>(`[data-word-id="${id}"]`);
    }
    if (!span) return lineId ? this.scrollTopForLineId(lineId, scroller) : null;

    const lineEl = span.closest<HTMLElement>("[data-line-id]") ?? root;
    const rootRect = root.getBoundingClientRect();
    const spanRect = span.getBoundingClientRect();
    const lineRect = lineEl.getBoundingClientRect();
    const lineHeight =
      Number.parseFloat(getComputedStyle(span).lineHeight) || spanRect.height || 1;

    // Topo da linha renderizada: o span inline fica centrado no line box.
    const rowTop = spanRect.top - rootRect.top - (lineHeight - spanRect.height) / 2;
    const fraction =
      lineRect.width > 0
        ? Math.min(0.999, Math.max(0, (spanRect.left - lineRect.left) / lineRect.width))
        : 0;
    const anchorY = rowTop + fraction * lineHeight;
    const top = anchorY - scroller.clientHeight * this.pointerRatio;
    return Math.min(Math.max(0, top), maxScrollTop(scroller));
  }

  private start(): void {
    if (this.rafId !== null) return;
    const tick = (frameMs: number) => {
      this.rafId = null;
      const scroller = this.scroller;
      if (!scroller) return;

      const now = frameMs / 1000;
      const dt = this.lastFrameAt === null ? 1 / 60 : now - this.lastFrameAt;
      this.lastFrameAt = now;

      this.motion.setBounds(0, maxScrollTop(scroller));
      const snap = this.motion.step(dt, nowSeconds());
      scroller.scrollTop = snap.position;
      this.onFrame?.(scroller.scrollTop, this.targetLineId());

      if (!snap.moving) {
        this.lastFrameAt = null;
        return;
      }
      this.rafId = requestAnimationFrame(tick);
    };
    this.rafId = requestAnimationFrame(tick);
  }
}
