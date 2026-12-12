import { execFileSync } from "node:child_process";
import { readdirSync, readFileSync, readlinkSync, realpathSync } from "node:fs";
import { basename, isAbsolute, resolve, win32 } from "node:path";
import { parseArgs } from "../args.js";
import { hasCode, type ServeState } from "./state.js";

interface ProcessSnapshot {
  readonly startedAt: string;
  readonly commandLine: string;
}

export interface ProcessIdentity {
  readonly pid: number;
  readonly startedAt: string;
}

interface ProcessTreeEntry extends ProcessIdentity {
  readonly parentPid: number;
}

const INSPECT_TIMEOUT_MS = 3_000;
let linuxBootId: string | undefined;

export function cliEntry(): string {
  return realpathSync(process.argv[1]);
}

export function inspectProcess(
  pid: number,
  budgetMs = INSPECT_TIMEOUT_MS,
): ProcessSnapshot | undefined {
  const timeoutMs = Math.min(INSPECT_TIMEOUT_MS, budgetMs);
  switch (process.platform) {
    case "linux":
      return readLinuxProcess(pid);
    case "win32":
      return readWindowsProcess(pid, timeoutMs);
    default:
      return readPsProcess(pid, timeoutMs);
  }
}

export function processStartTime(pid: number, budgetMs?: number): string | undefined {
  if (process.platform === "linux") return readLinuxStat(pid)?.startedAt;
  return inspectProcess(pid, budgetMs)?.startedAt;
}

export function listDescendants(pid: number): ProcessIdentity[] {
  let processes: ProcessTreeEntry[];
  switch (process.platform) {
    case "linux":
      processes = readdirSync("/proc")
        .filter((entry) => /^\d+$/.test(entry))
        .flatMap((entry) => readLinuxStat(Number(entry)) ?? []);
      break;
    case "win32":
      processes = readWindowsProcessTree();
      break;
    default:
      processes = readPsProcessTree();
  }

  const parent = processes.find((entry) => entry.pid === pid);
  if (!parent) return [];
  if (!parent.startedAt) throw new Error(`Could not identify background process ${pid}.`);

  const childrenByParent = new Map<number, ProcessTreeEntry[]>();
  for (const entry of processes) {
    const siblings = childrenByParent.get(entry.parentPid);
    if (siblings) siblings.push(entry);
    else childrenByParent.set(entry.parentPid, [entry]);
  }

  const visited = new Set([pid]);
  const descendants: ProcessIdentity[] = [];
  const parents = [parent];
  for (let index = 0; index < parents.length; index += 1) {
    const current = parents[index];
    for (const child of childrenByParent.get(current.pid) ?? []) {
      if (visited.has(child.pid)) continue;
      if (!child.startedAt) throw new Error(`Could not identify descendant process ${child.pid}.`);
      if (process.platform === "win32" && BigInt(child.startedAt) < BigInt(current.startedAt)) {
        continue;
      }
      visited.add(child.pid);
      parents.push(child);
      descendants.push({ pid: child.pid, startedAt: child.startedAt });
    }
  }
  return descendants;
}

export function isServeProcess(state: ServeState, port: number): boolean {
  const cliArgs = state.argv.slice(2);
  const invocation = parseArgs(cliArgs);
  if (!invocation.ok || invocation.command !== "serve" || invocation.args.port !== port)
    return false;

  const snapshot = inspectProcess(state.pid);
  if (
    !snapshot ||
    snapshot.startedAt !== state.startedAt ||
    snapshot.commandLine !== state.commandLine
  )
    return false;
  if (process.platform === "win32") {
    return matchesWindowsArgv(snapshot.commandLine, state.argv);
  }
  if (process.platform !== "linux") {
    return matchesPsArgv(snapshot.commandLine, state.argv);
  }

  const actualArgs = linuxArgv(snapshot.commandLine);
  const entryIndex = actualArgs.length - cliArgs.length - 1;
  return (
    entryIndex > 0 &&
    actualArgs.slice(entryIndex + 1).every((arg, index) => arg === cliArgs[index]) &&
    matchesLinuxEntry(state.pid, actualArgs[entryIndex], state.argv[1])
  );
}

export function isXvfbProcess(pid: number, startedAt: string, budgetMs?: number): boolean {
  if (process.platform !== "linux") return false;
  const snapshot = inspectProcess(pid, budgetMs);
  if (!snapshot && processStartTime(pid, budgetMs) === startedAt) {
    throw new Error(`Could not identify Xvfb process ${pid}.`);
  }
  if (snapshot?.startedAt !== startedAt) return false;
  const executable = linuxArgv(snapshot.commandLine)[0];
  return executable !== undefined && basename(executable) === "Xvfb";
}

