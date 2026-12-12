import { reportCleanupFailure } from "./cleanup-error.js";
import { type BrowserDeps, type ChildLike, nodeDeps } from "./deps.js";
import { sleep } from "./sleep.js";

const X_SOCKET_DIR = "/tmp/.X11-unix";
const XVFB_SCREEN = "1920x1080x24";
// Server flags follow the official launcher's virtual display (camoufox 0.5.9, dist/virtdisplay.js, VirtualDisplay.xvfbArgs).
const XVFB_SERVER_ARGS = [
  "-screen",
  "0",
  XVFB_SCREEN,
  "-ac",
  "-nolisten",
  "tcp",
  "-extension",
  "RENDER",
  "+extension",
  "GLX",
  "-extension",
  "COMPOSITE",
  "-extension",
  "XVideo",
  "-extension",
  "XVideo-MotionCompensation",
  "-extension",
  "XINERAMA",
  "-fp",
  "built-ins",
  "-nocursor",
  "-br",
];
const PARENT_DEATH_SIGNAL_ARGS = ["--pdeathsig", "TERM"];
const FIRST_DISPLAY_NUMBER = 20;
const LAST_DISPLAY_NUMBER = 255;
const MAX_DISPLAY_ATTEMPTS = 10;
const XVFB_START_TIMEOUT_MS = 5_000;
const EXIT_POLL_INTERVAL_MS = 10;
const SIGTERM_EXIT_TIMEOUT_MS = 3_000;
const SIGKILL_EXIT_TIMEOUT_MS = 1_000;
const STDERR_TAIL_LENGTH = 2_000;

export type DisplayModeDecision =
  | { readonly mode: "headless" }
  | { readonly mode: "virtual"; readonly xvfbPath: string };

export type DisplayMode = DisplayModeDecision["mode"];

export interface VirtualDisplay {
  readonly displayName: string;
  readonly displayNumber: number;
  readonly pid: number | undefined;
  stop(): Promise<void>;
}

type XvfbDeps = Pick<
  BrowserDeps,
  | "env"
  | "stderr"
  | "now"
  | "randomInteger"
  | "findExecutable"
  | "fileExists"
  | "readTextFile"
  | "removeFile"
  | "spawnXvfb"
  | "probeXServer"
>;

export function decideDisplayMode(
  deps: Pick<BrowserDeps, "platform" | "findExecutable"> = nodeDeps,
): DisplayModeDecision {
  if (deps.platform !== "linux") {
    return { mode: "headless" };
  }
  const xvfbPath = deps.findExecutable("Xvfb");
  if (xvfbPath === undefined) {
    return { mode: "headless" };
  }
  return { mode: "virtual", xvfbPath };
}

export async function startXvfb(
  xvfbPath: string,
  deps: XvfbDeps = nodeDeps,
  abort?: AbortSignal,
): Promise<VirtualDisplay> {
  const firstDisplayNumber = deps.randomInteger(FIRST_DISPLAY_NUMBER, LAST_DISPLAY_NUMBER + 1);
  const freeDisplayNumbers = displayNumbersFrom(firstDisplayNumber).filter(
    (displayNumber) => !deps.fileExists(lockFilePath(displayNumber)),
  );
  let lastError: Error | undefined;
  for (const displayNumber of freeDisplayNumbers.slice(0, MAX_DISPLAY_ATTEMPTS)) {
    abort?.throwIfAborted();
    const result = await tryStartXvfb(xvfbPath, displayNumber, deps, abort);
    if (result.status === "started") {
      return result.display;
    }
    if (result.status === "timedOut") {
      throw result.error;
    }
    lastError = result.error;
  }
  throw (
    lastError ??
    new Error(
      `Failed to start Xvfb: no free display number between ${FIRST_DISPLAY_NUMBER} and ${LAST_DISPLAY_NUMBER}`,
    )
  );
}

type XvfbReadiness = "acceptingConnections" | "exited" | "timedOut";

type XvfbStartResult =
  | { readonly status: "started"; readonly display: VirtualDisplay }
  | {
      readonly status: Exclude<XvfbReadiness, "acceptingConnections">;
      readonly error: Error;
    };

