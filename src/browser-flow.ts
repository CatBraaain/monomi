import { setTimeout as delay } from "node:timers/promises";
import type { Page, Response } from "playwright-core";
import { reportCleanupFailure } from "./browser/cleanup-error.js";
import { launchBrowser } from "./browser/launch.js";

const OPEN_TIMEOUT_MS = 30_000;
const POLL_INTERVAL_MS = 250;

export type FlowPage = Pick<Page, "close" | "content" | "url" | "waitForLoadState"> & {
  goto(
    url: string,
    options: { waitUntil: "domcontentloaded"; timeout: number },
  ): Promise<Pick<Response, "status"> | null>;
};

interface FlowContext {
  newPage(): Promise<FlowPage>;
  close(): Promise<void>;
}

interface BrowserSession {
  browser: {
    newContext(): Promise<FlowContext>;
    isConnected(): boolean;
  };
  interrupted: Promise<never>;
  close(): Promise<void>;
}

export interface FlowClock {
  now(): number;
  sleep(ms: number, signal: AbortSignal): Promise<void>;
}

export interface BrowserFlowDeps {
  launch(): Promise<BrowserSession>;
  clock: FlowClock;
  stdout(text: string): void;
  stderr(text: string): void;
}

export const nodeFlowDeps: BrowserFlowDeps = {
  launch: launchBrowser,
  clock: {
    now: () => performance.now(),
    sleep: (ms, signal) => delay(ms, undefined, { signal }),
  },
  stdout: (text) => process.stdout.write(text),
  stderr: (text) => process.stderr.write(text),
};

export type Failure = {
  ok: false;
  reason: string;
  retry: "never" | "challenge" | "navigation";
};
export type Outcome<T> = { ok: true; value: T } | Failure;

export interface OpenedPage {
  page: FlowPage;
  status: number | undefined;
  startedAt: number;
  signal: AbortSignal;
  isConnected: () => boolean;
}

type Attempt<T> = (opened: OpenedPage) => Promise<Outcome<T>>;
type RunAttempt = <T>(url: string, attempt: Attempt<T>) => Promise<Outcome<T>>;

interface ManagedSession {
  readonly session: BrowserSession;
  isClosing: boolean;
}

export async function runBrowserCommand(
  label: string,
  deps: BrowserFlowDeps,
  run: (attempt: RunAttempt) => Promise<Outcome<string>>,
): Promise<number> {
  let activeSession: ManagedSession | undefined;
  const interrupt = new AbortController();
  let previousOpenFailed = false;
  let result: Outcome<string>;

  try {
    activeSession = await startSession();
    result = await run(attempt);
  } catch (error) {
    result = failure(errorReason(error));
  } finally {
    await closeActiveSession();
  }

  if (interrupt.signal.aborted) return 1;
  if (!result.ok) return reportFailure(label, result.reason, deps);
  deps.stdout(result.value);
  return 0;

  async function startSession(): Promise<ManagedSession> {
    const session = await deps.launch();
    void session.interrupted.catch((reason: unknown) => interrupt.abort(reason));
    return { session, isClosing: false };
  }

  async function closeActiveSession(): Promise<void> {
    if (!activeSession) return;
    const closingSession = activeSession;
    activeSession = undefined;
    closingSession.isClosing = true;
    await closingSession.session.close();
  }

  async function attempt<T>(url: string, readOpenedPage: Attempt<T>): Promise<Outcome<T>> {
    interrupt.signal.throwIfAborted();
    if (!activeSession) throw new Error("Browser session was not started");
    if (previousOpenFailed && !activeSession.session.browser.isConnected()) {
      await closeActiveSession();
      interrupt.signal.throwIfAborted();
      activeSession = await startSession();
      interrupt.signal.throwIfAborted();
    }
    const work = runAttempt(activeSession, url, readOpenedPage, deps, interrupt.signal);
    const outcome = await Promise.race([work, activeSession.session.interrupted]);
    previousOpenFailed = !outcome.ok && outcome.retry === "navigation";
    return outcome;
  }
}

async function runAttempt<T>(
  managedSession: ManagedSession,
  url: string,
  readOpenedPage: Attempt<T>,
  deps: BrowserFlowDeps,
  signal: AbortSignal,
): Promise<Outcome<T>> {
  const { browser } = managedSession.session;
  const { clock } = deps;
  let context: FlowContext | undefined;
  try {
    let opened: OpenedPage;
    try {
      const openWindow = { clock, signal, deadline: clock.now() + OPEN_TIMEOUT_MS };
      const openedContext = await openWithinDeadline(
        openWindow,
        () => browser.newContext(),
        (lateContext) => closeResource(lateContext, "close the browser context"),
      );
      context = openedContext;
      const page = await openWithinDeadline(
        openWindow,
        () => openedContext.newPage(),
        (latePage) => closeResource(latePage, "close the page"),
      );
      const startedAt = clock.now();
      const response = await openWithinDeadline(openWindow, (timeout) =>
        page.goto(url, { waitUntil: "domcontentloaded", timeout }),
      );
      opened = {
        page,
        status: response?.status(),
        startedAt,
        signal,
        isConnected: () => browser.isConnected(),
      };
    } catch (error) {
      return navigationFailure(error);
    }
    signal.throwIfAborted();
    return await readOpenedPage(opened);
  } catch (error) {
    return failure(errorReason(error));
  } finally {
    if (context) void closeResource(context, "close the browser context");
  }

  async function closeResource(resource: Pick<FlowContext, "close">, action: string) {
    try {
      await resource.close();
    } catch (error) {
      const isSessionActive = !managedSession.isClosing && !signal.aborted && browser.isConnected();
      if (isSessionActive) {
        reportCleanupFailure(
          {
            write(chunk) {
              deps.stderr(String(chunk));
              return true;
            },
          },
          action,
          error,
        );
      }
    }
  }
}

