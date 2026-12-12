import { setTimeout as delay } from "node:timers/promises";
import type { BrowserServer, BrowserType } from "playwright-core";
import type { ServeArgs } from "../args.js";
import { LAUNCH_TIMEOUT_MS, type LaunchPreparation, prepareLaunch } from "../browser/launch.js";
import { type CloseServerResult, closeServer, observeServerClose } from "../serve/close.js";
import { loadFirefox, withoutPwDebug } from "../serve/playwright.js";
import { inspectProcess, isXvfbProcess, processStartTime } from "../serve/process.js";
import {
  checkAvailablePort,
  errorLine,
  FORCE_STOP_MS,
  observeSignals,
  portError,
  STARTUP_STOP_MESSAGE,
  watchWindowsStop,
} from "../serve/runtime.js";
import { reportStartupError, STARTUP_ID_ENV } from "../serve/startup-error.js";
import {
  HOST,
  removeState,
  type ServeState,
  statePaths,
  WS_PATH,
  writeState,
  wsEndpoint,
} from "../serve/state.js";

interface PublishedState {
  readonly state: ServeState;
  readonly contents: string;
}

interface TrackedProcess {
  readonly pid: number;
  readonly startedAt: string | undefined;
  readonly lookupError?: unknown;
}

interface CleanupWarning {
  readonly action: string;
  readonly reason: unknown;
}

type LaunchServerResult =
  | { readonly status: "launched"; readonly server: BrowserServer }
  | { readonly status: "timed-out"; readonly error: Error };

export async function runServe(args: ServeArgs): Promise<number> {
  const paths = statePaths(args.port);
  let startupAttemptId = process.env[STARTUP_ID_ENV];

  try {
    return await serve(args, paths, () => {
      startupAttemptId = undefined;
    });
  } catch (error) {
    const line = errorLine(portError(args.port, error));
    console.error(
      startupAttemptId === undefined ? line : reportStartupError(paths, startupAttemptId, line),
    );
    return 1;
  }
}

async function serve(
  { port, playwrightCore }: ServeArgs,
  paths: ReturnType<typeof statePaths>,
  onReady: () => void,
): Promise<number> {
  const shutdown = observeSignals();
  let prepared: LaunchPreparation | undefined;
  let xvfb: TrackedProcess | undefined;
  let server: BrowserServer | undefined;
  let browser: TrackedProcess | undefined;
  let published: PublishedState | undefined;
  let launchTimedOut = false;
  let exitedBySignal = false;
  let unwatchWindowsStop: (() => void) | undefined;

  function onChildMessage(message: unknown): void {
    if (message === STARTUP_STOP_MESSAGE) shutdown.requestStop();
  }
  if (process.platform === "win32" && process.connected) process.on("message", onChildMessage);

  try {
    const firefox = await loadFirefox(playwrightCore);
    if (shutdown.signal.aborted) {
      exitedBySignal = true;
      return 0;
    }

    await checkAvailablePort(port);
    if (shutdown.signal.aborted) {
      exitedBySignal = true;
      return 0;
    }
    prepared = await prepareLaunch(undefined, shutdown.signal);
    xvfb = prepared.display?.pid === undefined ? undefined : trackProcess(prepared.display.pid);
    if (shutdown.signal.aborted) {
      exitedBySignal = true;
      return 0;
    }

    const launchResult = await launchServerWithinBudget(firefox, {
      ...prepared.launchOptions,
      host: HOST,
      port,
      wsPath: WS_PATH,
    });
    if (launchResult.status === "timed-out") {
      launchTimedOut = true;
      if (shutdown.signal.aborted) {
        exitedBySignal = true;
        return 0;
      }
      throw launchResult.error;
    }
    server = launchResult.server;
    const browserProcess = server.process();
    browser = browserProcess.pid === undefined ? undefined : trackProcess(browserProcess.pid);
    if (shutdown.signal.aborted) {
      exitedBySignal = true;
      return 0;
    }
    if (browserProcess.exitCode !== null || browserProcess.signalCode !== null)
      throw new Error(BROWSER_EXITED);

    const endpoint = server.wsEndpoint();
    if (endpoint !== wsEndpoint(port))
      throw new Error(`Unexpected WebSocket endpoint: ${endpoint}`);
    const state = createState(endpoint, browser, xvfb);
    published = { state, contents: writeState(paths, state) };
    unwatchWindowsStop = watchWindowsStop(paths.statePath, state, shutdown.requestStop);
    onReady();
    console.log(endpoint);

    const stopped = new Promise<"stopped">((resolve) => {
      shutdown.signal.addEventListener("abort", () => resolve("stopped"), { once: true });
    });
    const reason = await Promise.race([observeServerClose(server), stopped]);
    if (reason === "closed") throw new Error(BROWSER_EXITED);
    exitedBySignal = true;
    return 0;
  } catch (error) {
    if (shutdown.signal.aborted) {
      exitedBySignal = true;
      return 0;
    }
    throw error;
  } finally {
    let closeResult: CloseServerResult | undefined;
    let displayStopError: unknown;
    try {
      const teardown = await teardownBrowser(server, prepared);
      closeResult = teardown.closeResult;
      displayStopError = teardown.displayStopError;
    } finally {
      process.off("message", onChildMessage);
      try {
        const warnings = collectStopWarnings({
          server,
          browser,
          xvfb,
          published: published?.state,
          closeResult,
          displayStopError,
          unconfirmedLaunchAbort: launchTimedOut && exitedBySignal,
        });
        warnings.forEach(warnCleanupFailure);
        if (published && warnings.length === 0) {
          removeState(paths.statePath, published.contents);
        }
      } finally {
        shutdown.close();
        unwatchWindowsStop?.();
      }
    }
  }
}

