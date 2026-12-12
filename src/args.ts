import type { EngineName } from "./engines/types.js";
import type { UsageKind } from "./usage.js";

export interface SearchArgs {
  query: string;
  engine: EngineName | undefined;
  json: boolean;
}

export interface FetchArgs {
  url: string;
}

export interface ServeArgs {
  port: number;
  playwrightCore: string | undefined;
}

export interface ServeStopArgs {
  port: number;
}

export type ParseResult =
  | { readonly ok: true; readonly command: "help" }
  | { readonly ok: true; readonly command: "search"; readonly args: SearchArgs }
  | { readonly ok: true; readonly command: "fetch"; readonly args: FetchArgs }
  | { readonly ok: true; readonly command: "serve"; readonly args: ServeArgs }
  | { readonly ok: true; readonly command: "serve-start"; readonly args: ServeArgs }
  | { readonly ok: true; readonly command: "serve-stop"; readonly args: ServeStopArgs }
  | { readonly ok: false; readonly usage: UsageKind };

interface FlagSpecs {
  readonly value: readonly string[];
  readonly boolean: readonly string[];
}

interface Tokens {
  readonly positionals: readonly string[];
  readonly values: ReadonlyMap<string, string>;
  readonly booleans: ReadonlySet<string>;
}

const HELP_FLAG = "--help";
const FLAG_PREFIX = "--";
const DEFAULT_PORT = 9379;
const MIN_PORT = 1;
const MAX_PORT = 65535;
const ENGINE_NAMES = ["google", "duck", "bing"] as const satisfies readonly EngineName[];

const SEARCH_FLAGS: FlagSpecs = { value: ["--engine"], boolean: ["--json"] };
const FETCH_FLAGS: FlagSpecs = { value: [], boolean: [] };
const SERVE_FLAGS: FlagSpecs = { value: ["--port", "--playwright-core"], boolean: [] };
const SERVE_STOP_FLAGS: FlagSpecs = { value: ["--port"], boolean: [] };

export function parseArgs(argv: string[]): ParseResult {
  const [subcommand, ...rest] = argv;

  if (subcommand === undefined) return usageError("full");
  if (subcommand === HELP_FLAG && rest.length === 0) return { ok: true, command: "help" };

  switch (subcommand) {
    case "search":
      return parseSearch(rest);
    case "fetch":
      return parseFetch(rest);
    case "serve":
      return parseServe(rest);
    default:
      return usageError("full");
  }
}

function parseSearch(argv: string[]): ParseResult {
  const tokens = tokenize(argv, SEARCH_FLAGS);
  if (tokens === undefined) return usageError("search");

  const query = tokens.positionals[0];
  const engineValue = tokens.values.get("--engine");
  const engine = engineValue === undefined ? undefined : toEngineName(engineValue);

  const hasSingleQuery = tokens.positionals.length === 1 && query !== "";
  const isEngineInvalid = engineValue !== undefined && engine === undefined;
  if (!hasSingleQuery || isEngineInvalid) return usageError("search");

  return {
    ok: true,
    command: "search",
    args: { query, engine, json: tokens.booleans.has("--json") },
  };
}

function parseFetch(argv: string[]): ParseResult {
  const tokens = tokenize(argv, FETCH_FLAGS);
  if (tokens === undefined || tokens.positionals.length !== 1) return usageError("fetch");

  return { ok: true, command: "fetch", args: { url: tokens.positionals[0] } };
}

function parseServe(argv: string[]): ParseResult {
  const [action, ...rest] = argv;

  const isPlainServe = action === undefined || isFlag(action);
  if (isPlainServe) return parseServeRun("serve", argv);
  if (action === "start") return parseServeRun("serve-start", rest);
  if (action === "stop") return parseServeStop(rest);
  return usageError("serve");
}

function parseServeRun(command: "serve" | "serve-start", argv: string[]): ParseResult {
  const tokens = tokenize(argv, SERVE_FLAGS);
  if (tokens === undefined || tokens.positionals.length > 0) return usageError("serve");

  const port = resolvePort(tokens);
  if (port === undefined) return usageError("serve");

  return {
    ok: true,
    command,
    args: { port, playwrightCore: tokens.values.get("--playwright-core") },
  };
}

function parseServeStop(argv: string[]): ParseResult {
  const tokens = tokenize(argv, SERVE_STOP_FLAGS);
  if (tokens === undefined || tokens.positionals.length > 0) return usageError("serve");

  const port = resolvePort(tokens);
  if (port === undefined) return usageError("serve");

  return { ok: true, command: "serve-stop", args: { port } };
}

function tokenize(argv: string[], flags: FlagSpecs): Tokens | undefined {
  const positionals: string[] = [];
  const values = new Map<string, string>();
  const booleans = new Set<string>();

  for (let index = 0; index < argv.length; index++) {
    const arg = argv[index];

    if (flags.value.includes(arg)) {
      const value = argv.at(index + 1);
      if (value === undefined || !isValidFlagValue(arg, value)) return undefined;
      values.set(arg, value);
      index++;
    } else if (flags.boolean.includes(arg)) {
      booleans.add(arg);
    } else if (isFlag(arg)) {
      return undefined;
    } else {
      positionals.push(arg);
    }
  }

  return { positionals, values, booleans };
}

function isFlag(arg: string): boolean {
  return arg.startsWith(FLAG_PREFIX);
}

function isValidFlagValue(flag: string, value: string): boolean {
  switch (flag) {
    case "--engine":
      return toEngineName(value) !== undefined;
    case "--port":
      return parsePort(value) !== undefined;
    default:
      return true;
  }
}

function toEngineName(value: string): EngineName | undefined {
  return ENGINE_NAMES.find((name) => name === value);
}

function resolvePort(tokens: Tokens): number | undefined {
  const value = tokens.values.get("--port");
  if (value === undefined) return DEFAULT_PORT;
  return parsePort(value);
}

function parsePort(value: string): number | undefined {
  if (!/^[0-9]+$/.test(value)) return undefined;
  const port = Number(value);
  return MIN_PORT <= port && port <= MAX_PORT ? port : undefined;
}

function usageError(usage: UsageKind): ParseResult {
  return { ok: false, usage };
}
