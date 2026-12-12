import { addAbortListener } from "node:events";
import type { LaunchOptions as CamoufoxLaunchOptions } from "camoufox";
import type { Browser, LaunchOptions } from "playwright-core";
import { reportCleanupFailure } from "./cleanup-error.js";
import { type BrowserDeps, type LauncherApi, nodeDeps, type OutputLike } from "./deps.js";
import { resolveCamoufoxExecutable } from "./executable.js";
import {
  decideDisplayMode,
  startXvfb,
  type DisplayMode,
  type DisplayModeDecision,
  type VirtualDisplay,
} from "./xvfb.js";

export const LAUNCH_TIMEOUT_MS = 60_000;
// Playwright 1.62 force-kills a locally launched browser after 30 seconds.
const BROWSER_CLOSE_TIMEOUT_MS = 35_000;
const INTERRUPTED_MESSAGE = "Interrupted by a signal";
const LAUNCH_INTERRUPTED_MESSAGE = "Browser launch was interrupted by a signal";
const PLAYWRIGHT_DEBUG_ENV_KEYS = [
  "PWDEBUG",
  "npm_config_pwdebug",
  "npm_package_config_pwdebug",
] as const;

export interface LaunchedBrowser {
  readonly browser: Browser;
  readonly displayMode: DisplayMode;
  readonly display: VirtualDisplay | undefined;
  readonly interrupted: Promise<never>;
  close(): Promise<void>;
}

export interface LaunchPreparation {
  readonly launchOptions: LaunchOptions;
  readonly displayMode: DisplayMode;
  readonly display: VirtualDisplay | undefined;
  stop(): Promise<void>;
}

export async function launchBrowser(deps: BrowserDeps = nodeDeps): Promise<LaunchedBrowser> {
  const session = newSession(deps);
  session.unregisterSignalCleanup = deps.signalGuard.register(() => {
    session.interruptSignal.reject();
    return closeSession(session);
  });
  try {
    return await withoutPlaywrightDebugEnv(deps, async () => {
      const { setup, launchOptions, deadline } = await prepareBrowser(session);
      assertSessionOpen(session);
      session.startingBrowser = launchCamoufox(setup.launcher, launchOptions, deadline, deps);
      const browser = await session.startingBrowser;
      assertSessionOpen(session);
      return {
        browser,
        displayMode: setup.displayMode.mode,
        display: setup.display,
        interrupted: session.interruptSignal.promise,
        close() {
          return closeSession(session);
        },
      };
    });
  } catch (error) {
    await closeSession(session);
    throw error;
  }
}

export async function prepareLaunch(
  deps: BrowserDeps = nodeDeps,
  signal?: AbortSignal,
): Promise<LaunchPreparation> {
  signal?.throwIfAborted();
  const session = newSession(deps);
  try {
    const { setup, launchOptions, deadline } = await withoutPlaywrightDebugEnv(deps, () =>
      prepareBrowser(session, signal),
    );
    signal?.throwIfAborted();
    return {
      launchOptions: { ...launchOptions, timeout: remainingLaunchTime(deadline, deps) },
      displayMode: setup.displayMode.mode,
      display: setup.display,
      stop() {
        return closeSession(session);
      },
    };
  } catch (error) {
    await closeSession(session);
    throw error;
  }
}

interface BrowserSetup {
  readonly launcher: LauncherApi;
  readonly executablePath: string | undefined;
  readonly displayMode: DisplayModeDecision;
  readonly display: VirtualDisplay | undefined;
}

interface BrowserSession {
  readonly deps: BrowserDeps;
  readonly interruptSignal: InterruptSignal;
  unregisterSignalCleanup: (() => void) | undefined;
  readonly displayAbort: AbortController;
  startingBrowser: Promise<Browser> | undefined;
  startingDisplay: Promise<VirtualDisplay> | undefined;
  closePromise: Promise<void> | undefined;
}

