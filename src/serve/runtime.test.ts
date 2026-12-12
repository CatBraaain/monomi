import { describe, expect, it } from "vite-plus/test";
import { waitForExit } from "./runtime.js";

describe("waiting for process exit", () => {
  it("returns immediately once the process is no longer alive", async () => {
    const clock = makeClock();

    await expect(waitForExit(() => clock.now() < 200, 10_000, clock)).resolves.toBe(true);
    expect(clock.now()).toBe(200);
  });

  it("stops waiting at the deadline even when the port's server is still alive", async () => {
    const clock = makeClock();

    const observedBudgets: number[] = [];
    await expect(
      waitForExit(
        (budgetMs) => {
          observedBudgets.push(budgetMs);
          return true;
        },
        10_037,
        clock,
      ),
    ).resolves.toBe(false);
    expect(clock.now()).toBe(10_037);
    expect(observedBudgets.at(-1)).toBe(37);
  });

  it("does not retry an inspection that consumes the remaining budget", async () => {
    const clock = makeClock();
    const inspectedBudgets: number[] = [];
    await expect(
      waitForExit(
        (budgetMs) => {
          inspectedBudgets.push(budgetMs);
          clock.advance(budgetMs);
          throw Object.assign(new Error("timed out"), { code: "ETIMEDOUT" });
        },
        2_000,
        clock,
      ),
    ).resolves.toBe(false);
    expect(inspectedBudgets).toEqual([2_000]);
  });
});

function makeClock() {
  let elapsedMs = 0;
  return {
    now: () => elapsedMs,
    advance: (milliseconds: number) => {
      elapsedMs += milliseconds;
    },
    delay: (waitMs: number) => {
      elapsedMs += waitMs;
      return Promise.resolve();
    },
  };
}
