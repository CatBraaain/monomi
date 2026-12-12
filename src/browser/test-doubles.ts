import { PassThrough } from "node:stream";
import type { Browser } from "playwright-core";
import { type BrowserDeps, type ChildLike, type LauncherApi, type OutputLike } from "./deps.js";
import { createSignalGuard, type ExitSignal, type SignalDeps } from "./signals.js";

type ExitListener = (exitCode: number | null, signal: NodeJS.Signals | null) => void;
type ErrorListener = (error: Error) => void;

export class FakeChildProcess implements ChildLike {
  private static nextPid = 1000;

  readonly pid = FakeChildProcess.nextPid++;
  readonly stderr = new PassThrough();
  readonly killSignals: NodeJS.Signals[] = [];
  ignoreSigterm = false;

  hasExited = false;
  private readonly exitListeners: ExitListener[] = [];
  private readonly errorListeners: ErrorListener[] = [];

  kill(signal: NodeJS.Signals): void {
    this.killSignals.push(signal);
    if (signal === "SIGTERM" && !this.ignoreSigterm) {
      this.exit(0, null);
    }
    if (signal === "SIGKILL") {
      this.exit(null, "SIGKILL");
    }
  }

  on(event: "exit", listener: ExitListener): void;
  on(event: "error", listener: ErrorListener): void;
  on(event: "exit" | "error", listener: ExitListener | ErrorListener): void {
    if (event === "exit") {
      this.exitListeners.push(listener as ExitListener);
    } else {
      this.errorListeners.push(listener as ErrorListener);
    }
  }

  exit(exitCode: number | null, signal: NodeJS.Signals | null = null): void {
    if (this.hasExited) {
      return;
    }
    this.hasExited = true;
    for (const listener of this.exitListeners) {
      listener(exitCode, signal);
    }
  }

  failToSpawn(message: string): void {
    for (const listener of this.errorListeners) {
      listener(new Error(message));
    }
  }

  writeStderr(text: string): void {
    this.stderr.write(text);
  }
}

export interface FakeOutput extends OutputLike {
  readonly chunks: string[];
}

export function createFakeOutput(): FakeOutput {
  const output: FakeOutput = {
    chunks: [],
    write(chunk, _encoding, callback) {
      output.chunks.push(String(chunk));
      callback?.();
      return true;
    },
  };
  return output;
}

export interface FakeSignals extends SignalDeps {
  readonly listeners: Map<ExitSignal, () => void>;
  readonly exitCodes: number[];
  onExit: (exitCode: number) => void;
  send(signal: ExitSignal): void;
}

export function createFakeSignals(): FakeSignals {
  const signals: FakeSignals = {
    listeners: new Map(),
    exitCodes: [],
    onExit: () => {},
    addSignalListener(signal, listener) {
      signals.listeners.set(signal, listener);
    },
    exitProcess(exitCode) {
      signals.exitCodes.push(exitCode);
      signals.onExit(exitCode);
      return undefined as never;
    },
    send(signal) {
      signals.listeners.get(signal)?.();
    },
  };
  return signals;
}

export interface FakeBrowser {
  readonly closeCalls: number;
  readonly hasClosed: boolean;
  closeImpl: () => Promise<void>;
}

export function createFakeBrowser(): FakeBrowser {
  const browser = {
    closeCalls: 0,
    hasClosed: false,
    closeImpl: () => Promise.resolve(),
    async close(): Promise<void> {
      browser.closeCalls += 1;
      await browser.closeImpl();
      browser.hasClosed = true;
    },
  };
  return browser;
}

export function asBrowser(browser: FakeBrowser): Browser {
  return browser as unknown as Browser;
}

export type ManagedInstallState = "ready" | "missing" | "outdated";

const MANAGED_INSTALL_DIR = "/fake/cache/camoufox/browsers/official/152.0.4-beta.30";

export interface FakeLauncher extends LauncherApi {
  readonly camoufoxCalls: unknown[];
  readonly launchOptionsCalls: unknown[];
  camoufoxImpl: (options: unknown) => Promise<Browser>;
  launchOptionsImpl: (options: unknown) => Promise<Record<string, unknown>>;
  managedInstallState: ManagedInstallState;
  installImpl: () => Promise<void>;
  camoufoxPathImpl?: () => string;
  ensureCamoufoxInstalledImpl?: () => Promise<string>;
}

