import { useEffect, useRef } from "react";
import { getCurrentWindow } from "@tauri-apps/api/window";
import {
  startSlugProcess,
  startTpProcess,
  stopAllProcesses,
  type ServiceName,
} from "../services/processManager";
import { closeWindow } from "../services/detatchedWindows";
import { slugHealth, importScriptFile } from "../services/slugApi";
import { tpHealth } from "../services/tpApi";
import { loadStyleConfig, saveStyleConfig } from "../services/styleConfig";
import { loadSlugScript } from "../services/scriptStore";
import { pickScriptFile } from "../services/pickScriptFile";
import { TpWebSocket } from "../services/tpWebSocket";
import {
  getAppState,
  patchAppState,
  resetFollowProgress,
  setSpokenUpTo,
} from "../store/appStore";
import { activeLaudaForLine } from "../teleprompter/laudaFromLine";
import type { StyleConfig } from "../types/style";
import type { Lauda } from "../types/script";
import type { ProcessBootstrap } from "../types/messages";
import {
  broadcastScript,
  broadcastState,
  onRequestState,
  toSyncPayload,
} from "../services/windowSync";
import type { LineScrollEngine } from "../teleprompter/lineScrollEngine";
import type { ScrollAnchor } from "../teleprompter/lineMetrics";

const sharedWs = new TpWebSocket();
let bootPromise: Promise<void> | null = null;
let closeHooked = false;
let shuttingDown = false;
let reconnectTimer: number | null = null;
let reconnectAttempts = 0;
/**
 * Após um salto (ou ao iniciar a captura), o tp_process informa a palavra
 * ANTERIOR à linha alvo (progresso "falado"). Até chegar uma palavra >= este
 * id, essas posições só atualizam o progresso: não puxam a tela de volta nem
 * trocam a lauda ativa.
 */
let jumpFloorWordId: number | null = null;

const RECONNECT_BASE_MS = 500;
const RECONNECT_MAX_MS = 5_000;

const MAX_RESTARTS = 5;
const RESTART_WINDOW_MS = 60_000;
const restartHistory: Record<ServiceName, number[]> = {
  slug_process: [],
  tp_process: [],
};

const sleep = (ms: number) => new Promise((resolve) => window.setTimeout(resolve, ms));

function onServiceExit(service: ServiceName, code: number | null): void {
  if (shuttingDown) return;
  patchAppState({
    ...(service === "tp_process"
      ? { tpBoot: null, captureStatus: "idle" as const, trackingState: null }
      : { slugBoot: null }),
    servicesReady: false,
    statusMessage: `${service} encerrou (code=${code ?? "?"}) — reiniciando…`,
  });
  void broadcastState(getAppState());
  void restartService(service);
}

/** Reinicia um sidecar que caiu, com backoff e limite de tentativas por minuto. */
async function restartService(service: ServiceName): Promise<void> {
  const now = Date.now();
  const history = restartHistory[service].filter((t) => now - t < RESTART_WINDOW_MS);
  if (history.length >= MAX_RESTARTS) {
    patchAppState({
      servicesReady: false,
      statusMessage: `${service} caiu repetidamente — reinicie o aplicativo`,
    });
    void broadcastState(getAppState());
    return;
  }
  history.push(now);
  restartHistory[service] = history;

  await sleep(1_000 * history.length);
  if (shuttingDown) return;

  try {
    if (service === "tp_process") {
      const tpBoot = await startTpProcess((code) => onServiceExit("tp_process", code));
      await tpHealth(tpBoot);
      patchAppState({ tpBoot });
      connectTp(tpBoot);
    } else {
      const slugBoot = await startSlugProcess((code) => onServiceExit("slug_process", code));
      await slugHealth(slugBoot);
      patchAppState({ slugBoot });
    }
    const state = getAppState();
    patchAppState({
      servicesReady: Boolean(state.tpBoot && state.slugBoot),
      statusMessage: `${service} reiniciado`,
    });
    void broadcastState(getAppState());
  } catch (error) {
    // Falha no start não dispara onServiceExit (o processo nem registrou): tenta de novo.
    patchAppState({
      statusMessage: `Falha ao reiniciar ${service}: ${
        error instanceof Error ? error.message : String(error)
      }`,
    });
    void restartService(service);
  }
}

