import {
  anchorAtPointer,
  indexOfLine,
  measureLineMetrics,
  scrollTopForAnchor,
  scrollTopForLine,
  type LineMetric,
  type ScrollAnchor,
} from "./lineMetrics";

const BASE_SPEED_PX = 2.2;
const SPEED_PER_LINE_PX = 3.4;
const MAX_SPEED_PX = 48;
const MIN_LERP = 0.08;
const MAX_LERP = 0.28;
const EPSILON = 0.4;
const MAX_STALLED_FRAMES = 6;

function maxScrollTop(scroller: HTMLElement): number {
  return Math.max(0, scroller.scrollHeight - scroller.clientHeight);
}

export type LineScrollEngineOptions = {
  pointerRatio: number;
  onFrame?: (scrollTop: number, targetLineId: string | null) => void;
};

/**
 * Rolagem contínua via requestAnimationFrame.
 * Velocidade sobe com |deltaLines| quando o alvo muda.
 *
 * Também suporta espelhamento por âncora (linha + fração), independente
 * da geometria do viewport, usado no modo operador.
 */
export class LineScrollEngine {
  private scroller: HTMLElement | null = null;
  private contentRoot: HTMLElement | null = null;
  private metrics: LineMetric[] = [];
  private pointerRatio: number;
  private rafId: number | null = null;
  private targetScrollTop = 0;
  private targetLineId: string | null = null;
  private mirrorAnchor: ScrollAnchor | null = null;
  private stalledFrames = 0;
  private maxSpeed = BASE_SPEED_PX;
  private lerp = MIN_LERP;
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
    if (typeof document !== "undefined") {
      document.fonts?.removeEventListener?.("loadingdone", this.onFontsChange);
    }
    this.scroller = null;
    this.contentRoot = null;
    this.metrics = [];
    this.mirrorAnchor = null;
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

  setTargetLine(
    lineId: string,
    options: { instant?: boolean; deltaLines?: number } = {},
  ): void {
    const scroller = this.scroller;
    if (!scroller) return;

    this.mirrorAnchor = null;

    let next = this.scrollTopForLineId(lineId, scroller);
    if (next === null) {
      // Métricas possivelmente desatualizadas: mede de novo uma vez.
      this.measure();
      next = this.scrollTopForLineId(lineId, scroller);
    }
    if (next === null) return;

    const previousIndex = this.targetLineId
      ? indexOfLine(this.metrics, this.targetLineId)
      : -1;
    const nextIndex = indexOfLine(this.metrics, lineId);
    const delta =
      options.deltaLines ??
      (previousIndex >= 0 && nextIndex >= 0
        ? Math.abs(nextIndex - previousIndex)
        : 1);

    this.targetLineId = lineId;
    this.targetScrollTop = next;
    this.maxSpeed = Math.min(
      MAX_SPEED_PX,
      BASE_SPEED_PX + Math.max(1, delta) * SPEED_PER_LINE_PX,
    );
    this.lerp = Math.min(
      MAX_LERP,
      MIN_LERP + Math.max(0, delta - 1) * 0.035,
    );

    if (options.instant) {
      this.stop();
      scroller.scrollTop = next;
      this.onFrame?.(scroller.scrollTop, this.targetLineId);
      return;
    }

    this.start();
  }

  /**
   * Espelha uma âncora (linha + fração) imediatamente, convertendo-a no
   * scrollTop desta tela. Fica guardada para ser reaplicada em resize/remedição.
   */
  setAnchorImmediate(anchor: ScrollAnchor): void {
    this.mirrorAnchor = anchor;
    this.targetLineId = anchor.lineId;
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

  private measure(): void {
    this.metrics = this.contentRoot ? measureLineMetrics(this.contentRoot) : [];
  }

  private remeasure(): void {
    this.measure();
    this.reapplyPosition();
  }

  /** Reaplica o espelho (se houver) ou o alvo de linha atual. */
  private reapplyPosition(): void {
    if (this.mirrorAnchor) {
      this.applyMirror();
      return;
    }
    if (this.targetLineId && this.scroller) {
      const next = this.scrollTopForLineId(this.targetLineId, this.scroller);
      if (next === null) return;
      this.targetScrollTop = next;
      this.start();
    }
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
    this.targetScrollTop = next;
    scroller.scrollTop = next;
    this.onFrame?.(scroller.scrollTop, this.targetLineId);
  }

  private scrollTopForLineId(
    lineId: string,
    scroller: HTMLElement,
  ): number | null {
    const top = scrollTopForLine(
      this.metrics,
      lineId,
      scroller.clientHeight,
      this.pointerRatio,
    );
    if (top === null) return null;
    return Math.min(top, maxScrollTop(scroller));
  }

  private start(): void {
    if (this.rafId !== null) return;
    this.stalledFrames = 0;
    const tick = () => {
      this.rafId = null;
      const scroller = this.scroller;
      if (!scroller) return;

      // O alvo nunca pode passar do máximo rolável, senão o delta jamais zera.
      const target = Math.min(this.targetScrollTop, maxScrollTop(scroller));
      const current = scroller.scrollTop;
      const delta = target - current;
      if (Math.abs(delta) <= EPSILON) {
        scroller.scrollTop = target;
        this.onFrame?.(scroller.scrollTop, this.targetLineId);
        return;
      }

      const stepped = Math.sign(delta) * Math.min(Math.abs(delta), this.maxSpeed);
      const lerped = current + delta * this.lerp;
      const next =
        Math.abs(stepped) < Math.abs(lerped - current) ? current + stepped : lerped;

      scroller.scrollTop = next;
      this.onFrame?.(scroller.scrollTop, this.targetLineId);

      // Sem progresso por vários frames (limite do browser): encerra a animação.
      if (Math.abs(scroller.scrollTop - current) < 0.01) {
        this.stalledFrames += 1;
        if (this.stalledFrames >= MAX_STALLED_FRAMES) return;
      } else {
        this.stalledFrames = 0;
      }
      this.rafId = requestAnimationFrame(tick);
    };
    this.rafId = requestAnimationFrame(tick);
  }

  /**
   * Solta o controle do scroll: para a animação e esquece alvo/espelho,
   * para que remedições não puxem a tela de volta (scroll manual do usuário).
   */
  release(): void {
    this.stop();
    this.targetLineId = null;
    this.mirrorAnchor = null;
  }

  stop(): void {
    if (this.rafId !== null) {
      cancelAnimationFrame(this.rafId);
      this.rafId = null;
    }
  }
}
