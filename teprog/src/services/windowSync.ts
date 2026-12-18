import { emit, listen, type UnlistenFn } from "@tauri-apps/api/event";
import { getCurrentWindow } from "@tauri-apps/api/window";
import type { AppState } from "../store/appStore";
import type { SlugScript } from "../types/script";
import type { ScrollAnchor } from "../teleprompter/lineMetrics";

export const STATE_EVENT = "teprog://state";
export const OPERATOR_SCROLL_EVENT = "teprog://operator-scroll";
export const REQUEST_STATE_EVENT = "teprog://request-state";
/** Roteiro completo: enviado só quando muda (import/boot) ou a pedido, nunca por palavra. */
export const SCRIPT_EVENT = "teprog://script";

export type SyncStatePayload = Pick<
  AppState,
  | "style"
  | "operatorMode"
  | "captureStatus"
  | "currentLineId"
  | "currentWordId"
  | "spokenUpTo"
  | "activeLaudaId"
  | "trackingState"
  | "operatorAnchor"
  | "followResetSeq"
  | "operatorDetached"
  | "onAirDetached"
>;

export type OperatorScrollPayload = {
  anchor: ScrollAnchor;
  lineId: string;
  /** Label da janela que originou o evento (para ignorar o próprio eco). */
  source: string;
};

let cachedWindowLabel: string | null = null;

/** Label da janela atual ("main", "operator", "onair"). */
export function getWindowLabel(): string {
  if (cachedWindowLabel) return cachedWindowLabel;
  try {
    cachedWindowLabel = getCurrentWindow().label;
  } catch {
    cachedWindowLabel = "main";
  }
  return cachedWindowLabel;
}

export function toSyncPayload(state: AppState): SyncStatePayload {
  return {
    style: state.style,
    operatorMode: state.operatorMode,
    captureStatus: state.captureStatus,
    currentLineId: state.currentLineId,
    currentWordId: state.currentWordId,
    spokenUpTo: state.spokenUpTo,
    activeLaudaId: state.activeLaudaId,
    trackingState: state.trackingState,
    operatorAnchor: state.operatorAnchor,
    followResetSeq: state.followResetSeq,
    operatorDetached: state.operatorDetached,
    onAirDetached: state.onAirDetached,
  };
}

export async function broadcastState(state: AppState): Promise<void> {
  await emit(STATE_EVENT, toSyncPayload(state));
}

export async function broadcastScript(script: SlugScript | null): Promise<void> {
  await emit(SCRIPT_EVENT, { script });
}

export async function onScript(
  handler: (script: SlugScript | null) => void,
): Promise<UnlistenFn> {
  return listen<{ script: SlugScript | null }>(SCRIPT_EVENT, (event) =>
    handler(event.payload.script),
  );
}

export async function broadcastOperatorScroll(
  payload: Omit<OperatorScrollPayload, "source">,
): Promise<void> {
  await emit(OPERATOR_SCROLL_EVENT, { ...payload, source: getWindowLabel() });
}

export async function requestState(): Promise<void> {
  await emit(REQUEST_STATE_EVENT, {});
}

export async function onState(
  handler: (payload: SyncStatePayload) => void,
): Promise<UnlistenFn> {
  return listen<SyncStatePayload>(STATE_EVENT, (event) => handler(event.payload));
}

export async function onOperatorScroll(
  handler: (payload: OperatorScrollPayload) => void,
): Promise<UnlistenFn> {
  const own = getWindowLabel();
  return listen<OperatorScrollPayload>(OPERATOR_SCROLL_EVENT, (event) => {
    if (event.payload.source === own) return;
    handler(event.payload);
  });
}

export async function onRequestState(
  handler: () => void,
): Promise<UnlistenFn> {
  return listen(REQUEST_STATE_EVENT, () => handler());
}