export function sendSignal(pid: number, signal: "SIGTERM" | "SIGKILL"): void {
  try {
    process.kill(pid, signal);
  } catch (error) {
    if (!hasCode(error, "ESRCH")) throw error;
  }
}

function readLinuxProcess(pid: number): ProcessSnapshot | undefined {
  const identity = readLinuxStat(pid);
  if (!identity) return undefined;
  try {
    const commandLine = readFileSync(`/proc/${pid}/cmdline`, "utf8");
    if (commandLine === "") return undefined;
    return { startedAt: identity.startedAt, commandLine };
  } catch (error) {
    if (hasCode(error, "ENOENT") || hasCode(error, "ESRCH")) return undefined;
    throw error;
  }
}

function readLinuxStat(pid: number): ProcessTreeEntry | undefined {
  try {
    const stat = readFileSync(`/proc/${pid}/stat`, "utf8");
    const [state, ...fields] = stat
      .slice(stat.lastIndexOf(") ") + 2)
      .trimEnd()
      .split(" ");
    const startTicks = fields[18];
    if (state === "Z" || state === "X") return undefined;
    if (!startTicks) throw new Error(`Could not read process ${pid} from /proc.`);

    linuxBootId ??= readFileSync("/proc/sys/kernel/random/boot_id", "utf8").trim();
    return { pid, parentPid: Number(fields[0]), startedAt: `${linuxBootId}:${startTicks}` };
  } catch (error) {
    if (hasCode(error, "ENOENT") || hasCode(error, "ESRCH")) return undefined;
    throw error;
  }
}

function matchesLinuxEntry(pid: number, liveEntry: string, recordedEntry: string): boolean {
  if (liveEntry === recordedEntry && isAbsolute(liveEntry)) return true;
  try {
    const absoluteLiveEntry = isAbsolute(liveEntry)
      ? liveEntry
      : resolve(readlinkSync(`/proc/${pid}/cwd`), liveEntry);
    return (
      absoluteLiveEntry === recordedEntry ||
      realpathSync(absoluteLiveEntry) === realpathSync(recordedEntry)
    );
  } catch (error) {
    if (hasCode(error, "ENOENT") || hasCode(error, "ESRCH") || hasCode(error, "ENOTDIR"))
      return false;
    throw error;
  }
}

function linuxArgv(commandLine: string): string[] {
  return commandLine.split("\0").slice(0, -1);
}

function normalizePsCommandLine(commandLine: string): string {
  return commandLine.trim().replace(/\s+/g, " ");
}

function matchesPsArgv(commandLine: string, argv: readonly string[]): boolean {
  const live = normalizePsCommandLine(commandLine);
  const runtime = normalizePsCommandLine(argv[0]);
  const cliArgs = normalizePsCommandLine(argv.slice(2).join(" "));
  const prefix = `${runtime} `;
  const suffix = ` ${cliArgs}`;
  if (
    !live.startsWith(prefix) ||
    !live.endsWith(suffix) ||
    live.length <= prefix.length + suffix.length
  ) {
    return false;
  }
  const liveEntry = live.slice(prefix.length, live.length - suffix.length);
  return matchesNonLinuxEntry(liveEntry, normalizePsCommandLine(argv[1]), "darwin");
}

function matchesWindowsArgv(commandLine: string, argv: readonly string[]): boolean {
  const trimmed = commandLine.trim();
  const args = [...trimmed.matchAll(/(?:^|\s+)(?:"([^"]*)"|([^"\s]+))(?=\s|$)/gy)];
  if (args.map(([matched]) => matched).join("") !== trimmed || args.length !== argv.length)
    return false;
  return args.every(([, quoted, unquoted], index) => {
    const trailingBackslashes = quoted?.match(/\\+$/)?.[0].length ?? 0;
    if (trailingBackslashes % 2 !== 0) return false;
    const arg =
      trailingBackslashes > 0 ? quoted.slice(0, -trailingBackslashes / 2) : (quoted ?? unquoted);
    if (index === 0) {
      return win32.normalize(arg).toLowerCase() === win32.normalize(argv[0]).toLowerCase();
    }
    if (index === 1) return matchesNonLinuxEntry(arg, argv[1], "win32");
    return arg === argv[index];
  });
}

type ParsedEntryPath =
  | { readonly kind: "absolute"; readonly root: string; readonly segments: readonly string[] }
  | { readonly kind: "drive-root"; readonly segments: readonly string[] }
  | {
      readonly kind: "relative";
      readonly drive: string | undefined;
      readonly segments: readonly string[];
    };

