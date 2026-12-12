import { spawn } from "node:child_process";
import { randomUUID } from "node:crypto";
import { closeSync, mkdirSync, openSync, rmSync } from "node:fs";
import type { ServeArgs } from "../args.js";
import { cliEntry, listDescendants, type ProcessIdentity, processStartTime } from "./process.js";
import {
  FORCE_STOP_MS,
  GRACEFUL_STOP_MS,
  STARTUP_STOP_MESSAGE,
  stopProcesses,
  waitForExit,
} from "./runtime.js";
import {
  readMarkedStartupError,
  readStartupError,
  STARTUP_ID_ENV,
  startupErrorPath,
} from "./startup-error.js";
import type { StatePaths } from "./state.js";

interface ChildOutcome {
  readonly spawnError?: Error;
}

export function startBackground(args: ServeArgs, paths: StatePaths) {
  const childArgs = [cliEntry(), "serve", "--port", String(args.port)];
  if (args.playwrightCore !== undefined) childArgs.push("--playwright-core", args.playwrightCore);

  const attemptId = randomUUID();
  const errorPath = startupErrorPath(paths, attemptId);
  mkdirSync(paths.directory, { recursive: true, mode: 0o700 });
  const log = openSync(paths.logPath, "a", 0o600);
  try {
    const hasIpc = process.platform === "win32";
    const child = spawn(process.execPath, childArgs, {
      detached: true,
      env: { ...process.env, [STARTUP_ID_ENV]: attemptId },
      stdio: hasIpc ? ["ignore", "ignore", log, "ipc"] : ["ignore", "ignore", log],
      windowsHide: true,
    });
    let spawnError: Error | undefined;
    let outcome: ChildOutcome | undefined;
    child.on("error", (error) => {
      spawnError = error;
    });
    child.once("close", () => {
      outcome = { spawnError };
    });
    function isAlive(): boolean {
      return (
        child.pid !== undefined && !outcome && child.exitCode === null && child.signalCode === null
      );
    }
    return {
      pid: child.pid,
      get outcome() {
        return outcome;
      },
      detach() {
        if (child.connected) child.disconnect();
        child.unref();
      },
      async stop() {
        if (!isAlive() || child.pid === undefined) return;
        const pid = child.pid;
        const descendants = new Map<string, ProcessIdentity>();
        let inspectionError = recordDescendants(pid, descendants);

        if (child.connected) {
          child.send(STARTUP_STOP_MESSAGE);
        } else {
          child.kill("SIGTERM");
        }
        const exitedOnRequest = await waitForExit(isAlive, GRACEFUL_STOP_MS);
        if (!exitedOnRequest && isAlive()) {
          const forcedInspectionError = recordDescendants(pid, descendants);
          inspectionError ??= forcedInspectionError;
          child.kill("SIGKILL");
          if (!(await waitForExit(isAlive, FORCE_STOP_MS))) {
            child.unref();
            if (child.connected) child.disconnect();
            throw new Error(`Could not confirm that background process ${pid} exited.`);
          }
        }
        let stopError: unknown;
        try {
          await stopProcesses(
            [...descendants.values()].map(({ pid: descendantPid, startedAt }) => ({
              pid: descendantPid,
              name: "startup descendant",
              isAlive: (budgetMs) => processStartTime(descendantPid, budgetMs) === startedAt,
            })),
          );
        } catch (error) {
          stopError = error;
        }
        if (inspectionError) throw inspectionError;
        if (stopError !== undefined) throw stopError;
      },
      dispose() {
        if (errorPath === undefined) return;
        try {
          rmSync(errorPath, { force: true });
        } catch (error) {
          if (!(error instanceof Error && "code" in error)) throw error;
        }
      },
      async readError() {
        if (errorPath === undefined) return undefined;
        return readStartupError(errorPath) ?? readMarkedStartupError(paths.logPath, attemptId);
      },
    };
  } finally {
    closeSync(log);
  }
}

function recordDescendants(pid: number, recorded: Map<string, ProcessIdentity>): Error | undefined {
  try {
    for (const descendant of listDescendants(pid)) {
      recorded.set(`${descendant.pid}:${descendant.startedAt}`, descendant);
    }
    return undefined;
  } catch (cause) {
    return new Error(`Could not inspect descendants of background process ${pid}.`, { cause });
  }
}