function scheduleReconnect(boot: ProcessBootstrap): void {
  if (shuttingDown || reconnectTimer !== null) return;
  const delay = Math.min(
    RECONNECT_MAX_MS,
    RECONNECT_BASE_MS * 2 ** Math.min(reconnectAttempts, 4),
  );
  reconnectAttempts += 1;
  reconnectTimer = window.setTimeout(() => {
    reconnectTimer = null;
    // Só reconecta se o tp_process ainda for o mesmo (não foi reiniciado/parado).
    if (!shuttingDown && getAppState().tpBoot === boot) connectTp(boot);
  }, delay);
}

function connectTp(boot: ProcessBootstrap): void {
  sharedWs.connect(boot, {
    onOpen: () => {
      reconnectAttempts = 0;
      patchAppState({ statusMessage: "Serviços prontos" });
      void broadcastState(getAppState());
    },
    onMessage: (msg) => {
      if (msg.type === "status") {
        // A confirmação do tp_process é o que liga a captura de fato.
        const captureStatus =
          getAppState().captureStatus === "starting"
            ? "listening"
            : getAppState().captureStatus;
        patchAppState({
          trackingState: msg.state,
          captureStatus,
          ...(captureStatus === "listening" ? { statusMessage: "Captura ativa" } : {}),
        });
        void broadcastState(getAppState());
        return;
      }
      if (msg.type === "error") {
        const starting = getAppState().captureStatus === "starting";
        patchAppState({
          // Falha ao iniciar (modelo ausente, microfone etc.): não fingir que está ouvindo.
          ...(starting ? { captureStatus: "error" as const } : {}),
          captureError: msg.detail,
          statusMessage: msg.detail,
        });
        void broadcastState(getAppState());
        return;
      }
      if (msg.type === "position") {
        const state = getAppState();
        if (jumpFloorWordId !== null && msg.word_id < jumpFloorWordId) {
          patchAppState({ spokenUpTo: msg.word_id });
          void broadcastState(getAppState());
          return;
        }
        jumpFloorWordId = null;
        setSpokenUpTo(msg.word_id);
        const activeLaudaId = activeLaudaForLine(
          state.script?.laudas ?? [],
          state.script?.visual_lines ?? [],
          msg.line_id,
        );
        patchAppState({
          currentLineId: msg.line_id,
          activeLaudaId,
        });
        void broadcastState(getAppState());
      }
    },
    onClose: () => {
      // O tp_process para a captura ao perder o WebSocket.
      patchAppState({
        captureStatus: "idle",
        trackingState: null,
        statusMessage: shuttingDown
          ? "Encerrando…"
          : "WebSocket desconectado — reconectando…",
      });
      void broadcastState(getAppState());
      scheduleReconnect(boot);
    },
  });
}

async function ensureServices(): Promise<void> {
  if (bootPromise) return bootPromise;

  bootPromise = (async () => {
    patchAppState({ statusMessage: "Carregando estilo…" });
    const style = await loadStyleConfig();
    patchAppState({ style });

    const script = await loadSlugScript();
    patchAppState({
      script,
      statusMessage: script
        ? `Roteiro: ${script.meta.program_name}`
        : "Sem roteiro carregado",
    });

    patchAppState({ statusMessage: "Iniciando slug_process…" });
    const slugBoot = await startSlugProcess((code) => onServiceExit("slug_process", code));
    await slugHealth(slugBoot);
    patchAppState({ slugBoot });

    patchAppState({ statusMessage: "Iniciando tp_process…" });
    const tpBoot = await startTpProcess((code) => onServiceExit("tp_process", code));
    await tpHealth(tpBoot);
    patchAppState({
      tpBoot,
      servicesReady: true,
      statusMessage: "Serviços prontos",
    });

    connectTp(tpBoot);

    void broadcastScript(getAppState().script);
    void broadcastState(getAppState());
  })().catch((error) => {
    bootPromise = null;
    patchAppState({
      servicesReady: false,
      captureError: error instanceof Error ? error.message : String(error),
      statusMessage:
        error instanceof Error ? error.message : "Falha ao iniciar serviços",
    });
    throw error;
  });

  return bootPromise;
}