function matchesNonLinuxEntry(
  liveEntry: string,
  recordedEntry: string,
  platform: "darwin" | "win32",
): boolean {
  const isWindows = platform === "win32";
  const recorded = parseEntryPath(recordedEntry, isWindows);
  if (recorded?.kind !== "absolute") return false;
  const live = parseEntryPath(liveEntry, isWindows);
  if (!live) return false;

  switch (live.kind) {
    case "absolute":
      return live.root === recorded.root && arraysEqual(live.segments, recorded.segments);
    case "drive-root":
      return recorded.root.endsWith(":/") && arraysEqual(live.segments, recorded.segments);
    case "relative":
      if (live.drive !== undefined && recorded.root !== `${live.drive}/`) return false;
      return endsWithSegments(recorded.segments, live.segments);
    default: {
      const exhaustive: never = live;
      return exhaustive;
    }
  }
}

function parseEntryPath(rawPath: string, isWindows: boolean): ParsedEntryPath | undefined {
  const slashed = rawPath.replace(/\\/g, "/");
  const normalized = isWindows ? slashed.toLowerCase() : slashed;
  const lastPart = normalized.split("/").at(-1);
  if (lastPart === undefined || lastPart === "" || lastPart === "." || lastPart === "..") {
    return undefined;
  }

  if (isWindows) {
    const unc = /^\/\/([^/]+)\/([^/]+)\/(.*)$/.exec(normalized);
    if (unc) {
      const segments = normalizeAbsoluteSegments(unc[3]);
      return segments ? { kind: "absolute", root: `//${unc[1]}/${unc[2]}/`, segments } : undefined;
    }
    const driveAbsolute = /^([a-z]:)\/(.*)$/.exec(normalized);
    if (driveAbsolute) {
      const segments = normalizeAbsoluteSegments(driveAbsolute[2]);
      return segments ? { kind: "absolute", root: `${driveAbsolute[1]}/`, segments } : undefined;
    }
    const driveRelative = /^([a-z]:)([^/].*)$/.exec(normalized);
    if (driveRelative) {
      const segments = normalizeRelativeSegments(driveRelative[2]);
      return segments ? { kind: "relative", drive: driveRelative[1], segments } : undefined;
    }
    if (normalized.startsWith("/")) {
      const segments = normalizeAbsoluteSegments(normalized.slice(1));
      return segments ? { kind: "drive-root", segments } : undefined;
    }
    const segments = normalizeRelativeSegments(normalized);
    return segments ? { kind: "relative", drive: undefined, segments } : undefined;
  }

  if (normalized.startsWith("/")) {
    const segments = normalizeAbsoluteSegments(normalized.slice(1));
    return segments ? { kind: "absolute", root: "/", segments } : undefined;
  }
  const segments = normalizeRelativeSegments(normalized);
  return segments ? { kind: "relative", drive: undefined, segments } : undefined;
}

function normalizeAbsoluteSegments(pathTail: string): string[] | undefined {
  const segments: string[] = [];
  for (const part of pathTail.split("/")) {
    if (part === "" || part === ".") continue;
    if (part === "..") segments.pop();
    else segments.push(part);
  }
  return segments.length > 0 ? segments : undefined;
}

function normalizeRelativeSegments(pathTail: string): string[] | undefined {
  const segments: string[] = [];
  for (const part of pathTail.split("/")) {
    if (part === "" || part === ".") continue;
    if (part === "..") {
      if (segments.length > 0 && segments.at(-1) !== "..") segments.pop();
      else segments.push("..");
    } else {
      segments.push(part);
    }
  }
  const firstSegmentIndex = segments.findIndex((segment) => segment !== "..");
  if (firstSegmentIndex === -1) return undefined;
  return segments.slice(firstSegmentIndex);
}

function arraysEqual(left: readonly string[], right: readonly string[]): boolean {
  return left.length === right.length && left.every((item, index) => item === right[index]);
}

function endsWithSegments(full: readonly string[], tail: readonly string[]): boolean {
  if (tail.length === 0 || tail.length > full.length) return false;
  const offset = full.length - tail.length;
  return tail.every((segment, index) => full[offset + index] === segment);
}

