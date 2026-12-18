import { useCallback, useEffect, useRef, useState } from "react";
import { Header } from "./components/Header";
import { RetrancasSidebar } from "./components/RetrancasSidebar";
import { OperatorPanel } from "./components/OperatorPanel";
import { OnAirPanel } from "./components/OnAirPanel";
import type { ScrollSyncPayload } from "./components/TeleprompterPanel";
import { LayoutPopup } from "./components/menu/LayoutPopup";
import { MicPopup } from "./components/menu/MicPopup";
import { ScrollTuningPanel } from "./components/ScrollTuningPanel";
import { useAppStore } from "./hooks/useAppStore";
import { useTeprogBootstrap } from "./hooks/useTeprogBootstrap";
import {
  openOnAirWindow,
  openOperatorWindow,
} from "./services/detatchedWindows";
import {
  broadcastOperatorScroll,
  broadcastState,
  onOperatorScroll,
} from "./services/windowSync";
import { patchAppState, getAppState } from "./store/appStore";
import type { LineScrollEngine } from "./teleprompter/lineScrollEngine";
import type { StyleConfig } from "./types/style";

function MainApp() {
  const state = useAppStore();
  const api = useTeprogBootstrap();
  const [layoutOpen, setLayoutOpen] = useState(false);
  const [micOpen, setMicOpen] = useState(false);

  const apiRef = useRef(api);
  apiRef.current = api;

  // Eventos vindos de outras janelas (ex.: Operador destacado). O eco do próprio main é ignorado.
  useEffect(() => {
    let unlisten: (() => void) | undefined;
    void onOperatorScroll((payload) => {
      apiRef.current.onOperatorScroll(payload);
    }).then((fn) => {
      unlisten = fn;
    });
    return () => unlisten?.();
  }, []);

  const detachOperator = useCallback(async () => {
    patchAppState({ operatorDetached: true });
    const win = await openOperatorWindow();
    void win.onCloseRequested(async () => {
      patchAppState({ operatorDetached: false });
      void broadcastState(getAppState());
    });
    void broadcastState(getAppState());
  }, []);

  const detachOnAir = useCallback(async () => {
    patchAppState({ onAirDetached: true });
    const win = await openOnAirWindow();
    void win.onCloseRequested(async () => {
      patchAppState({ onAirDetached: false });
      void broadcastState(getAppState());
    });
    void broadcastState(getAppState());
  }, []);

  const handleOperatorScroll = useCallback(
    (payload: ScrollSyncPayload) => {
      api.onOperatorScroll(payload);
      if (getAppState().operatorMode) {
        void broadcastOperatorScroll(payload);
      }
    },
    [api],
  );

  const setOperatorEngine = useCallback((engine: LineScrollEngine | null) => {
    api.operatorEngineRef.current = engine;
  }, [api]);

  const setOnAirEngine = useCallback((engine: LineScrollEngine | null) => {
    api.onAirEngineRef.current = engine;
  }, [api]);

  return (
    <div className="flex h-full flex-col bg-bg_dark text-d_font">
      <Header
        programName={state.script?.meta.program_name ?? null}
        servicesReady={state.servicesReady}
        captureStatus={state.captureStatus}
        operatorMode={state.operatorMode}
        statusMessage={state.statusMessage}
        onImport={() => void api.importScript()}
        onOpenMic={() => setMicOpen(true)}
        onOpenLayout={() => setLayoutOpen(true)}
        onToggleCapture={api.toggleCapture}
        onToggleOperatorMode={api.toggleOperatorMode}
      />

      <div className="flex min-h-0 flex-1">
        <RetrancasSidebar
          laudas={state.script?.laudas ?? []}
          programName={state.script?.meta.program_name ?? null}
          selectedId={state.activeLaudaId}
          onSelect={api.jumpToLauda}
          onSelectStart={api.jumpToStart}
        />
        <OperatorPanel
          script={state.script}
          style={state.style}
          currentLineId={state.currentLineId}
          currentWordId={state.currentWordId}
          spokenUpTo={state.spokenUpTo}
          operatorMode={state.operatorMode}
          resumeSignal={state.followResetSeq}
          detached={state.operatorDetached}
          onDetach={() => void detachOperator()}
          onScrollSync={handleOperatorScroll}
          onEngineReady={setOperatorEngine}
        />
        <OnAirPanel
          resumeSignal={state.followResetSeq}
          script={state.script}
          style={state.style}
          currentLineId={state.currentLineId}
          currentWordId={state.currentWordId}
          spokenUpTo={state.spokenUpTo}
          operatorMode={state.operatorMode}
          operatorAnchor={state.operatorAnchor}
          captureStatus={state.captureStatus}
          detached={state.onAirDetached}
          onDetach={() => void detachOnAir()}
          onEngineReady={setOnAirEngine}
        />
      </div>

      {layoutOpen ? (
        <LayoutPopup
          style={state.style}
          onClose={() => setLayoutOpen(false)}
          onSave={(style) => {
            void api.saveStyle(style);
            setLayoutOpen(false);
          }}
        />
      ) : null}

      {micOpen && state.tpBoot ? (
        <MicPopup boot={state.tpBoot} onClose={() => setMicOpen(false)} />
      ) : null}
    </div>
  );
}