/**
 * Progresso "falado" ao saltar para uma linha: tudo antes dela, nada depois.
 * Sem isso, voltar para uma lauda anterior deixava o trecho à frente marcado.
 */
/** Primeiro word_id na linha alvo ou depois dela (null se não houver). */
function firstWordAtOrAfter(lineId: string | null): number | null {
  const script = getAppState().script;
  if (!script || !lineId) return null;
  const order = new Map(script.visual_lines.map((line, index) => [line.id, index]));
  const target = order.get(lineId) ?? -1;
  const word = script.matching_words.find(
    (item) => (order.get(item.line_id) ?? -1) >= target,
  );
  return word ? word.id : null;
}

function progressBeforeLine(
  lineId: string,
): { spokenUpTo: number; currentWordId: null } {
  const script = getAppState().script;
  jumpFloorWordId = firstWordAtOrAfter(lineId);
  if (!script) return { spokenUpTo: -1, currentWordId: null };
  const order = new Map(script.visual_lines.map((line, index) => [line.id, index]));
  const target = order.get(lineId) ?? -1;
  // matching_words segue a ordem das linhas: o primeiro na linha alvo (ou depois) delimita.
  const firstAt = script.matching_words.find(
    (word) => (order.get(word.line_id) ?? -1) >= target,
  );
  const spokenUpTo = firstAt
    ? firstAt.id - 1
    : script.matching_words.length
      ? script.matching_words[script.matching_words.length - 1].id
      : -1;
  return { spokenUpTo, currentWordId: null };
}

