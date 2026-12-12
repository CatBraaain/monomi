import { spawnSync } from "node:child_process";
import { existsSync, mkdtempSync, rmdirSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vite-plus/test";
import { formatUsage } from "./usage.js";

const CLI_PATH = fileURLToPath(new URL("../dist/cli.js", import.meta.url));
function runCli(args: readonly string[], env = process.env, preload?: string) {
  const flags =
    preload === undefined
      ? []
      : ["--import", `data:text/javascript,${encodeURIComponent(preload)}`];
  return spawnSync(process.execPath, [...flags, CLI_PATH, ...args], { encoding: "utf8", env });
}

describe.skipIf(!existsSync(CLI_PATH))("stealthserp CLI (dist/cli.js)", () => {
  it.each`
    args                                              | stdout                 | stderr                                                                                     | exitCode | scenario
    ${["--help"]}                                     | ${formatUsage("full")} | ${""}                                                                                      | ${0}     | ${"--help only"}
    ${[]}                                             | ${""}                  | ${formatUsage("full")}                                                                     | ${1}     | ${"no arguments"}
    ${["foo"]}                                        | ${""}                  | ${formatUsage("full")}                                                                     | ${1}     | ${"unknown subcommand"}
    ${["search"]}                                     | ${""}                  | ${formatUsage("search")}                                                                   | ${1}     | ${"search without a query"}
    ${["search", ""]}                                 | ${""}                  | ${formatUsage("search")}                                                                   | ${1}     | ${"search with an empty query"}
    ${["search", "q", "--engine", "x"]}               | ${""}                  | ${formatUsage("search")}                                                                   | ${1}     | ${"search with an invalid engine"}
    ${["fetch"]}                                      | ${""}                  | ${formatUsage("fetch")}                                                                    | ${1}     | ${"fetch without a URL"}
    ${["fetch", "ftp://example.com/x"]}               | ${""}                  | ${"Fetch failed: expected an absolute http or https URL\n"}                                | ${1}     | ${"fetch with an invalid URL"}
    ${["serve", "--playwright-core", "/nonexistent"]} | ${""}                  | ${"playwright-core not found. Install playwright-cli or pass --playwright-core <path>.\n"} | ${1}     | ${"serve without playwright-core"}
    ${["serve", "restart"]}                           | ${""}                  | ${formatUsage("serve")}                                                                    | ${1}     | ${"serve with an unknown action"}
    ${["serve", "stop", "--playwright-core", "x"]}    | ${""}                  | ${formatUsage("serve")}                                                                    | ${1}     | ${"serve stop with --playwright-core"}
  `(
    "exits with $exitCode and prints the expected streams for $scenario",
    ({ args, stdout, stderr, exitCode }) => {
      const cliResult = runCli(args);

      expect({
        stdout: cliResult.stdout,
        stderr: cliResult.stderr,
        exitCode: cliResult.status,
      }).toStrictEqual({
        stdout,
        stderr,
        exitCode,
      });
    },
  );

  it("reports an unexpected command rejection as one flushed stderr line", () => {
    const preload = `
      import os from "node:os";
      import { syncBuiltinESMExports } from "node:module";
      os.homedir = () => { throw new Error("state path failed\\r\\nsecond line"); };
      syncBuiltinESMExports();
    `;
    const result = runCli(["serve", "stop"], process.env, preload);
    expect({ stdout: result.stdout, stderr: result.stderr, exitCode: result.status }).toEqual({
      stdout: "",
      stderr: "state path failed second line\n",
      exitCode: 1,
    });
  });

  it.each([
    { args: ["--help"], stdout: formatUsage("full"), stderr: "", exitCode: 0 },
    {
      args: ["fetch", "not a URL"],
      stdout: "",
      stderr: "Fetch failed: expected an absolute http or https URL\n",
      exitCode: 1,
    },
    {
      args: ["search", "query"],
      stdout: "",
      stderr: "Search failed: error: stopped before browser startup\n",
      exitCode: 1,
    },
  ])("runs $args without resolving trafilatura", ({ args, stdout, stderr, exitCode }) => {
    const preload = `
      import { registerHooks } from "node:module";
      registerHooks({
        resolve(specifier, context, nextResolve) {
          if (specifier === "trafilatura") throw new Error("trafilatura could not load");
          if (specifier === "camoufox") throw new Error("stopped before browser startup");
          return nextResolve(specifier, context);
        }
      });
    `;
    const result = runCli(args, process.env, preload);
    expect({ stdout: result.stdout, stderr: result.stderr, exitCode: result.status }).toEqual({
      stdout,
      stderr,
      exitCode,
    });
  });

  it("exits silently when serve stop has no state file", () => {
    const stateHome = mkdtempSync(join(tmpdir(), "stealthserp-cli-"));
    try {
      const result = runCli(["serve", "stop"], {
        ...process.env,
        XDG_STATE_HOME: stateHome,
        HOME: stateHome,
        LOCALAPPDATA: stateHome,
      });
      expect({ stdout: result.stdout, stderr: result.stderr, exitCode: result.status }).toEqual({
        stdout: "",
        stderr: "",
        exitCode: 0,
      });
    } finally {
      rmdirSync(stateHome);
    }
  });
});
