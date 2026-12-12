export type ExitSignal = "SIGINT" | "SIGTERM" | "SIGHUP";

export const SIGNAL_EXIT_CODES: Readonly<Record<ExitSignal, number>> = {
  SIGHUP: 129,
  SIGINT: 130,
  SIGTERM: 143,
};

export interface SignalDeps {
  addSignalListener(signal: ExitSignal, listener: () => void): void;
  exitProcess(exitCode: number): never;
}

/** Must return within a bounded time, even while a page operation is pending. */
export type SignalCleanup = () => Promise<void>;

export interface SignalGuard {
  register(cleanup: SignalCleanup): () => void;
}

export function createSignalGuard(deps: SignalDeps): SignalGuard {
  const cleanups = new Set<SignalCleanup>();
  let isTearingDown = false;

  function handleSignal(signal: ExitSignal): void {
    if (isTearingDown) {
      return;
    }
    isTearingDown = true;
    exitWhenAllSettle([...cleanups].map(invokeCleanup), () => {
      deps.exitProcess(SIGNAL_EXIT_CODES[signal]);
    });
  }

  for (const signal of Object.keys(SIGNAL_EXIT_CODES) as ExitSignal[]) {
    deps.addSignalListener(signal, () => handleSignal(signal));
  }

  return {
    register(cleanup) {
      cleanups.add(cleanup);
      return () => {
        cleanups.delete(cleanup);
      };
    },
  };
}

function invokeCleanup(cleanup: SignalCleanup): Promise<void> {
  try {
    return cleanup();
  } catch (error) {
    return Promise.reject(error);
  }
}

function exitWhenAllSettle(cleanupsDone: readonly Promise<void>[], onAllSettled: () => void): void {
  const pendingCleanups = new Set(cleanupsDone);
  if (pendingCleanups.size === 0) {
    onAllSettled();
    return;
  }
  for (const cleanupDone of pendingCleanups) {
    const settle = (): void => {
      pendingCleanups.delete(cleanupDone);
      if (pendingCleanups.size === 0) {
        onAllSettled();
      }
    };
    void cleanupDone.then(settle, settle);
  }
}