interface TrackedXvfb {
  readonly child: ChildLike;
  readonly displayNumber: number;
  readonly displayName: string;
  stderrTail: string;
  hasExited: boolean;
  exitDescription: string;
  isStopRequested: boolean;
  stopPromise: Promise<void> | undefined;
  onUnexpectedExit: () => void;
}

async function tryStartXvfb(
  xvfbPath: string,
  displayNumber: number,
  deps: XvfbDeps,
  abort: AbortSignal | undefined,
): Promise<XvfbStartResult> {
  const xvfb = trackXvfb(spawnXvfb(xvfbPath, displayNumber, deps), displayNumber);
  try {
    const readiness = await waitForXvfbReadiness(xvfb, deps, abort);
    abort?.throwIfAborted();
    if (readiness === "acceptingConnections") {
      return { status: "started", display: createVirtualDisplay(xvfb, deps) };
    }
    await stopXvfb(xvfb, deps);
    return { status: readiness, error: startXvfbError(xvfb, readiness) };
  } catch (error) {
    await stopXvfb(xvfb, deps);
    throw error;
  }
}

async function waitForXvfbReadiness(
  xvfb: TrackedXvfb,
  deps: XvfbDeps,
  abort: AbortSignal | undefined,
): Promise<XvfbReadiness> {
  const deadline = deps.now() + XVFB_START_TIMEOUT_MS;
  while (deps.now() < deadline) {
    abort?.throwIfAborted();
    if (xvfb.hasExited) {
      return "exited";
    }
    if (await isAcceptingConnections(xvfb, deps)) {
      return "acceptingConnections";
    }
    await sleep(EXIT_POLL_INTERVAL_MS);
  }
  return "timedOut";
}

async function isAcceptingConnections(xvfb: TrackedXvfb, deps: XvfbDeps): Promise<boolean> {
  const lockOwnerPid = readLockOwnerPid(lockFilePath(xvfb.displayNumber), deps);
  if (lockOwnerPid !== xvfb.child.pid) {
    return false;
  }
  const fileSocketPath = `${X_SOCKET_DIR}/X${xvfb.displayNumber}`;
  if (await deps.probeXServer(fileSocketPath)) {
    return true;
  }
  return deps.probeXServer(`\0${fileSocketPath}`);
}

function startXvfbError(xvfb: TrackedXvfb, failure: XvfbReadiness): Error {
  if (failure === "timedOut") {
    return new Error(
      `Failed to start Xvfb on display ${xvfb.displayName}: it did not accept connections within ${XVFB_START_TIMEOUT_MS / 1000} seconds`,
    );
  }
  return new Error(
    `Failed to start Xvfb on display ${xvfb.displayName} (${xvfb.exitDescription}): ${lastStderrLine(xvfb) ?? "no output on stderr"}`,
  );
}

function stopXvfb(xvfb: TrackedXvfb, deps: XvfbDeps): Promise<void> {
  xvfb.isStopRequested = true;
  xvfb.stopPromise ??= terminateXvfb(xvfb, deps);
  return xvfb.stopPromise;
}

async function terminateXvfb(xvfb: TrackedXvfb, deps: XvfbDeps): Promise<void> {
  try {
    if (!xvfb.hasExited) {
      try {
        xvfb.child.kill("SIGTERM");
        await waitForXvfbExit(xvfb, SIGTERM_EXIT_TIMEOUT_MS, deps);
      } catch {
        // Try SIGKILL even if SIGTERM could not be sent.
      }
    }
    if (!xvfb.hasExited) {
      xvfb.child.kill("SIGKILL");
      await waitForXvfbExit(xvfb, SIGKILL_EXIT_TIMEOUT_MS, deps);
    }
    if (!xvfb.hasExited) {
      throw new Error("Xvfb did not exit after SIGKILL");
    }
    removeOwnLockFile(xvfb, deps);
  } catch (error) {
    reportCleanupFailure(deps.stderr, `stop Xvfb on display ${xvfb.displayName}`, error);
  }
}

async function waitForXvfbExit(
  xvfb: TrackedXvfb,
  timeoutMs: number,
  deps: XvfbDeps,
): Promise<void> {
  const deadline = deps.now() + timeoutMs;
  while (!xvfb.hasExited && deps.now() < deadline) {
    await sleep(EXIT_POLL_INTERVAL_MS);
  }
}