type ServerOptions = NonNullable<Parameters<BrowserType["launchServer"]>[0]>;

async function launchServerWithinBudget(
  firefox: Pick<BrowserType, "launchServer">,
  options: ServerOptions,
): Promise<LaunchServerResult> {
  return withoutPwDebug(async () => {
    const timer = new AbortController();
    const timeoutError = new Error(
      `Browser launch timed out after ${LAUNCH_TIMEOUT_MS / 1_000} seconds`,
    );
    const launching = firefox.launchServer(options);
    try {
      const outcome = await Promise.race([
        launching,
        delay(options.timeout ?? LAUNCH_TIMEOUT_MS, "timed-out" as const, { signal: timer.signal }),
      ]);
      if (outcome === "timed-out") {
        void launching.then(
          (lateServer) => closeServer(lateServer),
          () => undefined,
        );
        return { status: "timed-out", error: timeoutError };
      }
      return { status: "launched", server: outcome };
    } finally {
      timer.abort();
    }
  });
}

async function teardownBrowser(
  server: BrowserServer | undefined,
  prepared: LaunchPreparation | undefined,
): Promise<{
  readonly closeResult: CloseServerResult | undefined;
  readonly displayStopError: unknown;
}> {
  let closeResult: CloseServerResult | undefined;
  let displayStopError: unknown;
  try {
    if (server) closeResult = await closeServer(server);
  } finally {
    if (prepared) {
      try {
        await prepared.stop();
      } catch (error) {
        displayStopError = error;
      }
    }
  }
  return { closeResult, displayStopError };
}

interface StopVerificationInput {
  readonly server: BrowserServer | undefined;
  readonly browser: TrackedProcess | undefined;
  readonly xvfb: TrackedProcess | undefined;
  readonly published: ServeState | undefined;
  readonly closeResult: CloseServerResult | undefined;
  readonly displayStopError: unknown;
  readonly unconfirmedLaunchAbort: boolean;
}

