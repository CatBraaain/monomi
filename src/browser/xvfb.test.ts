import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";
import {
  createFakeDeps,
  type FakeDeps,
  lastSpawned,
  lockFilePath,
  makeXvfbReady,
} from "./test-doubles.js";
import { decideDisplayMode, startXvfb, type VirtualDisplay } from "./xvfb.js";

const XVFB_PATH = "/usr/bin/Xvfb";
const SETPRIV_PATH = "/usr/bin/setpriv";
const FIRST_DISPLAY_NUMBER = 100;

describe("decideDisplayMode", () => {
  it("runs headed on a virtual display when Linux has Xvfb", () => {
    const decision = decideDisplayMode({
      platform: "linux",
      findExecutable: (name) => (name === "Xvfb" ? XVFB_PATH : undefined),
    });

    expect(decision).toStrictEqual({ mode: "virtual", xvfbPath: XVFB_PATH });
  });

  it("runs headless on Linux without Xvfb", () => {
    const decision = decideDisplayMode({
      platform: "linux",
      findExecutable: () => undefined,
    });

    expect(decision).toStrictEqual({ mode: "headless" });
  });

  it.each`
    platform    | scenario
    ${"darwin"} | ${"macOS"}
    ${"win32"}  | ${"Windows"}
  `("runs headless on $scenario even when Xvfb is on PATH", ({ platform }) => {
    const decision = decideDisplayMode({
      platform,
      findExecutable: () => XVFB_PATH,
    });

    expect(decision).toStrictEqual({ mode: "headless" });
  });
});