export function createFakeLauncher(): FakeLauncher {
  const launcher: FakeLauncher = {
    INSTALL_DIR: "/fake/cache/camoufox",
    camoufoxCalls: [],
    launchOptionsCalls: [],
    camoufoxImpl: () => Promise.reject(new Error("camoufoxImpl is not set")),
    launchOptionsImpl: async (options) => {
      const { executable_path, headless, timeout, handleSIGINT, handleSIGTERM, handleSIGHUP } =
        options as Record<string, unknown>;
      if (executable_path === undefined) {
        await launcher.ensureCamoufoxInstalled();
      }
      return {
        executablePath: executable_path ?? "/managed/camoufox-bin",
        args: [],
        env: {},
        firefoxUserPrefs: {},
        headless,
        timeout,
        handleSIGINT,
        handleSIGTERM,
        handleSIGHUP,
      };
    },
    managedInstallState: "ready",
    installImpl: () => Promise.resolve(),
    async Camoufox(options) {
      launcher.camoufoxCalls.push(options);
      return launcher.camoufoxImpl(options);
    },
    async launchOptions(options) {
      launcher.launchOptionsCalls.push(options);
      return launcher.launchOptionsImpl(options);
    },
    camoufoxPath() {
      if (launcher.camoufoxPathImpl !== undefined) {
        return launcher.camoufoxPathImpl();
      }
      if (launcher.managedInstallState === "missing") {
        throw new Error("not installed");
      }
      if (launcher.managedInstallState === "outdated") {
        throw new Error("Camoufox executable is outdated.");
      }
      return MANAGED_INSTALL_DIR;
    },
    async ensureCamoufoxInstalled() {
      if (launcher.ensureCamoufoxInstalledImpl !== undefined) {
        return launcher.ensureCamoufoxInstalledImpl();
      }
      if (launcher.managedInstallState === "ready") {
        return MANAGED_INSTALL_DIR;
      }
      await launcher.installImpl();
      launcher.managedInstallState = "ready";
      return MANAGED_INSTALL_DIR;
    },
  };
  return launcher;
}

export interface SpawnCall {
  readonly command: string;
  readonly args: readonly string[];
  readonly env: NodeJS.ProcessEnv;
}

export interface FakeDeps extends BrowserDeps {
  platform: NodeJS.Platform;
  findExecutable(name: string): string | undefined;
  readonly executables: Set<string>;
  readonly realpaths: Map<string, string>;
  readonly files: Map<string, string>;
  readonly spawned: FakeChildProcess[];
  readonly spawnCalls: SpawnCall[];
  readonly probedSocketPaths: string[];
  readonly answeringSocketPaths: Set<string>;
  readonly fakeStdout: FakeOutput;
  readonly fakeStderr: FakeOutput;
  readonly fakeSignals: FakeSignals;
  readonly fakeLauncher: FakeLauncher;
  randomFirstDisplayNumber: number;
  spawnFactory: () => FakeChildProcess;
}

export function createFakeDeps(): FakeDeps {
  const fakeStdout = createFakeOutput();
  const fakeStderr = createFakeOutput();
  const fakeSignals = createFakeSignals();
  const fakeLauncher = createFakeLauncher();
  let signalGuard: ReturnType<typeof createSignalGuard> | undefined;
  const deps: FakeDeps = {
    platform: "linux",
    env: {},
    stdout: fakeStdout,
    stderr: fakeStderr,
    get signalGuard() {
      signalGuard ??= createSignalGuard(fakeSignals);
      return signalGuard;
    },
    now: () => Date.now(),
    randomInteger: () => deps.randomFirstDisplayNumber,
    findExecutable: (name) =>
      name === "Xvfb" ? "/usr/bin/Xvfb" : name === "setpriv" ? "/usr/bin/setpriv" : undefined,
    isExecutableFile: (filePath) => deps.executables.has(filePath),
    fileExists: (filePath) => deps.files.has(filePath) || deps.executables.has(filePath),
    readTextFile: (filePath) => {
      const content = deps.files.get(filePath);
      if (content === undefined) {
        throw new Error(`ENOENT: ${filePath}`);
      }
      return content;
    },
    removeFile: (filePath) => {
      deps.files.delete(filePath);
    },
    realpath: (filePath) => deps.realpaths.get(filePath) ?? filePath,
    spawnXvfb: (command, args, options) => {
      const child = deps.spawnFactory();
      deps.spawned.push(child);
      deps.spawnCalls.push({ command, args, env: options.env });
      return child;
    },
    probeXServer: async (socketPath) => {
      deps.probedSocketPaths.push(socketPath);
      return deps.answeringSocketPaths.has(socketPath);
    },
    addSignalListener: (signal, listener) => {
      fakeSignals.addSignalListener(signal, listener);
    },
    exitProcess: (exitCode) => fakeSignals.exitProcess(exitCode),
    loadLauncher: async () => fakeLauncher,
    executables: new Set(),
    realpaths: new Map(),
    files: new Map(),
    spawned: [],
    spawnCalls: [],
    probedSocketPaths: [],
    answeringSocketPaths: new Set(),
    fakeStdout,
    fakeStderr,
    fakeSignals,
    fakeLauncher,
    randomFirstDisplayNumber: 100,
    spawnFactory: () => new FakeChildProcess(),
  };
  return deps;
}

export function lockFilePath(displayNumber: number): string {
  return `/tmp/.X${displayNumber}-lock`;
}

export function makeXvfbReady(
  deps: FakeDeps,
  child: FakeChildProcess,
  displayNumber: number,
): void {
  deps.files.set(lockFilePath(displayNumber), `${String(child.pid).padStart(10)}\n`);
  deps.answeringSocketPaths.add(`/tmp/.X11-unix/X${displayNumber}`);
}

export function lastSpawned(deps: FakeDeps): FakeChildProcess {
  const child = deps.spawned.at(-1);
  if (child === undefined) {
    throw new Error("Xvfb was not spawned");
  }
  return child;
}
