/**
 * Modelo de movimento do teleprompter: imita um operador girando o botão de
 * rolagem, em vez de "pular" linha a linha.
 *
 * Ideia:
 * - Cada palavra reconhecida vira uma âncora (scrollTop em px onde a palavra
 *   fica sob o ponteiro). As âncoras chegam em rajadas irregulares (ASR).
 * - A velocidade desejada = ritmo estimado de leitura (px/s, feed-forward)
 *   + uma correção proporcional ao erro até a âncora.
 * - A velocidade real segue a desejada por dois filtros exponenciais em série
 *   (≈ mola criticamente amortecida): aceleração contínua, sem trancos, e
 *   independente da taxa de quadros (usa dt real).
 * - Silêncio: o ritmo desaparece suavemente até parar (sem rastejar).
 * - Correções para trás são lentas; saltos grandes viram corte seco (snap).
 *
 * Módulo puro (sem DOM) para ser testável.
 */

export type ScrollTuning = {
  /** Correção proporcional: fração do erro corrigida por segundo (1/s). */
  correctionGain: number;
  /** Velocidade máxima da correção para frente (px/s). */
  maxCatchupSpeed: number;
  /** Velocidade máxima para trás (px/s): só ajustes suaves. */
  maxBackSpeed: number;
  /** Velocidade máxima absoluta (px/s). */
  maxSpeed: number;
  /** Aceleração máxima (px/s²). */
  maxAccel: number;
  /** Constante de tempo do 1º filtro (s): suaviza o alvo de velocidade. */
  targetSmoothing: number;
  /** Constante de tempo do 2º filtro (s): inércia da "mão". */
  velocitySmoothing: number;
  /** Sem palavras novas por este tempo (s), o ritmo começa a sumir. */
  pauseStart: number;
  /** Ritmo zerado após este tempo de silêncio (s). */
  pauseEnd: number;
  /** Janela da estimativa de ritmo (s). */
  paceWindow: number;
  /** Peso de cada nova medida na média móvel do ritmo (0..1). */
  paceAlpha: number;
  /** Ritmo máximo aceito (px/s). */
  maxPace: number;
  /**
   * Quanto pode adiantar-se à última palavra falada, em "palavras" (fração da
   * distância média entre palavras). Adiantado assim, o ritmo some e o texto
   * desacelera sem voltar; só erros maiores que isso corrigem para trás.
   */
  leadWords: number;
  /** Erros maiores que isto (fração da altura visível) viram corte seco. */
  snapViewportFraction: number;
  /** Passo máximo de integração (s): evita saltos após aba/janela pausada. */
  maxDt: number;
};

export const DEFAULT_SCROLL_TUNING: ScrollTuning = {
  correctionGain: 1.6,
  maxCatchupSpeed: 420,
  maxBackSpeed: 45,
  maxSpeed: 900,
  maxAccel: 700,
  targetSmoothing: 0.18,
  velocitySmoothing: 0.22,
  pauseStart: 0.7,
  pauseEnd: 1.6,
  paceWindow: 3,
  paceAlpha: 0.35,
  maxPace: 260,
  leadWords: 0.5,
  snapViewportFraction: 0.75,
  maxDt: 0.05,
};

type PaceSample = { px: number; t: number };

export type MotionSnapshot = {
  position: number;
  velocity: number;
  anchor: number;
  pace: number;
  moving: boolean;
};

function smoothstep(edge0: number, edge1: number, x: number): number {
  if (edge1 <= edge0) return x >= edge1 ? 1 : 0;
  const t = Math.min(1, Math.max(0, (x - edge0) / (edge1 - edge0)));
  return t * t * (3 - 2 * t);
}

function clamp(value: number, min: number, max: number): number {
  return Math.min(max, Math.max(min, value));
}

export class ScrollMotion {
  private tuning: ScrollTuning;
  private position = 0;
  private velocity = 0;
  /** Saída do 1º filtro (alvo de velocidade suavizado). */
  private smoothedDesired = 0;
  private anchor = 0;
  private hasAnchor = false;
  private lastAnchorAt = -Infinity;
  private pace = 0;
  /** Distância média (px) entre âncoras consecutivas de fala. */
  private wordStep = 0;
  private samples: PaceSample[] = [];
  private minPosition = 0;
  private maxPosition = Number.POSITIVE_INFINITY;

  constructor(tuning: ScrollTuning = DEFAULT_SCROLL_TUNING) {
    this.tuning = { ...tuning };
  }

  setTuning(tuning: ScrollTuning): void {
    this.tuning = { ...tuning };
  }

  setBounds(min: number, max: number): void {
    this.minPosition = min;
    this.maxPosition = Math.max(min, max);
    this.position = clamp(this.position, this.minPosition, this.maxPosition);
  }

  /** Corte seco: posição = alvo, tudo parado, ritmo zerado (próximo início com ease-in). */
  snapTo(position: number): void {
    this.position = clamp(position, this.minPosition, this.maxPosition);
    this.anchor = this.position;
    this.hasAnchor = true;
    this.velocity = 0;
    this.smoothedDesired = 0;
    this.pace = 0;
    this.wordStep = 0;
    this.samples = [];
    this.lastAnchorAt = -Infinity;
  }