describe("startXvfb", () => {
  let deps: FakeDeps;

  beforeEach(() => {
    vi.useFakeTimers();
    deps = createFakeDeps();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it("spawns Xvfb on an explicit display number, wrapped by setpriv so it dies with this process", async () => {
    deps.env.HOME = "/home/user";

    const display = await startUntilReady();

    expect(deps.spawnCalls).toStrictEqual([
      {
        command: SETPRIV_PATH,
        args: [
          "--pdeathsig",
          "TERM",
          XVFB_PATH,
          ":100",
          "-screen",
          "0",
          "1920x1080x24",
          "-ac",
          "-nolisten",
          "tcp",
          "-extension",
          "RENDER",
          "+extension",
          "GLX",
          "-extension",
          "COMPOSITE",
          "-extension",
          "XVideo",
          "-extension",
          "XVideo-MotionCompensation",
          "-extension",
          "XINERAMA",
          "-fp",
          "built-ins",
          "-nocursor",
          "-br",
        ],
        env: {
          HOME: "/home/user",
          __GLX_VENDOR_LIBRARY_NAME: "mesa",
          LIBGL_ALWAYS_SOFTWARE: "1",
        },
      },
    ]);
    expect(display).toStrictEqual({
      displayName: ":100",
      displayNumber: 100,
      pid: deps.spawned[0]?.pid,
      stop: expect.any(Function),
    });
  });

  it("spawns Xvfb directly when setpriv is not available", async () => {
    deps.findExecutable = (name) => (name === "Xvfb" ? XVFB_PATH : undefined);

    await startUntilReady();

    expect(deps.spawnCalls[0]?.command).toBe(XVFB_PATH);
    expect(deps.spawnCalls[0]?.args.slice(0, 2)).toStrictEqual([":100", "-screen"]);
  });

  it("skips display numbers that already have a lock file", async () => {
    deps.files.set(lockFilePath(100), lockOf(7));
    deps.files.set(lockFilePath(101), lockOf(8));

    const display = await startUntilReady(102);

    expect(display.displayName).toBe(":102");
    expect(deps.spawned).toHaveLength(1);
  });

  it("keeps scanning when more display numbers than the retry limit are taken", async () => {
    for (let displayNumber = 100; displayNumber < 120; displayNumber += 1) {
      deps.files.set(lockFilePath(displayNumber), lockOf(999999));
    }

    const display = await startUntilReady(120);

    expect(display.displayName).toBe(":120");
    expect(deps.spawned).toHaveLength(1);
  });

  it("fails without spawning Xvfb when every display number has a lock file", async () => {
    for (let displayNumber = 20; displayNumber <= 255; displayNumber += 1) {
      deps.files.set(lockFilePath(displayNumber), lockOf(999999));
    }

    await expect(startXvfb(XVFB_PATH, deps)).rejects.toThrow(
      "Failed to start Xvfb: no free display number between 20 and 255",
    );
    expect(deps.spawned).toStrictEqual([]);
  });

  it("waits until its own Xvfb owns the lock file", async () => {
    const starting = startXvfb(XVFB_PATH, deps);
    const child = lastSpawned(deps);
    deps.files.set(lockFilePath(FIRST_DISPLAY_NUMBER), lockOf(4242));
    deps.answeringSocketPaths.add("/tmp/.X11-unix/X100");

    await vi.advanceTimersByTimeAsync(1_000);

    expect(deps.probedSocketPaths).toStrictEqual([]);
    expect(isPending(starting)).toBe(true);

    makeXvfbReady(deps, child, FIRST_DISPLAY_NUMBER);
    await vi.advanceTimersByTimeAsync(20);

    await expect(starting).resolves.toMatchObject({ displayName: ":100" });
  });

  it("waits until the display accepts connections", async () => {
    const starting = startXvfb(XVFB_PATH, deps);
    makeXvfbReady(deps, lastSpawned(deps), FIRST_DISPLAY_NUMBER);
    deps.answeringSocketPaths.clear();

    await vi.advanceTimersByTimeAsync(1_000);

    expect(isPending(starting)).toBe(true);

    deps.answeringSocketPaths.add("/tmp/.X11-unix/X100");
    await vi.advanceTimersByTimeAsync(20);

    await expect(starting).resolves.toMatchObject({ displayName: ":100" });
  });

  it("probes the abstract socket when the display has no file socket", async () => {
    const starting = startXvfb(XVFB_PATH, deps);
    const child = lastSpawned(deps);
    deps.files.set(lockFilePath(FIRST_DISPLAY_NUMBER), lockOf(child.pid));

    await vi.advanceTimersByTimeAsync(20);

    expect(deps.probedSocketPaths).toStrictEqual([
      "/tmp/.X11-unix/X100",
      "\0/tmp/.X11-unix/X100",
      "/tmp/.X11-unix/X100",
      "\0/tmp/.X11-unix/X100",
    ]);
    expect(isPending(starting)).toBe(true);

    deps.answeringSocketPaths.add("\0/tmp/.X11-unix/X100");
    await vi.advanceTimersByTimeAsync(20);

    await expect(starting).resolves.toMatchObject({ displayName: ":100" });
  });

  it("retries with the next display number when Xvfb exits before it is ready", async () => {
    const starting = startXvfb(XVFB_PATH, deps);
    const firstChild = lastSpawned(deps);
    firstChild.writeStderr(
      "(EE) Server is already active for display 100\n(EE) Fatal server error:\n(EE) Cannot establish any listening sockets - Make sure an X server isn't already running(EE) \n",
    );
    firstChild.exit(1, null);

    await vi.advanceTimersByTimeAsync(10);

    expect(deps.spawned).toHaveLength(2);

    makeXvfbReady(deps, lastSpawned(deps), 101);
    await vi.advanceTimersByTimeAsync(20);

    await expect(starting).resolves.toMatchObject({ displayName: ":101" });
  });

  it("fails with the last Xvfb error line when Xvfb keeps exiting", async () => {
    const starting = startXvfb(XVFB_PATH, deps);
    const rejection = expect(starting).rejects.toThrow(
      "Failed to start Xvfb on display :109 (exit code 1): (EE) Cannot establish any listening sockets",
    );

    for (let attempt = 0; attempt < 10; attempt += 1) {
      const child = lastSpawned(deps);
      child.writeStderr(`attempt ${attempt}\n(EE) Cannot establish any listening sockets\n`);
      child.exit(1, null);
      await vi.advanceTimersByTimeAsync(10);
    }

    await rejection;

    expect(deps.spawned).toHaveLength(10);
  });

  it("kills Xvfb and fails when the display does not accept connections within the start timeout", async () => {
    const starting = startXvfb(XVFB_PATH, deps);
    const child = lastSpawned(deps);
    child.ignoreSigterm = true;
    deps.files.set(`/tmp/.X${FIRST_DISPLAY_NUMBER}-lock`, `${String(child.pid).padStart(10)}\n`);
    const rejection = expect(starting).rejects.toThrow(
      "Failed to start Xvfb on display :100: it did not accept connections within 5 seconds",
    );

    await vi.advanceTimersByTimeAsync(4_999);

    expect(child.killSignals).toStrictEqual([]);

    await vi.advanceTimersByTimeAsync(4_020);
    await rejection;

    expect(child.killSignals).toStrictEqual(["SIGTERM", "SIGKILL"]);
    expect(deps.files.has(lockFilePath(FIRST_DISPLAY_NUMBER))).toBe(false);
  });

  describe("stop", () => {
    it("sends SIGTERM and returns once Xvfb has exited", async () => {
      const display = await startUntilReady();

      await display.stop();

      expect(lastSpawned(deps).killSignals).toStrictEqual(["SIGTERM"]);
      expect(deps.files.has(lockFilePath(FIRST_DISPLAY_NUMBER))).toBe(false);
      expect(deps.fakeStderr.chunks).toStrictEqual([]);
    });

    it("escalates to SIGKILL and removes its own leftover lock file when Xvfb ignores SIGTERM", async () => {
      const display = await startUntilReady();
      lastSpawned(deps).ignoreSigterm = true;

      const stopping = display.stop();
      await vi.advanceTimersByTimeAsync(3_020);
      await stopping;

      expect(lastSpawned(deps).killSignals).toStrictEqual(["SIGTERM", "SIGKILL"]);
      expect(deps.files.has(lockFilePath(FIRST_DISPLAY_NUMBER))).toBe(false);
    });

    it("reports a failed SIGKILL without removing the live process's lock", async () => {
      const display = await startUntilReady();
      const child = lastSpawned(deps);
      child.kill = (signal) => {
        child.killSignals.push(signal);
      };

      const stopping = display.stop();
      await vi.advanceTimersByTimeAsync(4_020);
      await expect(stopping).resolves.toBeUndefined();

      expect(child.killSignals).toStrictEqual(["SIGTERM", "SIGKILL"]);
      expect(deps.files.has(lockFilePath(FIRST_DISPLAY_NUMBER))).toBe(true);
      expect(deps.fakeStderr.chunks).toStrictEqual([
        "stealthserp: failed to stop Xvfb on display :100: Xvfb did not exit after SIGKILL\n",
      ]);
    });

    it("leaves a lock file that another process owns", async () => {
      const display = await startUntilReady();
      deps.files.set(lockFilePath(FIRST_DISPLAY_NUMBER), `${String(4242).padStart(10)}\n`);

      await display.stop();

      expect(deps.files.get(lockFilePath(FIRST_DISPLAY_NUMBER))).toBe(
        `${String(4242).padStart(10)}\n`,
      );
    });

    it("signals Xvfb only once when called repeatedly", async () => {
      const display = await startUntilReady();

      await Promise.all([display.stop(), display.stop()]);
      await display.stop();

      expect(lastSpawned(deps).killSignals).toStrictEqual(["SIGTERM"]);
    });

    it("reports an unexpected Xvfb exit on stderr", async () => {
      await startUntilReady();
      const child = lastSpawned(deps);
      child.writeStderr("(EE) Fatal server error:\n(EE) Caught signal 11 (Segmentation fault)\n");

      child.exit(1, null);

      expect(deps.fakeStderr.chunks).toStrictEqual([
        "stealthserp: Xvfb on display :100 exited unexpectedly (exit code 1). Last Xvfb output: (EE) Caught signal 11 (Segmentation fault)\n",
      ]);
    });
  });

  async function startUntilReady(displayNumber = FIRST_DISPLAY_NUMBER): Promise<VirtualDisplay> {
    const starting = startXvfb(XVFB_PATH, deps);
    makeXvfbReady(deps, lastSpawned(deps), displayNumber);
    await vi.advanceTimersByTimeAsync(20);
    return starting;
  }
});

function lockOf(pid: number): string {
  return `${String(pid).padStart(10)}\n`;
}

function isPending(promise: Promise<unknown>): boolean {
  const state = { pending: true };
  void promise.then(
    () => {
      state.pending = false;
    },
    () => {
      state.pending = false;
    },
  );
  return state.pending;
}
