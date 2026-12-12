import { randomInt } from "node:crypto";
import { spawn } from "node:child_process";
import {
  accessSync,
  constants,
  existsSync,
  readFileSync,
  realpathSync,
  rmSync,
  statSync,
} from "node:fs";
import type { Readable } from "node:stream";
import path from "node:path";
import type { LaunchOptions, NewBrowserOptions } from "camoufox";
import type { Browser } from "playwright-core";
import { createSignalGuard, type ExitSignal, type SignalGuard } from "./signals.js";
import { xServerAcceptsConnections } from "./x11-probe.js";

export interface LauncherApi {
  readonly INSTALL_DIR: string;
  Camoufox(options?: NewBrowserOptions): Promise<Browser>;
  launchOptions(options?: LaunchOptions): Promise<Record<string, unknown>>;
  camoufoxPath(): string;
  ensureCamoufoxInstalled(): Promise<string>;
}

export interface OutputLike {
  write(
    chunk: string | Uint8Array,
    encoding?: BufferEncoding,
    callback?: (error?: Error | null) => void,
  ): boolean;
}

export interface ChildLike {
  readonly pid?: number | undefined;
  readonly stderr: Readable | null;
  kill(signal: NodeJS.Signals): void;
  on(
    event: "exit",
    listener: (exitCode: number | null, signal: NodeJS.Signals | null) => void,
  ): void;
  on(event: "error", listener: (error: Error) => void): void;
}

export interface BrowserDeps {
  readonly platform: NodeJS.Platform;
  readonly env: NodeJS.ProcessEnv;
  readonly stdout: OutputLike;
  readonly stderr: OutputLike;
  readonly signalGuard: SignalGuard;
  now(): number;
  randomInteger(minInclusive: number, maxExclusive: number): number;
  findExecutable(name: string): string | undefined;
  isExecutableFile(filePath: string): boolean;
  fileExists(filePath: string): boolean;
  readTextFile(filePath: string): string;
  removeFile(filePath: string): void;
  realpath(filePath: string): string;
  spawnXvfb(
    command: string,
    args: readonly string[],
    options: { env: NodeJS.ProcessEnv },
  ): ChildLike;
  probeXServer(socketPath: string): Promise<boolean>;
  addSignalListener(signal: ExitSignal, listener: () => void): void;
  exitProcess(exitCode: number): never;
  loadLauncher(): Promise<LauncherApi>;
}

let processSignalGuard: SignalGuard | undefined;

export const nodeDeps: BrowserDeps = {
  platform: process.platform,
  env: process.env,
  stdout: process.stdout,
  stderr: process.stderr,
  get signalGuard(): SignalGuard {
    processSignalGuard ??= createSignalGuard(nodeDeps);
    return processSignalGuard;
  },
  now: () => Date.now(),
  randomInteger: (minInclusive, maxExclusive) => randomInt(minInclusive, maxExclusive),
  findExecutable: (name) => findExecutableOnPath(name, process.env),
  isExecutableFile,
  fileExists: (filePath) => existsSync(filePath),
  readTextFile: (filePath) => readFileSync(filePath, "utf8"),
  removeFile: (filePath) => rmSync(filePath, { force: true }),
  realpath: (filePath) => realpathSync(filePath),
  spawnXvfb: (command, args, options) =>
    spawn(command, args, {
      stdio: ["ignore", "ignore", "pipe"],
      detached: true,
      env: options.env,
    }),
  probeXServer: (socketPath) => xServerAcceptsConnections(socketPath),
  addSignalListener: (signal, listener) => {
    process.on(signal, listener);
  },
  exitProcess: (exitCode) => process.exit(exitCode),
  loadLauncher: loadCamoufoxLauncher,
};

async function loadCamoufoxLauncher(): Promise<LauncherApi> {
  const [launcher, pkgman] = await Promise.all([
    import("camoufox"),
    import("camoufox/dist/pkgman.js"),
  ]);
  return {
    INSTALL_DIR: launcher.INSTALL_DIR,
    Camoufox: launcher.Camoufox,
    launchOptions: launcher.launchOptions,
    camoufoxPath: pkgman.camoufoxPath,
    ensureCamoufoxInstalled: pkgman.ensureCamoufoxInstalled,
  };
}

function findExecutableOnPath(name: string, env: NodeJS.ProcessEnv): string | undefined {
  const searchDirectories = (env.PATH ?? "").split(path.delimiter).filter(Boolean);
  return searchDirectories.map((directory) => path.join(directory, name)).find(isExecutableFile);
}

function isExecutableFile(filePath: string): boolean {
  try {
    if (!statSync(filePath).isFile()) {
      return false;
    }
    accessSync(filePath, constants.X_OK);
    return true;
  } catch {
    return false;
  }
}
