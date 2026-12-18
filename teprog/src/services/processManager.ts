import { Command, type Child } from "@tauri-apps/plugin-shell";
import type { ProcessBootstrap } from "../types/messages";

export type ServiceName = "slug_process" | "tp_process";

type ManagedProcess = {
  child: Child;
  bootstrap: ProcessBootstrap | null;
};

/** Chamado quando um sidecar já iniciado encerra sem ter sido parado por nós. */
export type UnexpectedExitHandler = (code: number | null) => void;

const BOOTSTRAP_TIMEOUT_MS = 60_000;

const managed = new Map<ServiceName, ManagedProcess>();

function tryParseBootstrap(line: string): ProcessBootstrap | null {
  const trimmed = line.trim();
  if (!trimmed.startsWith("{")) return null;
  try {
    const parsed = JSON.parse(trimmed) as ProcessBootstrap;
    if (
      (parsed.service === "slug_process" || parsed.service === "tp_process") &&
      typeof parsed.port === "number" &&
      typeof parsed.token === "string"
    ) {
      return parsed;
    }
  } catch {
    /* ignore non-json lines */
  }
  return null;
}

async function killQuietly(child: Child | null): Promise<void> {
  if (!child) return;
  try {
    await child.kill();
  } catch {
    /* already dead */
  }
}

async function spawnService(
  service: ServiceName,
  sidecarName: string,
  onUnexpectedExit?: UnexpectedExitHandler,
): Promise<ProcessBootstrap> {
  await stopService(service);

  const command = Command.sidecar(sidecarName);
  let child: Child | null = null;
  let entry: ManagedProcess | null = null;
  let settled = false;
  let failed = false;
  let booted: ProcessBootstrap | null = null;
  let exitCodeBeforeRegister: number | null | undefined;
  let resolveBootstrap!: (value: ProcessBootstrap) => void;
  let rejectBootstrap!: (reason?: unknown) => void;
  const bootstrapPromise = new Promise<ProcessBootstrap>((resolve, reject) => {
    resolveBootstrap = resolve;
    rejectBootstrap = reject;
  });

  // Falha antes do bootstrap: mata o filho para não deixar processo órfão.
  const fail = (error: unknown) => {
    if (settled) return;
    settled = true;
    failed = true;
    window.clearTimeout(timeout);
    if (entry && managed.get(service) === entry) managed.delete(service);
    void killQuietly(child);
    rejectBootstrap(error);
  };

  const timeout = window.setTimeout(() => {
    fail(new Error(`Timeout ao iniciar ${service} (stdout sem JSON)`));
  }, BOOTSTRAP_TIMEOUT_MS);

  const onLine = (line: string) => {
    if (settled) return;
    const boot = tryParseBootstrap(line);
    if (!boot) return;
    settled = true;
    window.clearTimeout(timeout);
    booted = boot;
    if (entry) entry.bootstrap = boot;
    resolveBootstrap(boot);
  };

  command.stdout.on("data", onLine);
  command.stderr.on("data", onLine);
  command.on("error", (error) => fail(error));
  command.on("close", (data) => {
    if (!settled) {
      fail(new Error(`${service} encerrou antes do bootstrap (code=${data.code})`));
      return;
    }
    if (!entry) {
      // Encerrou logo após o bootstrap, antes do spawn() retornar.
      exitCodeBeforeRegister = data.code;
      return;
    }
    // Só é inesperado se ainda for o processo registrado (stopService remove antes de matar).
    if (managed.get(service) === entry) {
      managed.delete(service);
      onUnexpectedExit?.(data.code);
    }
  });

  try {
    child = await command.spawn();
  } catch (error) {
    fail(error);
    return bootstrapPromise;
  }
  // Registra já no spawn: stopService/stopAllProcesses alcançam o filho mesmo
  // antes do bootstrap chegar.
  entry = { child, bootstrap: booted };
  if (failed) {
    // Falhou entre o spawn e aqui (ex.: timeout): não registra, só garante o kill.
    void killQuietly(child);
  } else if (exitCodeBeforeRegister !== undefined) {
    const code = exitCodeBeforeRegister;
    queueMicrotask(() => onUnexpectedExit?.(code));
  } else {
    managed.set(service, entry);
  }
  return bootstrapPromise;
}

export async function startSlugProcess(
  onUnexpectedExit?: UnexpectedExitHandler,
): Promise<ProcessBootstrap> {
  return spawnService("slug_process", "binaries/slug_process", onUnexpectedExit);
}

export async function startTpProcess(
  onUnexpectedExit?: UnexpectedExitHandler,
): Promise<ProcessBootstrap> {
  return spawnService("tp_process", "binaries/tp_process", onUnexpectedExit);
}

export function getBootstrap(service: ServiceName): ProcessBootstrap | null {
  return managed.get(service)?.bootstrap ?? null;
}

export async function stopService(service: ServiceName): Promise<void> {
  const entry = managed.get(service);
  if (!entry) return;
  managed.delete(service);
  await killQuietly(entry.child);
}

export async function stopAllProcesses(): Promise<void> {
  await Promise.all([stopService("slug_process"), stopService("tp_process")]);
}