async function prepareBrowser(
  session: BrowserSession,
  signal?: AbortSignal,
): Promise<{
  setup: BrowserSetup;
  launchOptions: LaunchOptions;
  deadline: number;
}> {
  const { deps } = session;
  let deadline = deps.now() + LAUNCH_TIMEOUT_MS;
  const launcher = await withinLaunchDeadline(() => deps.loadLauncher(), deadline, deps, signal);
  assertSessionOpen(session, signal);
  const executablePath = resolveCamoufoxExecutable(launcher.INSTALL_DIR, deps);
  const needsInstall = await runLauncher(deps, async () =>
    mayDownloadBrowser(launcher, executablePath),
  );
  assertSessionOpen(session, signal);
  remainingLaunchTime(deadline, deps);
  if (needsInstall) {
    const installStartedAt = deps.now();
    const installing = runLauncher(deps, () => launcher.ensureCamoufoxInstalled());
    await (signal ? waitWithAbort(installing, signal) : installing);
    deadline += deps.now() - installStartedAt;
  }
  assertSessionOpen(session, signal);

  const displayMode = decideDisplayMode(deps);
  let display: VirtualDisplay | undefined;
  if (displayMode.mode === "virtual") {
    const { xvfbPath } = displayMode;
    display = await withinLaunchDeadline(
      () => {
        const startingDisplay = startXvfb(xvfbPath, deps, session.displayAbort.signal);
        session.startingDisplay = startingDisplay;
        return startingDisplay;
      },
      deadline,
      deps,
      signal,
    );
  }
  assertSessionOpen(session, signal);
  const setup = { launcher, executablePath, displayMode, display };
  const rawLaunchOptions = await withinLaunchDeadline(
    () =>
      runLauncher(deps, () =>
        launcher.launchOptions(createLauncherOptions(setup, LAUNCH_TIMEOUT_MS)),
      ),
    deadline,
    deps,
    signal,
  );
  const launchOptions = stripPlaywrightDebugEnv(rawLaunchOptions);
  return { setup, launchOptions, deadline };
}

async function launchCamoufox(
  launcher: LauncherApi,
  launchOptions: LaunchOptions,
  deadline: number,
  deps: BrowserDeps,
): Promise<Browser> {
  const launchLimitMs = remainingLaunchTime(deadline, deps);
  const launching = runLauncher(deps, () =>
    launcher.Camoufox({
      from_options: { ...launchOptions, timeout: launchLimitMs },
    }),
  );
  const outcome = await settleWithin(launching, launchLimitMs);
  if (outcome.timedOut) {
    void outcome.settledLater.then((settled) => {
      if (settled.status === "fulfilled") {
        return closeBrowserBestEffort(deps, settled.value);
      }
    });
    throw new Error(launchTimeoutMessage());
  }
  if (outcome.settled.status === "rejected") {
    throw outcome.settled.reason;
  }
  if (deps.now() >= deadline) {
    await closeBrowserBestEffort(deps, outcome.settled.value);
    throw new Error(launchTimeoutMessage());
  }
  return outcome.settled.value;
}

async function withinLaunchDeadline<T>(
  task: () => Promise<T>,
  deadline: number,
  deps: BrowserDeps,
  signal?: AbortSignal,
): Promise<T> {
  signal?.throwIfAborted();
  const timeout = remainingLaunchTime(deadline, deps);
  const outcome = await settleWithin(task(), timeout, signal);
  if (outcome.timedOut) {
    throw new Error(launchTimeoutMessage());
  }
  if (outcome.settled.status === "rejected") {
    throw outcome.settled.reason;
  }
  remainingLaunchTime(deadline, deps);
  return outcome.settled.value;
}

function remainingLaunchTime(deadline: number, deps: BrowserDeps): number {
  const remainingMs = deadline - deps.now();
  if (remainingMs <= 0) {
    throw new Error(launchTimeoutMessage());
  }
  return remainingMs;
}

function createLauncherOptions(
  setup: BrowserSetup,
  browserStartTimeoutMs: number,
): CamoufoxLaunchOptions {
  const options: CamoufoxLaunchOptions = {
    headless: setup.displayMode.mode === "headless",
    timeout: browserStartTimeoutMs,
    handleSIGINT: false,
    handleSIGTERM: false,
    handleSIGHUP: false,
  };
  if (setup.display !== undefined) {
    options.virtual_display = setup.display.displayName;
  }
  if (setup.executablePath !== undefined) {
    options.executable_path = setup.executablePath;
  }
  return options;
}

function mayDownloadBrowser(launcher: LauncherApi, executablePath: string | undefined): boolean {
  if (executablePath !== undefined) {
    return false;
  }
  try {
    launcher.camoufoxPath();
    return false;
  } catch {
    return true;
  }
}

