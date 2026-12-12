import { setTimeout as delay } from "node:timers/promises";
import type { ServeArgs } from "../args.js";
import { startBackground } from "../serve/background.js";
import { isServeProcess } from "../serve/process.js";
import {
  observeSignals,
  POLL_INTERVAL_MS,
  reportError,
  stopRecordedChildren,
} from "../serve/runtime.js";
import { readState, removeState, statePaths } from "../serve/state.js";

export async function runServeStart(args: ServeArgs): Promise<number> {
  const signals = observeSignals();
  const { port } = args;
  const paths = statePaths(port);
  try {
    const previous = readState(paths.statePath, port);
    if (previous !== undefined) {
      if (previous.state && isServeProcess(previous.state, port)) {
        return printReady(previous.state.wsEndpoint, paths.logPath);
      }
      if (previous.state) await stopRecordedChildren(previous.state);
      removeState(paths.statePath, previous.contents);
    }

    if (signals.exitCode !== undefined) return signals.exitCode;
    const child = startBackground(args, paths);
    let shouldStop = true;
    try {
      while (!signals.signal.aborted && !child.outcome) {
        const current = readState(paths.statePath, port)?.state;
        if (current && current.pid === child.pid) {
          child.detach();
          shouldStop = false;
          return printReady(current.wsEndpoint, paths.logPath);
        }
        await delay(POLL_INTERVAL_MS);
      }

      if (signals.exitCode !== undefined) return signals.exitCode;
      shouldStop = false;
      const lastError = child.outcome?.spawnError ?? (await child.readError());
      if (signals.exitCode !== undefined) return signals.exitCode;
      return reportError(lastError ?? "Background server exited before it was ready.");
    } finally {
      try {
        if (shouldStop) await child.stop();
      } finally {
        child.dispose();
      }
    }
  } catch (error) {
    const exitCode = reportError(error);
    return signals.exitCode ?? exitCode;
  } finally {
    signals.close();
  }
}

function printReady(endpoint: string, logPath: string): number {
  console.log(endpoint);
  console.error(`Log: ${logPath}`);
  return 0;
}