function collectStopWarnings({
  server,
  browser,
  xvfb,
  published,
  closeResult,
  displayStopError,
  unconfirmedLaunchAbort,
}: StopVerificationInput): CleanupWarning[] {
  const warnings: CleanupWarning[] = [];

  if (unconfirmedLaunchAbort) {
    warnings.push({
      action: "confirm that Camoufox exited",
      reason: "browser launch did not finish before shutdown",
    });
  } else if (server !== undefined) {
    const browserTarget: TrackedProcess | undefined = published
      ? { pid: published.browserPid, startedAt: published.browserStartedAt }
      : browser;
    const browserStopError = closeResult && !closeResult.closed ? closeResult.error : undefined;
    const warning = verifyChildStopped(
      "Camoufox",
      browserTarget,
      (pid, startedAt) => processStartTime(pid, FORCE_STOP_MS) === startedAt,
      browserStopError,
    );
    if (warning) warnings.push(warning);
  }

  const xvfbTarget: TrackedProcess | undefined =
    published?.xvfbPid !== undefined && published.xvfbStartedAt !== undefined
      ? { pid: published.xvfbPid, startedAt: published.xvfbStartedAt }
      : xvfb;
  const xvfbWarning = verifyChildStopped(
    "Xvfb",
    xvfbTarget,
    (pid, startedAt) => isXvfbProcess(pid, startedAt, FORCE_STOP_MS),
    displayStopError,
  );
  if (xvfbWarning) warnings.push(xvfbWarning);

  return warnings;
}

function verifyChildStopped(
  name: "Camoufox" | "Xvfb",
  target: TrackedProcess | undefined,
  isAlive: (pid: number, startedAt: string) => boolean,
  stopError: unknown,
): CleanupWarning | undefined {
  if (target?.startedAt !== undefined) {
    try {
      if (isAlive(target.pid, target.startedAt)) {
        return {
          action: `stop ${name} process ${target.pid}`,
          reason: stopError ?? `process ${target.pid} is still running`,
        };
      }
      return undefined;
    } catch (error) {
      return { action: `confirm that ${name} process ${target.pid} exited`, reason: error };
    }
  }
  if (stopError !== undefined) {
    return { action: `stop ${name}`, reason: stopError };
  }
  if (target?.lookupError !== undefined) {
    return {
      action: `confirm that ${name} process ${target.pid} exited`,
      reason: target.lookupError,
    };
  }
  return undefined;
}

function warnCleanupFailure({ action, reason }: CleanupWarning): void {
  try {
    console.error(`stealthserp: failed to ${action}: ${errorLine(reason)}`);
  } catch {
    return;
  }
}

function trackProcess(pid: number): TrackedProcess {
  try {
    return { pid, startedAt: processStartTime(pid) };
  } catch (error) {
    return { pid, startedAt: undefined, lookupError: error };
  }
}

function createState(
  endpoint: string,
  browser: TrackedProcess | undefined,
  xvfb: TrackedProcess | undefined,
): ServeState {
  const pid = process.pid;
  const serverIdentity = inspectProcess(pid);
  if (!serverIdentity) throw new Error(`Could not identify server process ${pid}.`);

  if (browser === undefined) throw new Error("Could not determine the Camoufox process ID.");
  if (browser.lookupError !== undefined) throw browser.lookupError;
  if (browser.startedAt === undefined)
    throw new Error(`Could not identify Camoufox process ${browser.pid}.`);
  const state = {
    pid,
    ...serverIdentity,
    argv:
      process.platform === "linux" ? [...process.argv] : [process.argv0, ...process.argv.slice(1)],
    wsEndpoint: endpoint,
    browserPid: browser.pid,
    browserStartedAt: browser.startedAt,
  };
  if (xvfb === undefined) return state;

  if (xvfb.lookupError !== undefined) throw xvfb.lookupError;
  if (xvfb.startedAt === undefined) throw new Error(`Could not identify Xvfb process ${xvfb.pid}.`);
  return { ...state, xvfbPid: xvfb.pid, xvfbStartedAt: xvfb.startedAt };
}

const BROWSER_EXITED = "Camoufox browser exited unexpectedly.";