function newSession(deps: BrowserDeps): BrowserSession {
  return {
    deps,
    interruptSignal: createInterruptSignal(new Error(INTERRUPTED_MESSAGE)),
    unregisterSignalCleanup: undefined,
    displayAbort: new AbortController(),
    startingBrowser: undefined,
    startingDisplay: undefined,
    closePromise: undefined,
  };
}

interface InterruptSignal {
  readonly promise: Promise<never>;
  reject(): void;
}

function createInterruptSignal(rejectionReason: Error): InterruptSignal {
  let rejectPromise: (reason?: unknown) => void = () => {};
  const promise = new Promise<never>((_resolve, reject) => {
    rejectPromise = reject;
  });
  void promise.catch(() => undefined);
  return {
    promise,
    reject() {
      rejectPromise(rejectionReason);
    },
  };
}

function isSessionClosed(session: BrowserSession): boolean {
  return session.closePromise !== undefined;
}

function assertSessionOpen(session: BrowserSession, signal?: AbortSignal): void {
  signal?.throwIfAborted();
  if (isSessionClosed(session)) {
    throw new Error(LAUNCH_INTERRUPTED_MESSAGE);
  }
}

function closeSession(session: BrowserSession): Promise<void> {
  session.closePromise ??= teardownSession(session);
  return session.closePromise;
}

async function teardownSession(session: BrowserSession): Promise<void> {
  try {
    session.displayAbort.abort(new Error(LAUNCH_INTERRUPTED_MESSAGE));
    const browser = await session.startingBrowser?.catch(() => undefined);
    if (browser !== undefined) {
      await closeBrowserBestEffort(session.deps, browser);
    }
    const display = await session.startingDisplay?.catch(() => undefined);
    await display?.stop();
  } finally {
    session.unregisterSignalCleanup?.();
  }
}

async function closeBrowserBestEffort(
  deps: Pick<BrowserDeps, "stderr">,
  browser: Browser,
): Promise<void> {
  try {
    const outcome = await settleWithin(browser.close(), BROWSER_CLOSE_TIMEOUT_MS);
    if (outcome.timedOut) {
      throw new Error(
        `the browser did not close within ${BROWSER_CLOSE_TIMEOUT_MS / 1000} seconds`,
      );
    }
    if (outcome.settled.status === "rejected") {
      throw outcome.settled.reason;
    }
  } catch (error) {
    reportCleanupFailure(deps.stderr, "close the browser", error);
  }
}

type Settled<T> =
  | { readonly status: "fulfilled"; readonly value: T }
  | { readonly status: "rejected"; readonly reason: unknown };

type Settlement<T> =
  | { readonly timedOut: false; readonly settled: Settled<T> }
  | { readonly timedOut: true; readonly settledLater: Promise<Settled<T>> };

async function settleWithin<T>(
  task: Promise<T>,
  timeoutMs: number,
  signal?: AbortSignal,
): Promise<Settlement<T>> {
  const observed = task.then(
    (value): Settled<T> => ({ status: "fulfilled", value }),
    (reason): Settled<T> => ({ status: "rejected", reason }),
  );
  let timer: ReturnType<typeof setTimeout> | undefined;
  const timeout = new Promise<"timedOut">((resolve) => {
    timer = setTimeout(() => resolve("timedOut"), timeoutMs);
  });
  try {
    const settling = Promise.race([observed, timeout]);
    const outcome = await (signal ? waitWithAbort(settling, signal) : settling);
    return outcome === "timedOut"
      ? { timedOut: true, settledLater: observed }
      : { timedOut: false, settled: outcome };
  } finally {
    clearTimeout(timer);
  }
}

async function waitWithAbort<T>(task: Promise<T>, signal: AbortSignal): Promise<T> {
  let abortListener: ReturnType<typeof addAbortListener> | undefined;
  const aborted = new Promise<never>((_resolve, reject) => {
    if (signal.aborted) {
      reject(signal.reason);
    } else {
      abortListener = addAbortListener(signal, () => reject(signal.reason));
    }
  });
  try {
    return await Promise.race([task, aborted]);
  } finally {
    abortListener?.[Symbol.dispose]();
  }
}

interface StdoutRedirect {
  depth: number;
  originalWrite: OutputLike["write"];
}

const activeStdoutRedirects = new WeakMap<OutputLike, StdoutRedirect>();

