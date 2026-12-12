import { existsSync, rmSync, writeFileSync } from "node:fs";
import { createServer } from "node:net";
import { setTimeout as delay } from "node:timers/promises";
import { type ExitSignal, SIGNAL_EXIT_CODES } from "../browser/signals.js";
import { isXvfbProcess, processStartTime, sendSignal } from "./process.js";
import { hasCode, HOST, type ServeState } from "./state.js";

export const POLL_INTERVAL_MS = 100;
export const GRACEFUL_STOP_MS = 10_000;
export const FORCE_STOP_MS = 2_000;
export const STARTUP_STOP_MESSAGE = "stealthserp:stop";

export function observeSignals() {
  const controller = new AbortController();
  const listeners = new Map<ExitSignal, () => void>();
  let exitCode: number | undefined;
  for (const signal of Object.keys(SIGNAL_EXIT_CODES) as ExitSignal[]) {
    const listener = () => {
      exitCode ??= SIGNAL_EXIT_CODES[signal];
      controller.abort();
    };
    process.on(signal, listener);
    listeners.set(signal, listener);
  }
  return {
    signal: controller.signal,
    get exitCode() {
      return exitCode;
    },
    requestStop(this: void) {
      controller.abort();
    },
    close() {
      for (const [signal, listener] of listeners) process.off(signal, listener);
    },
  };
}

export async function waitForExit(
  isAlive: (remainingMs: number) => boolean,
  timeoutMs: number,
  clock = monotonicClock,
): Promise<boolean> {
  const deadline = clock.now() + timeoutMs;
  for (;;) {
    const inspectionBudgetMs = Math.floor(deadline - clock.now());
    if (inspectionBudgetMs < 1) return false;
    let alive: boolean;
    try {
      alive = isAlive(inspectionBudgetMs);
    } catch (error) {
      if (!hasCode(error, "ETIMEDOUT")) throw error;
      alive = true;
    }
    const remainingMs = deadline - clock.now();
    if (remainingMs <= 0) return false;
    if (!alive) return true;
    await clock.delay(Math.min(POLL_INTERVAL_MS, remainingMs));
  }
}

interface StoppableProcess {
  readonly pid: number;
  readonly name: string;
  readonly isAlive: (budgetMs: number) => boolean;
}

export async function stopProcesses(processes: readonly StoppableProcess[]): Promise<void> {
  const results = await Promise.allSettled(processes.map(stopProcess));
  const failure = results.find((result) => result.status === "rejected");
  if (failure) throw failure.reason;
}

export function stopRecordedChildren(state: ServeState): Promise<void> {
  return stopProcesses(recordedChildren(state));
}

async function stopProcess({ pid, name, isAlive }: StoppableProcess): Promise<void> {
  const notConfirmed = `Could not confirm that ${name} process ${pid} exited.`;
  try {
    if (!isAlive(FORCE_STOP_MS)) return;
    sendSignal(pid, "SIGTERM");
    if (await waitForExit(isAlive, FORCE_STOP_MS)) return;
    if (!isAlive(FORCE_STOP_MS)) return;
    sendSignal(pid, "SIGKILL");
    if (await waitForExit(isAlive, FORCE_STOP_MS)) return;
  } catch (error) {
    throw new Error(notConfirmed, { cause: error });
  }
  throw new Error(notConfirmed);
}

function recordedChildren(state: ServeState): StoppableProcess[] {
  const { browserPid, browserStartedAt, xvfbPid, xvfbStartedAt } = state;
  const children = [
    {
      pid: browserPid,
      name: "Camoufox",
      isAlive: (budgetMs: number) => processStartTime(browserPid, budgetMs) === browserStartedAt,
    },
  ];
  if (xvfbPid !== undefined && xvfbStartedAt !== undefined) {
    children.push({
      pid: xvfbPid,
      name: "Xvfb",
      isAlive: (budgetMs: number) => isXvfbProcess(xvfbPid, xvfbStartedAt, budgetMs),
    });
  }
  return children;
}

export function checkAvailablePort(port: number): Promise<void> {
  return new Promise((resolve, reject) => {
    const server = createServer();
    server.once("error", reject);
    server.listen({ port, host: HOST, exclusive: true }, () => {
      server.close((error) => {
        if (error) reject(error);
        else resolve();
      });
    });
  });
}

export function reportError(error: unknown): number {
  console.error(errorLine(error));
  return 1;
}

export function errorLine(error: unknown): string {
  return singleLine(error instanceof Error ? error.message : String(error));
}

export function singleLine(message: string): string {
  return message.replace(/[\r\n\u2028\u2029]+/g, " ").trim();
}

export function portError(port: number, error: unknown): unknown {
  if (hasCode(error, "EADDRINUSE")) {
    return new Error(`Port ${port} is already in use. Use --port to choose another port.`);
  }
  return error;
}

export function requestWindowsStop(statePath: string, state: ServeState): void {
  writeFileSync(windowsStopPath(statePath, state), "", { mode: 0o600 });
}

export function watchWindowsStop(
  statePath: string,
  state: ServeState,
  stop: () => void,
): () => void {
  if (process.platform !== "win32") return () => {};
  const requestPath = windowsStopPath(statePath, state);
  const watcher = setInterval(() => {
    if (existsSync(requestPath)) stop();
  }, POLL_INTERVAL_MS);
  watcher.unref();
  return () => {
    clearInterval(watcher);
    rmSync(requestPath, { force: true });
  };
}

const monotonicClock = {
  now: () => performance.now(),
  delay: (milliseconds: number) => delay(milliseconds),
};

function windowsStopPath(statePath: string, { pid, startedAt }: ServeState): string {
  if (!/^\d+$/.test(startedAt)) throw new Error(`Invalid start time for process ${pid}.`);
  return `${statePath}.${pid}.${startedAt}.stop`;
}