interface Deadline {
  clock: FlowClock;
  signal: AbortSignal;
  deadline: number;
}

async function openWithinDeadline<T>(
  { clock, signal, deadline }: Deadline,
  open: (timeoutMs: number) => Promise<T>,
  closeLate?: (resource: T) => Promise<void>,
): Promise<T> {
  signal.throwIfAborted();
  const remainingMs = deadline - clock.now();
  if (remainingMs <= 0) throwOpenTimeout();

  const timer = new AbortController();
  let isAbandoned = false;
  try {
    const pending = open(remainingMs).then((resource) => {
      if (isAbandoned || signal.aborted || clock.now() >= deadline) {
        if (closeLate) void closeLate(resource);
        signal.throwIfAborted();
        throwOpenTimeout();
      }
      return resource;
    });
    const timerSignal = AbortSignal.any([signal, timer.signal]);
    const delayMs = Math.max(0, Math.ceil(deadline - clock.now()));
    const timeout = clock.sleep(delayMs, timerSignal).then(throwOpenTimeout);
    return await Promise.race([pending, timeout]);
  } catch (error) {
    signal.throwIfAborted();
    if (clock.now() >= deadline) throwOpenTimeout();
    throw error;
  } finally {
    isAbandoned = true;
    timer.abort();
  }
}

function throwOpenTimeout(): never {
  throw new DOMException("Page open exceeded its deadline", "TimeoutError");
}

export interface PageSnapshot {
  html: string;
  url: string;
}

interface SnapshotInspection<T> {
  outcome: Outcome<T>;
  isTerminal: boolean;
}

export function createPageInspector<T>(
  { page, isConnected }: Pick<OpenedPage, "page" | "isConnected">,
  inspectSnapshot: (snapshot: PageSnapshot) => SnapshotInspection<T>,
) {
  let nextSequence = 1;
  let latestSequence = 0;
  let outcome: Outcome<T> = failure("timeout", "navigation");
  let isTerminal = false;

  return {
    inspect,
    get outcome() {
      return outcome;
    },
    get isTerminal() {
      return isTerminal;
    },
  };

  async function inspect(window: PollWindow): Promise<boolean> {
    const sequence = nextSequence++;
    let inspection: SnapshotInspection<T>;
    try {
      const urlBefore = page.url();
      const html = await page.content();
      const urlAfter = page.url();
      if (urlBefore !== urlAfter || !canAccept()) return false;
      inspection = inspectSnapshot({ html, url: urlAfter });
    } catch (error) {
      if (canAccept()) record(navigationFailure(error), !isConnected());
      return false;
    }
    if (!canAccept()) return false;
    record(inspection.outcome, inspection.isTerminal);
    return true;

    function canAccept(): boolean {
      return sequence > latestSequence && window.acceptsCompletion();
    }

    function record(result: Outcome<T>, shouldFinish: boolean): void {
      latestSequence = sequence;
      outcome = result;
      if (shouldFinish) {
        isTerminal = true;
        window.finish();
      }
    }
  }
}

interface PollWindow {
  acceptsCompletion(): boolean;
  finish(): void;
}

interface PollOptions extends Deadline {
  until?: Promise<void>;
}

export async function pollPage(
  { clock, signal, deadline, until }: PollOptions,
  inspect: (window: PollWindow) => Promise<unknown>,
): Promise<void> {
  const timer = new AbortController();
  const pollSignal = AbortSignal.any([signal, timer.signal]);
  const startedAt = clock.now();
  let finished = false;
  let resolveFinished: () => void = () => {};
  let rejectFinished: (error: unknown) => void = () => {};
  const completion = new Promise<void>((resolve, reject) => {
    resolveFinished = resolve;
    rejectFinished = reject;
  });
  const window: PollWindow = {
    acceptsCompletion() {
      return !finished && !pollSignal.aborted && clock.now() <= deadline;
    },
    finish() {
      finished = true;
      resolveFinished();
    },
  };

  try {
    const limits = until ? [completion, until] : [completion];
    await Promise.race([...limits, schedule()]);
  } finally {
    timer.abort();
  }

  async function schedule(): Promise<void> {
    let nextCheckAt = startedAt;
    while (!finished && !pollSignal.aborted) {
      const now = clock.now();
      if (now >= deadline) break;
      const wakeAt = Math.min(nextCheckAt, deadline);
      if (now < wakeAt) {
        await clock.sleep(Math.ceil(wakeAt - now), pollSignal);
        continue;
      }
      void inspect(window).catch(rejectFinished);
      const nextTick = Math.floor((now - startedAt) / POLL_INTERVAL_MS) + 1;
      nextCheckAt = startedAt + nextTick * POLL_INTERVAL_MS;
    }
  }
}

export function failure(reason: string, retry: Failure["retry"] = "never"): Failure {
  return { ok: false, reason, retry };
}

export function navigationFailure(error: unknown): Failure {
  return failure(isTimeoutError(error) ? "timeout" : errorReason(error), "navigation");
}

export function isTimeoutError(error: unknown): boolean {
  return error instanceof Error && error.name === "TimeoutError";
}

export function errorMessage(error: unknown): string {
  return singleLine(error instanceof Error ? error.message : String(error));
}

export function errorReason(error: unknown): string {
  return `error: ${errorMessage(error)}`;
}

export function reportFailure(label: string, reason: string, deps: BrowserFlowDeps): number {
  deps.stderr(`${label} failed: ${singleLine(reason)}\n`);
  return 1;
}

export function singleLine(text: string): string {
  return text.replace(/\r\n|[\r\n\u2028\u2029]/g, " ");
}