  /** Mantém o movimento, só sincroniza a posição (ex.: scroll externo). */
  syncPosition(position: number): void {
    this.position = clamp(position, this.minPosition, this.maxPosition);
  }

  /**
   * Nova âncora (scrollTop onde a palavra atual fica sob o ponteiro).
   * `now` em segundos. `countsForPace`: false para alvos que não são fala
   * (ex.: alvo de linha sem palavra), que não devem alterar o ritmo.
   *
   * Retorna true se o erro era grande o bastante para virar corte seco.
   */
  pushAnchor(
    anchor: number,
    now: number,
    viewportHeight: number,
    countsForPace = true,
  ): boolean {
    const target = clamp(anchor, this.minPosition, this.maxPosition);
    const snapDistance = viewportHeight * this.tuning.snapViewportFraction;
    if (!this.hasAnchor || Math.abs(target - this.position) > snapDistance) {
      this.snapTo(target);
      return true;
    }

    if (countsForPace) {
      const step = target - this.anchor;
      if (step > 0) {
        this.wordStep = this.wordStep === 0 ? step : this.wordStep + (step - this.wordStep) * 0.3;
      }
      if (target < this.anchor) {
        // Âncora voltou (correção do matcher): o histórico não vale mais.
        this.samples = [];
      }
      this.samples.push({ px: target, t: now });
      const windowStart = now - this.tuning.paceWindow;
      while (this.samples.length > 2 && this.samples[0].t < windowStart) {
        this.samples.shift();
      }
      const first = this.samples[0];
      const span = now - first.t;
      if (this.samples.length >= 2 && span >= 0.3) {
        const raw = clamp((target - first.px) / span, 0, this.tuning.maxPace);
        this.pace += (raw - this.pace) * this.tuning.paceAlpha;
      }
      this.lastAnchorAt = now;
    }

    this.anchor = target;
    return false;
  }

  /** Avança a simulação. `now` em segundos; `dt` em segundos (será limitado). */
  step(dt: number, now: number): MotionSnapshot {
    const t = this.tuning;
    const h = clamp(dt, 0, t.maxDt);
    if (h > 0 && this.hasAnchor) {
      const silence = now - this.lastAnchorAt;
      const fade = 1 - smoothstep(t.pauseStart, t.pauseEnd, silence);
      const error = this.anchor - this.position;
      // Adiantado até `leadLimit`: o ritmo some aos poucos e não há correção
      // para trás (o texto só desacelera). Além disso, corrige devagar.
      const leadLimit = Math.max(1, this.wordStep * t.leadWords);
      // Freia antecipando a inércia dos filtros (como a mão de um operador).
      const lag = t.targetSmoothing + t.velocitySmoothing;
      const ahead = -error + Math.max(0, this.velocity) * lag;
      const leadFactor = 1 - smoothstep(0, leadLimit, ahead);
      const feedForward = this.pace * fade * leadFactor;

      const correction =
        ahead > 0 && ahead <= leadLimit
          ? 0
          : clamp(
              (ahead > 0 ? leadLimit - ahead : error) * t.correctionGain,
              -t.maxBackSpeed,
              t.maxCatchupSpeed,
            );
      const desired = clamp(feedForward + correction, -t.maxBackSpeed, t.maxSpeed);

      // Dois filtros exponenciais exatos para dt variável.
      const a1 = 1 - Math.exp(-h / t.targetSmoothing);
      this.smoothedDesired += (desired - this.smoothedDesired) * a1;
      const a2 = 1 - Math.exp(-h / t.velocitySmoothing);
      let nextVelocity = this.velocity + (this.smoothedDesired - this.velocity) * a2;

      const maxDelta = t.maxAccel * h;
      nextVelocity = clamp(nextVelocity, this.velocity - maxDelta, this.velocity + maxDelta);

      // Integração trapezoidal (mais estável entre taxas de quadro diferentes).
      let nextPosition = this.position + ((this.velocity + nextVelocity) / 2) * h;
      if (nextPosition <= this.minPosition || nextPosition >= this.maxPosition) {
        nextPosition = clamp(nextPosition, this.minPosition, this.maxPosition);
        nextVelocity = 0;
        this.smoothedDesired = 0;
      }
      this.position = nextPosition;
      this.velocity = nextVelocity;
    }
    return this.snapshot(now);
  }

  snapshot(now: number): MotionSnapshot {
    const silence = now - this.lastAnchorAt;
    const settled =
      Math.abs(this.velocity) < 0.5 &&
      Math.abs(this.smoothedDesired) < 0.5 &&
      Math.abs(this.anchor - this.position) < 0.5 &&
      (this.pace === 0 || silence >= this.tuning.pauseEnd);
    return {
      position: this.position,
      velocity: this.velocity,
      anchor: this.anchor,
      pace: this.pace,
      moving: this.hasAnchor && !settled,
    };
  }
}