export function useTeprogBootstrap() {
  const wsRef = useRef(sharedWs);
  const operatorEngineRef = useRef<LineScrollEngine | null>(null);
  const onAirEngineRef = useRef<LineScrollEngine | null>(null);

  useEffect(() => {
    void ensureServices();

    let unlistenRequest: (() => void) | undefined;
    void onRequestState(() => {
      void broadcastScript(getAppState().script);
      void broadcastState(getAppState());
    }).then((fn) => {
      unlistenRequest = fn;
    });

    if (!closeHooked) {
      closeHooked = true;
      void getCurrentWindow().onCloseRequested(async () => {
        shuttingDown = true;
        if (reconnectTimer !== null) window.clearTimeout(reconnectTimer);
        sharedWs.close();
        // Sem o main os sidecars param: fecha as janelas destacadas junto,
        // senão ficariam abertas sem backend (e manteriam o app vivo).
        await Promise.allSettled([closeWindow("operator"), closeWindow("onair")]);
        await stopAllProcesses();
      });
    }

    return () => {
      unlistenRequest?.();
    };
  }, []);

  const importScript = async () => {
    const boot = getAppState().slugBoot;
    if (!boot) return;

    const picked = await pickScriptFile();
    if (!picked) return;

    patchAppState({ statusMessage: "Importando roteiro…" });
    await importScriptFile(boot, picked.name, picked.name, picked.bytes);
    const script = await loadSlugScript();
    resetFollowProgress();
    patchAppState({
      script,
      activeLaudaId: null,
      statusMessage: script
        ? `Roteiro: ${script.meta.program_name}`
        : "Importação concluída",
    });
    void broadcastScript(script);
    void broadcastState(getAppState());
  };

  const saveStyle = async (style: StyleConfig) => {
    await saveStyleConfig(style);
    patchAppState({ style });
    void broadcastState(getAppState());
  };

  const jumpToLauda = (lauda: Lauda) => {
    const lineId = lauda.first_line_id;
    if (!lineId) return;
    patchAppState({
      activeLaudaId: lauda.id,
      currentLineId: lineId,
      ...progressBeforeLine(lineId),
      followResetSeq: getAppState().followResetSeq + 1,
    });
    operatorEngineRef.current?.setTargetLine(lineId, { instant: true });
    onAirEngineRef.current?.setTargetLine(lineId, { instant: true });

    const ws = wsRef.current;
    if (ws.connected && getAppState().captureStatus === "listening") {
      ws.send({
        type: "position",
        line_id: lineId,
        page: lauda.id,
        is_page_jump: true,
      });
    }
    void broadcastState(getAppState());
  };

  const jumpToStart = () => {
    const first = getAppState().script?.visual_lines[0]?.id ?? null;
    patchAppState({
      activeLaudaId: null,
      currentLineId: first,
      currentWordId: null,
      spokenUpTo: -1,
      followResetSeq: getAppState().followResetSeq + 1,
    });
    // Início do roteiro: a primeira palavra (id 0) já está "na frente".
    jumpFloorWordId = null;
    if (first) {
      operatorEngineRef.current?.setTargetLine(first, { instant: true });
      onAirEngineRef.current?.setTargetLine(first, { instant: true });
      if (
        wsRef.current.connected &&
        getAppState().captureStatus === "listening"
      ) {
        wsRef.current.send({
          type: "position",
          line_id: first,
          is_page_jump: true,
        });
      }
    }
    void broadcastState(getAppState());
  };

  const toggleCapture = () => {
    const state = getAppState();
    const ws = wsRef.current;
    if (!ws.connected) {
      patchAppState({ statusMessage: "WebSocket indisponível" });
      return;
    }

    if (
      state.captureStatus === "listening" ||
      state.captureStatus === "starting"
    ) {
      ws.send({ type: "operational", state: false });
      patchAppState({
        captureStatus: "idle",
        statusMessage: "Captura parada",
      });
      void broadcastState(getAppState());
      return;
    }

    patchAppState({
      captureStatus: "starting",
      captureError: null,
      statusMessage: "Iniciando captura…",
    });
    try {
      // A posição inicial do tp_process é a palavra anterior à linha atual.
      jumpFloorWordId = firstWordAtOrAfter(state.currentLineId);
      // "listening" só após o status de confirmação do tp_process (ver connectTp).
      ws.send({
        type: "operational",
        state: true,
        line_id: state.currentLineId,
      });
      void broadcastState(getAppState());
    } catch (error) {
      patchAppState({
        captureStatus: "error",
        captureError: error instanceof Error ? error.message : String(error),
      });
      void broadcastState(getAppState());
    }
  };

  const toggleOperatorMode = () => {
    const enabling = !getAppState().operatorMode;
    // Ao ligar, descarta âncora antiga: o Operador publica a atual ao ativar o scroll livre.
    patchAppState({
      operatorMode: enabling,
      ...(enabling ? { operatorAnchor: null } : {}),
    });
    void broadcastState(getAppState());
  };

  const onOperatorScroll = (payload: {
    anchor: ScrollAnchor;
    lineId: string;
  }) => {
    const state = getAppState();
    if (!state.operatorMode) return;
    const activeLaudaId = activeLaudaForLine(
      state.script?.laudas ?? [],
      state.script?.visual_lines ?? [],
      payload.lineId,
    );
    patchAppState({
      operatorAnchor: payload.anchor,
      currentLineId: payload.lineId,
      activeLaudaId,
    });
  };

  return {
    importScript,
    saveStyle,
    jumpToLauda,
    jumpToStart,
    toggleCapture,
    toggleOperatorMode,
    onOperatorScroll,
    operatorEngineRef,
    onAirEngineRef,
    wsRef,
    syncPayload: () => toSyncPayload(getAppState()),
  };
}
