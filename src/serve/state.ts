import { randomUUID } from "node:crypto";
import {
  closeSync,
  mkdirSync,
  openSync,
  readFileSync,
  renameSync,
  rmSync,
  writeFileSync,
} from "node:fs";
import { homedir } from "node:os";
import { isAbsolute, join } from "node:path";

export const HOST = "127.0.0.1";
export const WS_PATH = "/camoufox";

export interface ServeState {
  readonly pid: number;
  readonly wsEndpoint: string;
  readonly startedAt: string;
  readonly argv: readonly string[];
  readonly commandLine: string;
  readonly browserPid: number;
  readonly browserStartedAt: string;
  readonly xvfbPid?: number;
  readonly xvfbStartedAt?: string;
}

export interface StateFile {
  readonly contents: string;
  readonly state: ServeState | undefined;
}

export function statePaths(
  port: number,
  platform = process.platform,
  env = process.env,
  home = homedir(),
) {
  const xdgStateHome = env.XDG_STATE_HOME;
  const localAppData = env.LOCALAPPDATA;
  let base = join(home, ".local", "state");
  if (platform === "linux" && xdgStateHome && isAbsolute(xdgStateHome)) {
    base = xdgStateHome;
  } else if (platform === "darwin") {
    base = join(home, "Library", "Application Support");
  } else if (platform === "win32") {
    base = localAppData && isAbsolute(localAppData) ? localAppData : join(home, "AppData", "Local");
  }
  const directory = join(base, "stealthserp");
  return {
    directory,
    statePath: join(directory, `serve-${port}.json`),
    logPath: join(directory, `serve-${port}.log`),
  };
}

export type StatePaths = ReturnType<typeof statePaths>;

export function wsEndpoint(port: number): string {
  return `ws://${HOST}:${port}${WS_PATH}`;
}

export function readState(statePath: string, port: number): StateFile | undefined {
  const contents = readStateContents(statePath);
  if (contents === undefined) return undefined;
  return { contents, state: parseState(contents, port) };
}

export function writeState(paths: StatePaths, state: ServeState): string {
  mkdirSync(paths.directory, { recursive: true, mode: 0o700 });
  const temporaryPath = `${paths.statePath}.${randomUUID()}.tmp`;
  const contents = `${JSON.stringify(state)}\n`;
  const temporaryFile = openSync(temporaryPath, "wx", 0o600);
  try {
    try {
      writeFileSync(temporaryFile, contents);
    } finally {
      closeSync(temporaryFile);
    }
    renameSync(temporaryPath, paths.statePath);
  } finally {
    rmSync(temporaryPath, { force: true });
  }
  return contents;
}

export function removeState(statePath: string, contents: string): void {
  if (readStateContents(statePath) === contents) {
    rmSync(statePath, { force: true });
  }
}

export function hasCode(error: unknown, code: string): boolean {
  return error instanceof Error && "code" in error && error.code === code;
}

function readStateContents(statePath: string): string | undefined {
  try {
    return readFileSync(statePath, "utf8");
  } catch (error) {
    if (hasCode(error, "ENOENT")) return undefined;
    throw error;
  }
}

function parseState(contents: string, port: number): ServeState | undefined {
  let parsed: unknown;
  try {
    parsed = JSON.parse(contents);
  } catch (error) {
    if (error instanceof SyntaxError) return undefined;
    throw error;
  }
  if (typeof parsed !== "object" || parsed === null) return undefined;

  const {
    pid,
    wsEndpoint: endpoint,
    startedAt,
    argv,
    commandLine,
    browserPid,
    browserStartedAt,
    xvfbPid,
    xvfbStartedAt,
  } = parsed as Partial<Record<keyof ServeState, unknown>>;
  if (
    !isPid(pid) ||
    endpoint !== wsEndpoint(port) ||
    !isNonemptyString(startedAt) ||
    !isArgv(argv) ||
    !isNonemptyString(commandLine) ||
    !isPid(browserPid) ||
    browserPid === pid ||
    !isNonemptyString(browserStartedAt)
  ) {
    return undefined;
  }

  const state = {
    pid,
    wsEndpoint: endpoint,
    startedAt,
    argv,
    commandLine,
    browserPid,
    browserStartedAt,
  };
  if (xvfbPid === undefined && xvfbStartedAt === undefined) return state;
  if (
    !isPid(xvfbPid) ||
    xvfbPid === pid ||
    xvfbPid === browserPid ||
    !isNonemptyString(xvfbStartedAt)
  ) {
    return undefined;
  }
  return { ...state, xvfbPid, xvfbStartedAt };
}

function isArgv(argv: unknown): argv is string[] {
  return Array.isArray(argv) && argv.length >= 3 && argv.every((arg) => typeof arg === "string");
}

function isNonemptyString(text: unknown): text is string {
  return typeof text === "string" && text.length > 0;
}

function isPid(pid: unknown): pid is number {
  return typeof pid === "number" && Number.isInteger(pid) && pid > 0 && pid <= 0x7fffffff;
}
