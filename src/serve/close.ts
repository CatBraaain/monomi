import { setTimeout as delay } from "node:timers/promises";
import type { BrowserServer } from "playwright-core";

export type CloseServerResult =
  | { readonly closed: true }
  | { readonly closed: false; readonly error: unknown };

export interface CloseServerTimeouts {
  readonly closeMs?: number;
  readonly killMs?: number;
}

export function observeServerClose(server: BrowserServer): Promise<"closed"> {
  return new Promise((resolve) => {
    server.once("close", () => resolve("closed"));
    const browser = server.process();
    if (browser.exitCode !== null || browser.signalCode !== null) resolve("closed");
  });
}

export async function closeServer(
  server: BrowserServer,
  timeouts: CloseServerTimeouts = {},
): Promise<CloseServerResult> {
  const closeMs = timeouts.closeMs ?? SERVER_CLOSE_TIMEOUT_MS;
  const killMs = timeouts.killMs ?? SERVER_KILL_TIMEOUT_MS;
  const closeResult = await settleWithTimeout(
    () => server.close(),
    closeMs,
    `Playwright server did not close within ${closeMs}ms.`,
  );
  if (closeResult.closed) return closeResult;

  return settleWithTimeout(
    () => server.kill(),
    killMs,
    `Playwright server did not exit after kill within ${killMs}ms.`,
  );
}

async function settleWithTimeout(
  action: () => Promise<void>,
  timeoutMs: number,
  timeoutMessage: string,
): Promise<CloseServerResult> {
  const timeout = new AbortController();
  try {
    const running = Promise.resolve()
      .then(action)
      .then(
        (): CloseServerResult => ({ closed: true }),
        (error: unknown): CloseServerResult => ({ closed: false, error }),
      );
    return await Promise.race([
      running,
      delay(
        timeoutMs,
        { closed: false, error: new Error(timeoutMessage) } satisfies CloseServerResult,
        { signal: timeout.signal },
      ),
    ]);
  } finally {
    timeout.abort();
  }
}

const SERVER_CLOSE_TIMEOUT_MS = 5_000;
const SERVER_KILL_TIMEOUT_MS = 2_000;