// The launcher prints download progress and skipped-patch notes to process.stdout (camoufox 0.5.9: dist/pkgman.js rprint, dist/utils.js utilsDeps.print).
async function runLauncher<T>(
  deps: Pick<BrowserDeps, "stdout" | "stderr">,
  task: () => Promise<T>,
): Promise<T> {
  const redirect = acquireStdoutRedirect(deps);
  try {
    return await task();
  } finally {
    releaseStdoutRedirect(deps, redirect);
  }
}

function acquireStdoutRedirect(deps: Pick<BrowserDeps, "stdout" | "stderr">): StdoutRedirect {
  const activeRedirect = activeStdoutRedirects.get(deps.stdout);
  if (activeRedirect !== undefined) {
    activeRedirect.depth += 1;
    return activeRedirect;
  }
  const redirect: StdoutRedirect = {
    depth: 1,
    originalWrite: deps.stdout.write.bind(deps.stdout),
  };
  activeStdoutRedirects.set(deps.stdout, redirect);
  deps.stdout.write = (chunk, encoding, callback) => deps.stderr.write(chunk, encoding, callback);
  return redirect;
}

function releaseStdoutRedirect(
  deps: Pick<BrowserDeps, "stdout" | "stderr">,
  redirect: StdoutRedirect,
): void {
  redirect.depth -= 1;
  if (redirect.depth > 0) {
    return;
  }
  deps.stdout.write = redirect.originalWrite;
  activeStdoutRedirects.delete(deps.stdout);
}

interface EnvSuppression {
  depth: number;
  readonly saved: Map<string, string | undefined>;
}

const activeEnvSuppressions = new WeakMap<NodeJS.ProcessEnv, EnvSuppression>();

// Playwright caches PWDEBUG at module load and forces headless=false in inspector mode (playwright-core 1.62.1: lib/coreBundle.js init_debug, _validateLaunchOptions).
async function withoutPlaywrightDebugEnv<T>(
  deps: Pick<BrowserDeps, "env">,
  task: () => Promise<T>,
): Promise<T> {
  const targets = deps.env === process.env ? [deps.env] : [deps.env, process.env];
  const acquired: { env: NodeJS.ProcessEnv; suppression: EnvSuppression }[] = [];
  for (const env of targets) {
    acquired.push({ env, suppression: acquireEnvSuppression(env) });
  }
  try {
    return await task();
  } finally {
    for (const { env, suppression } of acquired) {
      releaseEnvSuppression(env, suppression);
    }
  }
}

function acquireEnvSuppression(env: NodeJS.ProcessEnv): EnvSuppression {
  const active = activeEnvSuppressions.get(env);
  if (active !== undefined) {
    active.depth += 1;
    deletePlaywrightDebugEnvKeys(env);
    return active;
  }
  const saved = new Map<string, string | undefined>();
  for (const key of PLAYWRIGHT_DEBUG_ENV_KEYS) {
    saved.set(key, env[key]);
  }
  deletePlaywrightDebugEnvKeys(env);
  const suppression: EnvSuppression = { depth: 1, saved };
  activeEnvSuppressions.set(env, suppression);
  return suppression;
}

function releaseEnvSuppression(env: NodeJS.ProcessEnv, suppression: EnvSuppression): void {
  suppression.depth -= 1;
  if (suppression.depth > 0) {
    return;
  }
  for (const [key, value] of suppression.saved) {
    if (value === undefined) {
      delete env[key];
    } else {
      env[key] = value;
    }
  }
  activeEnvSuppressions.delete(env);
}

function deletePlaywrightDebugEnvKeys(env: NodeJS.ProcessEnv): void {
  for (const key of PLAYWRIGHT_DEBUG_ENV_KEYS) {
    delete env[key];
  }
}

function stripPlaywrightDebugEnv(launchOptions: LaunchOptions): LaunchOptions {
  const launchEnv = launchOptions.env;
  if (launchEnv === undefined) {
    return launchOptions;
  }
  const hasDebugKey = PLAYWRIGHT_DEBUG_ENV_KEYS.some((key) => key in launchEnv);
  if (!hasDebugKey) {
    return launchOptions;
  }
  const sanitizedEnv = { ...launchEnv };
  for (const key of PLAYWRIGHT_DEBUG_ENV_KEYS) {
    delete sanitizedEnv[key];
  }
  return { ...launchOptions, env: sanitizedEnv };
}

function launchTimeoutMessage(): string {
  return `Browser launch timed out after ${LAUNCH_TIMEOUT_MS / 1000} seconds`;
}