function readPsProcessTree(): ProcessTreeEntry[] {
  const output = execFileSync(
    "ps",
    ["-ax", "-o", "pid=", "-o", "ppid=", "-o", "state=", "-o", "lstart="],
    {
      encoding: "utf8",
      env: { ...process.env, LC_ALL: "C" },
      timeout: INSPECT_TIMEOUT_MS,
      killSignal: "SIGKILL",
    },
  );
  return output
    .trim()
    .split("\n")
    .flatMap((line) => {
      const match = /^\s*(\d+)\s+(\d+)\s+(\S+)\s+(\S+\s+\S+\s+\d+\s+\S+\s+\d+)\s*$/.exec(line);
      if (!match) throw new Error("Could not read the process tree from ps.");
      const [, pid, parentPid, state, startedAt] = match;
      return state.startsWith("Z")
        ? []
        : { pid: Number(pid), parentPid: Number(parentPid), startedAt };
    });
}

function readWindowsProcessTree(): ProcessTreeEntry[] {
  const output = runWindowsInspection(
    "ConvertTo-Json -Compress -InputObject @(Get-CimInstance Win32_Process | % { " +
      "@{ pid = $_.ProcessId; parentPid = $_.ParentProcessId; " +
      "startedAt = if ($_.CreationDate) { $_.CreationDate.ToUniversalTime().Ticks.ToString() } } })",
    INSPECT_TIMEOUT_MS,
  );
  const processes: unknown = JSON.parse(output);
  if (!Array.isArray(processes)) throw new Error("Could not read the Windows process tree.");
  return processes.map((entry: unknown) => {
    if (
      typeof entry !== "object" ||
      entry === null ||
      !("pid" in entry) ||
      typeof entry.pid !== "number" ||
      !Number.isInteger(entry.pid) ||
      entry.pid < 0 ||
      !("parentPid" in entry) ||
      typeof entry.parentPid !== "number" ||
      !Number.isInteger(entry.parentPid) ||
      entry.parentPid < 0 ||
      !("startedAt" in entry) ||
      (entry.startedAt !== null &&
        (typeof entry.startedAt !== "string" || !/^\d+$/.test(entry.startedAt)))
    ) {
      throw new Error("Could not read the Windows process tree.");
    }
    return { pid: entry.pid, parentPid: entry.parentPid, startedAt: entry.startedAt ?? "" };
  });
}

function readPsProcess(pid: number, timeoutMs: number): ProcessSnapshot | undefined {
  let output: string;
  try {
    output = execFileSync(
      "ps",
      ["-ww", "-p", String(pid), "-o", "state=", "-o", "lstart=", "-o", "command="],
      {
        encoding: "utf8",
        env: { ...process.env, LC_ALL: "C" },
        timeout: timeoutMs,
        killSignal: "SIGKILL",
      },
    );
  } catch (error) {
    if (error instanceof Error && "status" in error && error.status === 1) return undefined;
    throw error;
  }
  if (!output.trim()) return undefined;
  const match = /^\s*(\S+)\s+(\S+\s+\S+\s+\d+\s+\S+\s+\d+)(?:[ \t]+(.*))?$/m.exec(output);
  if (!match) throw new Error(`Could not read process ${pid} from ps.`);
  if (match[1].startsWith("Z")) return undefined;
  return { startedAt: match[2], commandLine: match[3] ?? "" };
}

function readWindowsProcess(pid: number, timeoutMs: number): ProcessSnapshot | undefined {
  const output = runWindowsInspection(
    `$p = Get-CimInstance Win32_Process -Filter 'ProcessId = ${pid}'; ` +
      `if ($p) { @{ startedAt = $p.CreationDate.ToUniversalTime().Ticks.ToString(); commandLine = $p.CommandLine } | ConvertTo-Json -Compress }`,
    timeoutMs,
  );
  if (!output) return undefined;
  const snapshot: unknown = JSON.parse(output);
  if (
    typeof snapshot === "object" &&
    snapshot !== null &&
    "startedAt" in snapshot &&
    typeof snapshot.startedAt === "string" &&
    "commandLine" in snapshot &&
    typeof snapshot.commandLine === "string"
  ) {
    return { startedAt: snapshot.startedAt, commandLine: snapshot.commandLine };
  }
  throw new Error(`Could not inspect process ${pid}.`);
}

function runWindowsInspection(script: string, timeoutMs: number): string {
  return execFileSync(
    "powershell.exe",
    [
      "-NoProfile",
      "-NonInteractive",
      "-Command",
      "$ErrorActionPreference = 'Stop'; [Console]::OutputEncoding = [System.Text.UTF8Encoding]::new(); " +
        script,
    ],
    { encoding: "utf8", windowsHide: true, timeout: timeoutMs, killSignal: "SIGKILL" },
  ).trim();
}
