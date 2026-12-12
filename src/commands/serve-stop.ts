import type { ServeStopArgs } from "../args.js";
import { isServeProcess, processStartTime, sendSignal } from "../serve/process.js";
import {
  FORCE_STOP_MS,
  GRACEFUL_STOP_MS,
  reportError,
  requestWindowsStop,
  stopRecordedChildren,
  waitForExit,
} from "../serve/runtime.js";
import { readState, removeState, type ServeState, statePaths } from "../serve/state.js";

export async function runServeStop({ port }: ServeStopArgs): Promise<number> {
  const { statePath } = statePaths(port);
  try {
    const recorded = readState(statePath, port);
    if (recorded === undefined) return 0;

    const { state } = recorded;
    if (state) {
      try {
        if (isServeProcess(state, port)) await stopServer(state, port, statePath);
      } finally {
        await stopRecordedChildren(state);
      }
    }
    removeState(statePath, recorded.contents);
    return 0;
  } catch (error) {
    return reportError(error);
  }
}

async function stopServer(state: ServeState, port: number, statePath: string): Promise<void> {
  if (process.platform === "win32") {
    requestWindowsStop(statePath, state);
  } else {
    sendSignal(state.pid, "SIGTERM");
  }

  function isAlive(budgetMs: number): boolean {
    return processStartTime(state.pid, budgetMs) === state.startedAt;
  }
  if (await waitForExit(isAlive, GRACEFUL_STOP_MS)) return;
  if (isServeProcess(state, port)) sendSignal(state.pid, "SIGKILL");
  if (!(await waitForExit(isAlive, FORCE_STOP_MS))) {
    throw new Error(`Could not confirm that server process ${state.pid} exited.`);
  }
}
