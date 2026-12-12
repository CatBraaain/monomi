import { afterEach, describe, expect, it, vi } from "vite-plus/test";
import { createSignalGuard } from "./signals.js";
import { createFakeSignals, type FakeSignals } from "./test-doubles.js";

describe("createSignalGuard", () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  it.each`
    signal       | exitCode | scenario
    ${"SIGINT"}  | ${130}   | ${"Ctrl-C"}
    ${"SIGHUP"}  | ${129}   | ${"a closed terminal"}
    ${"SIGTERM"} | ${143}   | ${"a termination request"}
  `(
    "exits with $exitCode after every cleanup has run when it receives $signal from $scenario",
    async ({ signal, exitCode }) => {
      const { signals, guard } = createGuardHarness();
      const teardownOrder: string[] = [];
      guard.register(async () => {
        await Promise.resolve();
        teardownOrder.push("browser");
      });
      guard.register(async () => {
        teardownOrder.push("Xvfb");
      });

      signals.send(signal);
      await waitForMicrotasks();

      expect({
        teardownOrder: teardownOrder.sort(),
        exitCodes: signals.exitCodes,
      }).toStrictEqual({
        teardownOrder: ["Xvfb", "browser"],
        exitCodes: [exitCode],
      });
    },
  );

  it("exits at once when there is nothing to clean up", async () => {
    const { signals } = createGuardHarness();

    signals.send("SIGINT");
    await waitForMicrotasks();

    expect(signals.exitCodes).toStrictEqual([130]);
  });

  it("waits for every cleanup to finish before it exits", async () => {
    vi.useFakeTimers();
    const { signals, guard } = createGuardHarness();
    let releaseBrowser = (): void => {};
    guard.register(
      () =>
        new Promise<void>((resolve) => {
          releaseBrowser = resolve;
        }),
    );

    signals.send("SIGINT");
    signals.send("SIGTERM");
    await vi.advanceTimersByTimeAsync(10_000);

    expect(signals.exitCodes).toStrictEqual([]);

    releaseBrowser();
    await waitForMicrotasks();

    expect(signals.exitCodes).toStrictEqual([130]);
  });

  it("exits the moment the teardown settles, before code that awaited the same teardown resumes", async () => {
    const order: string[] = [];
    const signals = createFakeSignals();
    signals.exitProcess = (exitCode) => {
      order.push(`exit ${exitCode}`);
      return undefined as never;
    };
    const guard = createSignalGuard(signals);
    let finishTeardown = (): void => {};
    const teardown = new Promise<void>((resolve) => {
      finishTeardown = resolve;
    });
    guard.register(() => teardown);

    signals.send("SIGINT");
    const ownerResumes = teardown.then(() => {
      order.push("owner resumed");
    });
    finishTeardown();
    await ownerResumes;
    await waitForMicrotasks();

    expect(order).toStrictEqual(["exit 130", "owner resumed"]);
  });

  it("does not run a cleanup that the owner unregistered", async () => {
    const { signals, guard } = createGuardHarness();
    let cleanupCalls = 0;
    const unregister = guard.register(async () => {
      cleanupCalls += 1;
    });

    unregister();
    signals.send("SIGTERM");
    await waitForMicrotasks();

    expect({ cleanupCalls, exitCodes: signals.exitCodes }).toStrictEqual({
      cleanupCalls: 0,
      exitCodes: [143],
    });
  });

  it("listens for SIGINT, SIGTERM and SIGHUP", () => {
    const { signals } = createGuardHarness();

    expect([...signals.listeners.keys()].sort()).toStrictEqual(["SIGHUP", "SIGINT", "SIGTERM"]);
  });
});

function createGuardHarness(): {
  signals: FakeSignals;
  guard: ReturnType<typeof createSignalGuard>;
} {
  const signals = createFakeSignals();
  return { signals, guard: createSignalGuard(signals) };
}

function waitForMicrotasks(): Promise<void> {
  return new Promise((resolve) => {
    process.nextTick(resolve);
  });
}