/**
 * Cada evento chega com um objeto `style` novo (desserializado); manter a mesma
 * referência quando nada mudou evita re-renderizar todas as linhas a cada palavra.
 */
function withStableStyle<T extends { style: StyleConfig }>(payload: T): T {
  const current = getAppState().style;
  return JSON.stringify(current) === JSON.stringify(payload.style)
    ? { ...payload, style: current }
    : payload;
}

function OperatorWindowApp() {
  const state = useAppStore();

  useEffect(() => {
    let unlistenScript: (() => void) | undefined;
    let unlistenState: (() => void) | undefined;
    let unlistenScroll: (() => void) | undefined;

    let disposed = false;

    void import("./services/windowSync").then(async (sync) => {
      // Escuta ANTES de pedir o estado: senão a resposta do main pode chegar
      // antes do listener e a janela fica vazia até a próxima mudança.
      const offScript = await sync.onScript((script) => {
        patchAppState({ script });
      });
      const offState = await sync.onState((payload) => {
        patchAppState(withStableStyle(payload));
      });
      const offScroll = await sync.onOperatorScroll((payload) => {
        patchAppState({
          operatorAnchor: payload.anchor,
          currentLineId: payload.lineId,
        });
      });
      if (disposed) {
        offScript();
        offState();
        offScroll();
        return;
      }
      unlistenScript = offScript;
      unlistenState = offState;
      unlistenScroll = offScroll;
      await sync.requestState();
    });

    return () => {
      disposed = true;
      unlistenScript?.();
      unlistenState?.();
      unlistenScroll?.();
    };
  }, []);

  const handleScroll = (payload: ScrollSyncPayload) => {
    patchAppState({
      operatorAnchor: payload.anchor,
      currentLineId: payload.lineId,
    });
    void broadcastOperatorScroll(payload);
  };

  return (
    <div className="h-full bg-bg_dark text-d_font">
      <OperatorPanel
        script={state.script}
        style={state.style}
        currentLineId={state.currentLineId}
        currentWordId={state.currentWordId}
        spokenUpTo={state.spokenUpTo}
        operatorMode={state.operatorMode}
        resumeSignal={state.followResetSeq}
        detached={false}
        onDetach={() => undefined}
        onScrollSync={handleScroll}
      />
    </div>
  );
}

function OnAirWindowApp() {
  const state = useAppStore();

  useEffect(() => {
    let unlistenScript: (() => void) | undefined;
    let unlistenState: (() => void) | undefined;
    let unlistenScroll: (() => void) | undefined;

    let disposed = false;

    void import("./services/windowSync").then(async (sync) => {
      // Escuta ANTES de pedir o estado: senão a resposta do main pode chegar
      // antes do listener e a janela fica vazia até a próxima mudança.
      const offScript = await sync.onScript((script) => {
        patchAppState({ script });
      });
      const offState = await sync.onState((payload) => {
        patchAppState(withStableStyle(payload));
      });
      const offScroll = await sync.onOperatorScroll((payload) => {
        patchAppState({
          operatorAnchor: payload.anchor,
          currentLineId: payload.lineId,
        });
      });
      if (disposed) {
        offScript();
        offState();
        offScroll();
        return;
      }
      unlistenScript = offScript;
      unlistenState = offState;
      unlistenScroll = offScroll;
      await sync.requestState();
    });

    return () => {
      disposed = true;
      unlistenScript?.();
      unlistenState?.();
      unlistenScroll?.();
    };
  }, []);

  return (
    <div className="h-full bg-black text-d_font">
      <OnAirPanel
          resumeSignal={state.followResetSeq}
        script={state.script}
        style={state.style}
        currentLineId={state.currentLineId}
        currentWordId={state.currentWordId}
        spokenUpTo={state.spokenUpTo}
        operatorMode={state.operatorMode}
        operatorAnchor={state.operatorAnchor}
        captureStatus={state.captureStatus}
        detached={false}
        fillWindow
        onDetach={() => undefined}
      />
    </div>
  );
}

export default function App() {
  const hash = window.location.hash.replace(/^#\/?/, "");
  const content =
    hash === "operator" ? <OperatorWindowApp /> : hash === "onair" ? <OnAirWindowApp /> : <MainApp />;

  return (
    <>
      {content}
      <ScrollTuningPanel />
    </>
  );
}