function removeOwnLockFile(xvfb: TrackedXvfb, deps: XvfbDeps): void {
  const lockFile = lockFilePath(xvfb.displayNumber);
  if (readLockOwnerPid(lockFile, deps) !== xvfb.child.pid) {
    return;
  }
  deps.removeFile(lockFile);
}

function readLockOwnerPid(
  lockFile: string,
  deps: Pick<XvfbDeps, "readTextFile">,
): number | undefined {
  try {
    return Number.parseInt(deps.readTextFile(lockFile), 10);
  } catch {
    return undefined;
  }
}

function createVirtualDisplay(xvfb: TrackedXvfb, deps: XvfbDeps): VirtualDisplay {
  xvfb.onUnexpectedExit = () => {
    deps.stderr.write(
      `stealthserp: Xvfb on display ${xvfb.displayName} exited unexpectedly (${xvfb.exitDescription}). Last Xvfb output: ${lastStderrLine(xvfb) ?? "(none)"}\n`,
    );
  };
  return {
    displayName: xvfb.displayName,
    displayNumber: xvfb.displayNumber,
    pid: xvfb.child.pid,
    stop() {
      return stopXvfb(xvfb, deps);
    },
  };
}

function trackXvfb(child: ChildLike, displayNumber: number): TrackedXvfb {
  const xvfb: TrackedXvfb = {
    child,
    displayNumber,
    displayName: `:${displayNumber}`,
    stderrTail: "",
    hasExited: false,
    exitDescription: "",
    isStopRequested: false,
    stopPromise: undefined,
    onUnexpectedExit: () => {},
  };
  child.on("error", (error) => {
    // A failed kill can emit an error without the child having exited.
    if (child.pid === undefined) {
      recordExit(xvfb, error.message);
    }
  });
  child.on("exit", (exitCode, signal) => {
    recordExit(xvfb, describeExit(exitCode, signal));
  });
  child.stderr?.on("data", (chunk: Buffer) => {
    xvfb.stderrTail = (xvfb.stderrTail + chunk.toString()).slice(-STDERR_TAIL_LENGTH);
  });
  return xvfb;
}

function recordExit(xvfb: TrackedXvfb, exitDescription: string): void {
  if (xvfb.hasExited) {
    return;
  }
  xvfb.hasExited = true;
  xvfb.exitDescription = exitDescription;
  if (!xvfb.isStopRequested) {
    xvfb.onUnexpectedExit();
  }
}

function spawnXvfb(xvfbPath: string, displayNumber: number, deps: XvfbDeps): ChildLike {
  const serverArgs = [`:${displayNumber}`, ...XVFB_SERVER_ARGS];
  const env = {
    ...deps.env,
    __GLX_VENDOR_LIBRARY_NAME: "mesa",
    LIBGL_ALWAYS_SOFTWARE: "1",
  };
  const setprivPath = deps.findExecutable("setpriv");
  if (setprivPath === undefined) {
    return deps.spawnXvfb(xvfbPath, serverArgs, { env });
  }
  return deps.spawnXvfb(setprivPath, [...PARENT_DEATH_SIGNAL_ARGS, xvfbPath, ...serverArgs], {
    env,
  });
}

function displayNumbersFrom(firstDisplayNumber: number): number[] {
  const displayNumberCount = LAST_DISPLAY_NUMBER + 1 - FIRST_DISPLAY_NUMBER;
  return Array.from(
    { length: displayNumberCount },
    (_value, offset) =>
      FIRST_DISPLAY_NUMBER +
      ((firstDisplayNumber - FIRST_DISPLAY_NUMBER + offset) % displayNumberCount),
  );
}

function lockFilePath(displayNumber: number): string {
  return `/tmp/.X${displayNumber}-lock`;
}

function describeExit(exitCode: number | null, signal: NodeJS.Signals | null): string {
  return signal === null ? `exit code ${exitCode}` : `signal ${signal}`;
}

function lastStderrLine(xvfb: TrackedXvfb): string | undefined {
  return xvfb.stderrTail
    .split("\n")
    .map((line) => line.trim())
    .filter(Boolean)
    .at(-1);
}
