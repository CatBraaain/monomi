import { accessSync, constants, readFileSync, realpathSync, statSync } from "node:fs";
import { createRequire } from "node:module";
import { delimiter, resolve } from "node:path";
import { pathToFileURL } from "node:url";
import type { BrowserType } from "playwright-core";

export const CORE_NOT_FOUND =
  "playwright-core not found. Install playwright-cli or pass --playwright-core <path>.";

type Firefox = Pick<BrowserType, "launchServer">;

interface PlaywrightDeps {
  readonly pathEnv: string | undefined;
  readonly platform: NodeJS.Platform;
  readonly isExecutable: (candidate: string) => boolean;
  readonly realpath: (candidate: string) => string;
  readonly resolveFrom: (entryPath: string, specifier: string) => string;
  readonly importFrom: (entryUrl: string) => Promise<unknown>;
  readonly readManifest: (manifestPath: string) => string;
}

export async function loadFirefox(
  packageRoot: string | undefined,
  deps: PlaywrightDeps = nodeDeps,
): Promise<Firefox> {
  try {
    const entry =
      packageRoot === undefined ? locatePlaywrightCore(deps) : explicitCoreEntry(packageRoot, deps);
    const playwright: unknown = await withoutPwDebug(() =>
      deps.importFrom(pathToFileURL(entry).href),
    );
    if (hasFirefox(playwright)) return playwright.firefox;
    if (
      typeof playwright === "object" &&
      playwright !== null &&
      "default" in playwright &&
      hasFirefox(playwright.default)
    ) {
      return playwright.default.firefox;
    }
  } catch (error) {
    throw new Error(CORE_NOT_FOUND, { cause: error });
  }
  throw new Error(CORE_NOT_FOUND);
}

// Playwright 1.62 reads PWDEBUG (and npm_config_pwdebug / npm_package_config_pwdebug) once when its debug module initializes and then forces a headed launch (playwright-core/lib/coreBundle.js: getFromENV, _debugMode, _validateLaunchOptions).
const PWDEBUG_ENV_KEYS = ["PWDEBUG", "npm_config_pwdebug", "npm_package_config_pwdebug"] as const;
type PwDebugEnvKey = (typeof PWDEBUG_ENV_KEYS)[number];

let pwDebugSuppressionDepth = 0;
let savedPwDebugEnv: Partial<Record<PwDebugEnvKey, string>> = {};

export async function withoutPwDebug<T>(task: () => T | Promise<T>): Promise<T> {
  if (pwDebugSuppressionDepth === 0) {
    savedPwDebugEnv = {};
    for (const key of PWDEBUG_ENV_KEYS) {
      const value = process.env[key];
      if (value !== undefined) {
        savedPwDebugEnv[key] = value;
        delete process.env[key];
      }
    }
  }
  pwDebugSuppressionDepth += 1;
  try {
    return await task();
  } finally {
    pwDebugSuppressionDepth -= 1;
    if (pwDebugSuppressionDepth === 0) {
      for (const key of PWDEBUG_ENV_KEYS) {
        const saved = savedPwDebugEnv[key];
        if (saved !== undefined) process.env[key] = saved;
        else delete process.env[key];
      }
      savedPwDebugEnv = {};
    }
  }
}

function explicitCoreEntry(packageRoot: string, deps: PlaywrightDeps): string {
  const manifest: unknown = JSON.parse(deps.readManifest(resolve(packageRoot, "package.json")));
  if (
    typeof manifest !== "object" ||
    manifest === null ||
    !("name" in manifest) ||
    manifest.name !== "playwright-core"
  ) {
    throw new Error("The package is not playwright-core");
  }
  return resolve(packageRoot, "index.js");
}

function locatePlaywrightCore(deps: PlaywrightDeps): string {
  const names =
    deps.platform === "win32" ? ["playwright-cli", "playwright-cli.cmd"] : ["playwright-cli"];
  for (const directory of deps.pathEnv?.split(delimiter) ?? []) {
    for (const name of names) {
      const candidate = resolve(directory, name);
      if (!deps.isExecutable(candidate)) continue;
      const realCli = deps.realpath(candidate);
      const cliEntry =
        deps.platform === "win32" && !realCli.endsWith(".js")
          ? deps.resolveFrom(realCli, "@playwright/cli/playwright-cli.js")
          : realCli;
      return deps.resolveFrom(cliEntry, "playwright-core");
    }
  }
  throw new Error("playwright-cli is not on PATH");
}

function hasFirefox(playwright: unknown): playwright is { firefox: Firefox } {
  if (typeof playwright !== "object" || playwright === null || !("firefox" in playwright))
    return false;
  const { firefox } = playwright;
  return (
    typeof firefox === "object" &&
    firefox !== null &&
    "launchServer" in firefox &&
    typeof firefox.launchServer === "function"
  );
}

function isExecutable(candidate: string): boolean {
  try {
    if (!statSync(candidate).isFile()) return false;
    accessSync(candidate, constants.X_OK);
    return true;
  } catch (error) {
    if (error instanceof Error && "code" in error) return false;
    throw error;
  }
}

const nodeDeps: PlaywrightDeps = {
  get pathEnv() {
    return process.env.PATH;
  },
  platform: process.platform,
  isExecutable,
  realpath: realpathSync,
  resolveFrom: (entry, specifier) => createRequire(entry).resolve(specifier),
  importFrom: (entryUrl) => import(entryUrl),
  readManifest: (manifestPath) => readFileSync(manifestPath, "utf8"),
};
