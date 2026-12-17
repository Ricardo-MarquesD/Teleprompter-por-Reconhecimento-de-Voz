export type LineMetric = {
  lineId: string;
  /** Topo da linha em coordenadas de conteúdo (subpixel). */
  y: number;
  /**
   * Span da linha: do topo até o topo da próxima linha (distinta em Y).
   * Cobre margens/lacunas; a última linha vai até o fim do conteúdo
   * (sem o padding inferior).
   */
  height: number;
};

/**
 * Âncora de rolagem independente de dimensão: linha visual sob o ponteiro
 * e fração [0, 1) já percorrida dentro do span dessa linha.
 */
export type ScrollAnchor = {
  lineId: string;
  fraction: number;
};

const POINTER_TOLERANCE_PX = 1;
const SAME_Y_EPSILON = 0.5;

/** Mede cada linha em coordenadas de conteúdo, com precisão subpixel. */
export function measureLineMetrics(contentRoot: HTMLElement): LineMetric[] {
  const nodes = contentRoot.querySelectorAll<HTMLElement>("[data-line-id]");
  const rootRect = contentRoot.getBoundingClientRect();
  const metrics: LineMetric[] = [];

  for (const node of nodes) {
    const lineId = node.dataset.lineId;
    if (!lineId) continue;
    metrics.push({
      lineId,
      y: node.getBoundingClientRect().top - rootRect.top,
      height: 0,
    });
  }

  if (metrics.length === 0) return metrics;

  const paddingBottom =
    Number.parseFloat(getComputedStyle(contentRoot).paddingBottom) || 0;
  const contentBottom = Math.max(
    metrics[metrics.length - 1].y,
    rootRect.height - paddingBottom,
  );

  let nextY = contentBottom;
  for (let i = metrics.length - 1; i >= 0; i -= 1) {
    const metric = metrics[i];
    const following = metrics[i + 1];
    if (following && following.y > metric.y + SAME_Y_EPSILON) {
      nextY = following.y;
    }
    metric.height = Math.max(0, nextY - metric.y);
  }

  return metrics;
}

export function indexOfLine(metrics: LineMetric[], lineId: string): number {
  return metrics.findIndex((m) => m.lineId === lineId);
}

/** Último índice cujo topo (y) está acima ou no ponto Y informado. */
function indexAtY(metrics: LineMetric[], y: number): number {
  let low = 0;
  let high = metrics.length - 1;
  let found = 0;
  while (low <= high) {
    const mid = (low + high) >> 1;
    if (metrics[mid].y <= y + POINTER_TOLERANCE_PX) {
      found = mid;
      low = mid + 1;
    } else {
      high = mid - 1;
    }
  }
  return found;
}

export function scrollTopForLine(
  metrics: LineMetric[],
  lineId: string,
  viewportHeight: number,
  pointerRatio: number,
): number | null {
  const metric = metrics.find((m) => m.lineId === lineId);
  if (!metric) return null;
  return Math.max(0, metric.y - viewportHeight * pointerRatio);
}

export function lineIdAtPointer(
  metrics: LineMetric[],
  scrollTop: number,
  viewportHeight: number,
  pointerRatio: number,
): string | null {
  if (metrics.length === 0) return null;
  const pointerY = scrollTop + viewportHeight * pointerRatio;
  return metrics[indexAtY(metrics, pointerY)].lineId;
}

/** Converte um scrollTop (px) na âncora (linha + fração) sob o ponteiro. */
export function anchorAtPointer(
  metrics: LineMetric[],
  scrollTop: number,
  viewportHeight: number,
  pointerRatio: number,
): ScrollAnchor | null {
  if (metrics.length === 0) return null;
  const pointerY = scrollTop + viewportHeight * pointerRatio;
  const metric = metrics[indexAtY(metrics, pointerY)];
  const raw = metric.height > 0 ? (pointerY - metric.y) / metric.height : 0;
  const fraction = Math.min(Math.max(raw, 0), 0.999999);
  return { lineId: metric.lineId, fraction };
}

/** Converte uma âncora no scrollTop (px) equivalente nas métricas locais. */
export function scrollTopForAnchor(
  metrics: LineMetric[],
  anchor: ScrollAnchor,
  viewportHeight: number,
  pointerRatio: number,
): number | null {
  const metric = metrics.find((m) => m.lineId === anchor.lineId);
  if (!metric) return null;
  const pointerY = metric.y + anchor.fraction * metric.height;
  return Math.max(0, pointerY - viewportHeight * pointerRatio);
}

export function pointerPads(
  viewportHeight: number,
  pointerRatio: number,
): { top: number; bottom: number } {
  return {
    top: Math.round(viewportHeight * pointerRatio),
    bottom: Math.round(viewportHeight * (1 - pointerRatio)),
  };
}
