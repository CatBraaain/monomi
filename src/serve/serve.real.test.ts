import { execFile, spawnSync } from "node:child_process";
import { randomUUID } from "node:crypto";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { promisify } from "node:util";
import { describe, expect, it } from "vite-plus/test";
import { processStartTime } from "./process.js";
import { checkAvailablePort } from "./runtime.js";
import { hasCode, readState, statePaths, wsEndpoint } from "./state.js";

const CLI_ENTRY = fileURLToPath(new URL("../../dist/cli.js", import.meta.url));
const PLAYWRIGHT_CLI = "playwright-cli";
const REAL_BROWSER_TEST_TIMEOUT_MS = 150_000;
const COMMAND_TIMEOUT_MS = 80_000;
const PORTS = [9391, 9392, 9393, 9394, 9395, 9396, 9397, 9398, 9399];
const runFile = promisify(execFile);
const runReal =
  process.env.STEALTHSERP_REAL_BROWSER === "1" && existsSync(CLI_ENTRY) && hasPlaywrightCli();

describe.skipIf(!runReal)("serve with the installed playwright-cli", () => {
  it(
    "connects and snapshots, then stops the server, browser and Xvfb",
    async () => {
      const port = await availablePort();
      const directory = mkdtempSync(join(tmpdir(), "stealthserp-serve-e2e-"));
      const stateHome = join(directory, "state");
      const env = { ...process.env, XDG_STATE_HOME: stateHome, LOCALAPPDATA: stateHome };
      const session = `stealthserp-serve-e2e-${randomUUID()}`;
      const paths = statePaths(port, process.platform, env, stateHome);
      const options = { cwd: directory, env, timeout: COMMAND_TIMEOUT_MS };

      function runServe(...args: string[]) {
        return runFile(
          process.execPath,
          [CLI_ENTRY, "serve", ...args, "--port", String(port)],
          options,
        );
      }

      function playwright(...args: string[]) {
        return runFile(PLAYWRIGHT_CLI, [`-s=${session}`, ...args], {
          ...options,
          shell: process.platform === "win32",
        });
      }

      if (process.platform === "darwin") Object.assign(env, { HOME: stateHome });
      try {
        const endpoint = wsEndpoint(port);
        const started = await runServe("start");
        expect(started.stdout).toBe(`${endpoint}\n`);
        expect(started.stderr).toBe(`Log: ${paths.logPath}\n`);
        const state = readState(paths.statePath, port)?.state;
        if (!state) throw new Error("The background server did not publish its state");
        const processes = [state.pid, state.browserPid];
        if (state.xvfbPid !== undefined) processes.push(state.xvfbPid);
        const startTimes = [state.startedAt, state.browserStartedAt];
        if (state.xvfbStartedAt !== undefined) startTimes.push(state.xvfbStartedAt);
        expect(processes.map((pid) => processStartTime(pid))).toEqual(startTimes);

        const configDir = join(directory, ".playwright");
        mkdirSync(configDir);
        writeFileSync(
          join(configDir, "cli.config.json"),
          JSON.stringify({
            browser: { browserName: "firefox", remoteEndpoint: endpoint },
          }),
        );
        await playwright("open", "https://example.com");
        const { stdout } = await playwright("snapshot");
        const snapshotPath = /\[Snapshot\]\(([^)]+)\)/.exec(stdout)?.[1];
        const snapshot = snapshotPath
          ? readFileSync(join(directory, snapshotPath), "utf8")
          : stdout;
        expect(snapshot).toContain("Example Domain");

        const stopped = await runServe("stop");
        expect(stopped).toEqual({ stdout: "", stderr: "" });
        expect(existsSync(paths.statePath)).toBe(false);
        expect(processes.map((pid) => processStartTime(pid))).toEqual(
          processes.map(() => undefined),
        );
      } finally {
        try {
          await runServe("stop");
        } finally {
          try {
            await playwright("close");
          } finally {
            rmSync(directory, { recursive: true, force: true });
          }
        }
      }
    },
    REAL_BROWSER_TEST_TIMEOUT_MS,
  );
});

async function availablePort(): Promise<number> {
  for (const port of PORTS) {
    try {
      await checkAvailablePort(port);
      return port;
    } catch (error) {
      if (!hasCode(error, "EADDRINUSE")) throw error;
    }
  }
  throw new Error("No test port is available in 9391–9399");
}

function hasPlaywrightCli(): boolean {
  const options = { timeout: 5_000, windowsHide: true };
  if (process.platform === "win32") {
    return spawnSync("where.exe", [PLAYWRIGHT_CLI], options).status === 0;
  }
  const probe = spawnSync(PLAYWRIGHT_CLI, ["--version"], options);
  return !hasCode(probe.error, "ENOENT");
}
