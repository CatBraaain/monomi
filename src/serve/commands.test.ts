import { EventEmitter } from "node:events";
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import type { BrowserServer } from "playwright-core";
import { afterEach, beforeEach, describe, expect, it, type MockInstance, vi } from "vite-plus/test";
import { prepareLaunch } from "../browser/launch.js";
import { runServeStart } from "../commands/serve-start.js";
import { runServeStop } from "../commands/serve-stop.js";
import { runServe } from "../commands/serve.js";
import { startBackground } from "./background.js";
import { loadFirefox } from "./playwright.js";
import {
  inspectProcess,
  isServeProcess,
  isXvfbProcess,
  processStartTime,
  sendSignal,
} from "./process.js";
import { checkAvailablePort, requestWindowsStop, waitForExit } from "./runtime.js";
import { STARTUP_ID_ENV } from "./startup-error.js";
import * as stateFiles from "./state.js";
import { readState, type ServeState, statePaths, writeState } from "./state.js";

vi.mock("../browser/launch.js", () => ({ LAUNCH_TIMEOUT_MS: 60_000, prepareLaunch: vi.fn() }));
vi.mock("./background.js", () => ({ startBackground: vi.fn() }));
vi.mock(import("./playwright.js"), async (original) => ({
  ...(await original()),
  loadFirefox: vi.fn(),
}));
vi.mock("./process.js", () => ({
  inspectProcess: vi.fn(),
  isServeProcess: vi.fn(),
  isXvfbProcess: vi.fn(),
  processStartTime: vi.fn(),
  sendSignal: vi.fn(),
}));
vi.mock(import("./runtime.js"), async (original) => ({
  ...(await original()),
  checkAvailablePort: vi.fn(),
  waitForExit: vi.fn(),
  requestWindowsStop: vi.fn(),
}));

const PORT = 9391;
const SERVER_PID = 123;
const XVFB_PID = 456;
const BROWSER_PID = 789;
const ENDPOINT = "ws://127.0.0.1:9391/camoufox";
const STATE: ServeState = {
  pid: SERVER_PID,
  wsEndpoint: ENDPOINT,
  startedAt: "recorded-start",
  argv: ["node", "/app/stealthserp/dist/cli.js", "serve", "--port", "9391"],
  commandLine: "node /app/stealthserp/dist/cli.js serve --port 9391",
  browserPid: BROWSER_PID,
  browserStartedAt: "camoufox-start",
};
const STATE_WITH_XVFB = { ...STATE, xvfbPid: XVFB_PID, xvfbStartedAt: "xvfb-start" };
const ARGS = { port: PORT, playwrightCore: undefined };
const testRunnerArgv = process.argv;

let root: string;
let paths: ReturnType<typeof statePaths>;
let stdout: MockInstance<typeof console.log>;
let stderr: MockInstance<typeof console.error>;

beforeEach(() => {
  vi.resetAllMocks();
  process.argv = [...STATE.argv];
  root = mkdtempSync(join(tmpdir(), "stealthserp-commands-"));
  vi.stubEnv("XDG_STATE_HOME", root);
  vi.stubEnv("LOCALAPPDATA", root);
  vi.stubEnv("HOME", root);
  paths = statePaths(PORT);
  stdout = vi.spyOn(console, "log").mockImplementation(() => {});
  stderr = vi.spyOn(console, "error").mockImplementation(() => {});
});

afterEach(() => {
  vi.restoreAllMocks();
  process.argv = testRunnerArgv;
  vi.unstubAllEnvs();
  rmSync(root, { recursive: true, force: true });
});

describe("serve", () => {
  it("publishes its endpoint and closes the browser, Xvfb and state on SIGTERM", async () => {
    const { close, stopDisplay, launchServer, launchOptions } = mockForeground();
    const result = runServe(ARGS);
    await vi.waitFor(() => expect(stdout).toHaveBeenCalledWith(ENDPOINT));

    expect(launchServer).toHaveBeenCalledWith({
      ...launchOptions,
      host: "127.0.0.1",
      port: PORT,
      wsPath: "/camoufox",
    });
    expect(readState(paths.statePath, PORT)?.state).toEqual({
      pid: process.pid,
      wsEndpoint: ENDPOINT,
      startedAt: "101",
      argv: process.platform === "linux" ? process.argv : [process.argv0, ...process.argv.slice(1)],
      commandLine: "entry serve",
      browserPid: BROWSER_PID,
      browserStartedAt: "103",
      xvfbPid: XVFB_PID,
      xvfbStartedAt: "102",
    });
    process.emit("SIGTERM", "SIGTERM");

    await expect(result).resolves.toBe(0);
    expect(close).toHaveBeenCalledOnce();
    expect(stopDisplay).toHaveBeenCalledOnce();
    expect(readState(paths.statePath, PORT)).toBeUndefined();
    expect(stderr).not.toHaveBeenCalled();
  });

  it.each(["Camoufox", "Xvfb"] as const)(
    "keeps state and warns without changing the signal exit when %s is still alive",
    async (resource) => {
      const { close, stopDisplay } = mockForeground();
      if (resource === "Camoufox") close.mockResolvedValue(undefined);
      else stopDisplay.mockResolvedValue(undefined);
      const result = runServe(ARGS);
      await vi.waitFor(() => expect(stdout).toHaveBeenCalledWith(ENDPOINT));

      process.emit("SIGTERM", "SIGTERM");

      await expect(result).resolves.toBe(0);
      expect(readState(paths.statePath, PORT)?.state).toBeDefined();
      expect(stdout).toHaveBeenCalledExactlyOnceWith(ENDPOINT);
      expect(stderr).toHaveBeenCalledOnce();
      expect(stderr.mock.calls[0]?.[0]).toContain(resource);
    },
  );

  it("keeps state and warns without changing the signal exit when shutdown cannot be verified", async () => {
    const { close } = mockForeground();
    close.mockImplementationOnce(async () => {
      vi.mocked(processStartTime).mockImplementation(() => {
        throw new Error("inspection failed");
      });
    });
    const result = runServe(ARGS);
    await vi.waitFor(() => expect(stdout).toHaveBeenCalledWith(ENDPOINT));

    process.emit("SIGTERM", "SIGTERM");

    await expect(result).resolves.toBe(0);
    expect(readState(paths.statePath, PORT)?.state).toBeDefined();
    expect(stderr).toHaveBeenCalledOnce();
    expect(stderr.mock.calls[0]?.[0]).toContain("inspection failed");
  });

  it("preserves the signal exit and warns when forced browser kill rejects", async () => {
    const { close, kill } = mockForeground();
    close.mockRejectedValueOnce(new Error("close failed"));
    kill.mockRejectedValueOnce(new Error("kill refused"));
    const result = runServe(ARGS);
    await vi.waitFor(() => expect(stdout).toHaveBeenCalledWith(ENDPOINT));

    process.emit("SIGTERM", "SIGTERM");

    await expect(result).resolves.toBe(0);
    expect(kill).toHaveBeenCalledOnce();
    expect(readState(paths.statePath, PORT)?.state).toBeDefined();
    expect(stderr).toHaveBeenCalledOnce();
    expect(stderr.mock.calls[0]?.[0]).toContain("kill refused");
  });

  it("reports an unexpected browser close without relaunching", async () => {
    const { server, launchServer, stopDisplay } = mockForeground();
    const result = runServe(ARGS);
    await vi.waitFor(() => expect(stdout).toHaveBeenCalledWith(ENDPOINT));

    server.emit("close");

    await expect(result).resolves.toBe(1);
    expect(stderr).toHaveBeenCalledExactlyOnceWith("Camoufox browser exited unexpectedly.");
    expect(launchServer).toHaveBeenCalledOnce();
    expect(stopDisplay).toHaveBeenCalledOnce();
    expect(readState(paths.statePath, PORT)).toBeUndefined();
  });

  it("warns and keeps the original error when cleanup cannot confirm shutdown after unexpected browser close", async () => {
    const { server, close, kill, stopDisplay } = mockForeground();
    close.mockRejectedValueOnce(new Error("close failed"));
    kill.mockRejectedValueOnce(new Error("kill refused"));
    stopDisplay.mockResolvedValue(undefined);
    const result = runServe(ARGS);
    await vi.waitFor(() => expect(stdout).toHaveBeenCalledWith(ENDPOINT));

    server.emit("close");

    await expect(result).resolves.toBe(1);
    expect(readState(paths.statePath, PORT)?.state).toBeDefined();
    const messages = stderr.mock.calls.map(([message]) => String(message));
    expect(messages).toContain("Camoufox browser exited unexpectedly.");
    expect(messages.some((message) => message.includes("kill refused"))).toBe(true);
    expect(messages.some((message) => message.includes("Xvfb"))).toBe(true);
  });

  it("closes the browser and Xvfb without publishing an endpoint when state cannot be written", async () => {
    const { close, stopDisplay } = mockForeground();
    mkdirSync(paths.statePath, { recursive: true });

    await expect(runServe(ARGS)).resolves.toBe(1);
    expect(close).toHaveBeenCalledOnce();
    expect(stopDisplay).toHaveBeenCalledOnce();
    expect(stdout).not.toHaveBeenCalled();
    expect(stderr).toHaveBeenCalledOnce();
  });

  it("warns on startup cleanup failure without replacing the startup error", async () => {
    const { close } = mockForeground();
    close.mockResolvedValue(undefined);
    mkdirSync(paths.statePath, { recursive: true });

    await expect(runServe(ARGS)).resolves.toBe(1);
    expect(stdout).not.toHaveBeenCalled();
    const messages = stderr.mock.calls.map(([message]) => String(message));
    expect(messages).toHaveLength(2);
    expect(messages[0]).toContain("Camoufox");
    expect(messages[1]).not.toContain("Camoufox");
  });

  it("does not start the browser or Xvfb when the port is already bound", async () => {
    mockForeground();
    vi.mocked(checkAvailablePort).mockRejectedValueOnce(
      Object.assign(new Error("listen failed"), { code: "EADDRINUSE" }),
    );

    await expect(runServe(ARGS)).resolves.toBe(1);
    expect(prepareLaunch).not.toHaveBeenCalled();
    expect(stdout).not.toHaveBeenCalled();
    expect(stderr).toHaveBeenCalledExactlyOnceWith(
      "Port 9391 is already in use. Use --port to choose another port.",
    );
  });

  it("writes the same normalized startup error to this attempt's file and stderr", async () => {
    const attemptId = "b6b0f2a5-337c-4b9c-9d24-e8e37b0eaa0d";
    vi.stubEnv(STARTUP_ID_ENV, attemptId);
    mkdirSync(paths.directory, { recursive: true });
    vi.mocked(loadFirefox).mockRejectedValueOnce(new Error("starting\nfailed"));

    await expect(runServe(ARGS)).resolves.toBe(1);
    expect(stderr).toHaveBeenCalledExactlyOnceWith("starting failed");
    expect(readFileSync(join(paths.directory, `${attemptId}.error`), "utf8")).toBe(
      "starting failed\n",
    );
  });

  it("marks the startup error on stderr with the attempt ID when the error file cannot be written", async () => {
    const attemptId = "b6b0f2a5-337c-4b9c-9d24-e8e37b0eaa0d";
    vi.stubEnv(STARTUP_ID_ENV, attemptId);
    mkdirSync(join(paths.directory, `${attemptId}.error`), { recursive: true });
    vi.mocked(loadFirefox).mockRejectedValueOnce(new Error("starting\nfailed"));

    await expect(runServe(ARGS)).resolves.toBe(1);
    expect(stderr).toHaveBeenCalledOnce();
    const line = String(stderr.mock.calls[0]?.[0]);
    expect(line).toContain(attemptId);
    expect(line).toContain("starting failed");
  });

  it("prints a plain error line without a startup marker when run directly in the foreground", async () => {
    delete process.env[STARTUP_ID_ENV];
    vi.mocked(loadFirefox).mockRejectedValueOnce(new Error("starting\nfailed"));

    await expect(runServe(ARGS)).resolves.toBe(1);
    expect(stderr).toHaveBeenCalledExactlyOnceWith("starting failed");
  });

  it("hides PWDEBUG during launchServer and restores it afterwards", async () => {
    vi.stubEnv("PWDEBUG", "1");
    const { server, launchServer } = mockForeground();
    let observedPwDebug: string | undefined = "not-checked";
    launchServer.mockImplementationOnce(async () => {
      observedPwDebug = process.env.PWDEBUG;
      return server as unknown as BrowserServer;
    });

    const result = runServe(ARGS);
    await vi.waitFor(() => expect(stdout).toHaveBeenCalledWith(ENDPOINT));
    expect(observedPwDebug).toBeUndefined();
    expect(process.env.PWDEBUG).toBe("1");

    process.emit("SIGTERM", "SIGTERM");
    await expect(result).resolves.toBe(0);
  });

  it("enforces the remaining launch budget if launchServer never resolves", async () => {
    const { launchServer, stopDisplay } = mockForeground(10);
    launchServer.mockImplementationOnce(() => new Promise(() => {}));

    await expect(runServe(ARGS)).resolves.toBe(1);
    expect(stopDisplay).toHaveBeenCalledOnce();
    expect(stdout).not.toHaveBeenCalled();
    expect(stderr).toHaveBeenCalledExactlyOnceWith("Browser launch timed out after 60 seconds");
  });

  it.each(["SIGINT", "SIGTERM", "SIGHUP"] as const)(
    "aborts preparation and exits with code 0 after cleanup on %s",
    async (signal) => {
      const { launchServer } = mockForeground();
      let finishCleanup: (() => void) | undefined;
      vi.mocked(prepareLaunch).mockImplementationOnce(
        (_deps, abort) =>
          new Promise((_resolve, reject) => {
            abort?.addEventListener(
              "abort",
              () => {
                finishCleanup = () => reject(abort.reason);
              },
              { once: true },
            );
          }),
      );
      const result = runServe(ARGS);
      await vi.waitFor(() => expect(prepareLaunch).toHaveBeenCalledOnce());

      process.emit(signal, signal);

      expect(finishCleanup).toBeDefined();
      expect(launchServer).not.toHaveBeenCalled();
      expect(stdout).not.toHaveBeenCalled();
      finishCleanup?.();
      await expect(result).resolves.toBe(0);
      expect(stderr).not.toHaveBeenCalled();
      expect(readState(paths.statePath, PORT)).toBeUndefined();
    },
  );

  it("waits for a pending launchServer to settle and closes the launched browser before exiting on SIGTERM", async () => {
    const { server, close, stopDisplay, launchServer, live } = mockForeground(500);
    let resolveLaunch: ((value: BrowserServer) => void) | undefined;
    let notifyLaunched: (() => void) | undefined;
    const launched = new Promise<void>((resolve) => {
      notifyLaunched = resolve;
    });
    launchServer.mockImplementationOnce(() => {
      notifyLaunched?.();
      return new Promise<BrowserServer>((resolve) => {
        resolveLaunch = resolve;
      });
    });
    let finishClose: (() => void) | undefined;
    close.mockImplementationOnce(
      () =>
        new Promise<void>((resolve) => {
          finishClose = () => {
            live.delete(BROWSER_PID);
            resolve();
          };
        }),
    );

    let finished = false;
    const result = runServe(ARGS).then((code) => {
      finished = true;
      return code;
    });
    await launched;

    process.emit("SIGTERM", "SIGTERM");
    await Promise.resolve();
    expect(finished).toBe(false);
    expect(stopDisplay).not.toHaveBeenCalled();

    resolveLaunch?.(server as unknown as BrowserServer);
    await vi.waitFor(() => expect(close).toHaveBeenCalledOnce());
    expect(finished).toBe(false);

    finishClose?.();
    await expect(result).resolves.toBe(0);
    expect(stopDisplay).toHaveBeenCalledOnce();
    expect(stdout).not.toHaveBeenCalled();
    expect(stderr).not.toHaveBeenCalled();
  });

  it("warns and stops Xvfb when launchServer does not settle within the remaining budget after SIGTERM", async () => {
    const { launchServer, stopDisplay } = mockForeground(50);
    let notifyLaunched: (() => void) | undefined;
    const launched = new Promise<void>((resolve) => {
      notifyLaunched = resolve;
    });
    launchServer.mockImplementationOnce(() => {
      notifyLaunched?.();
      return new Promise(() => {});
    });
    const result = runServe(ARGS);
    await launched;

    process.emit("SIGTERM", "SIGTERM");

    await expect(result).resolves.toBe(0);
    expect(stopDisplay).toHaveBeenCalledOnce();
    expect(stdout).not.toHaveBeenCalled();
    expect(stderr).toHaveBeenCalledOnce();
    expect(stderr.mock.calls[0]?.[0]).toContain("Camoufox");
  });

  it("stops Xvfb when the actual server bind loses the race after the port check", async () => {
    const { launchServer, stopDisplay } = mockForeground();
    launchServer.mockRejectedValueOnce(
      Object.assign(new Error("listen failed"), { code: "EADDRINUSE" }),
    );

    await expect(runServe(ARGS)).resolves.toBe(1);
    expect(stopDisplay).toHaveBeenCalledOnce();
    expect(stdout).not.toHaveBeenCalled();
    expect(stderr).toHaveBeenCalledExactlyOnceWith(
      "Port 9391 is already in use. Use --port to choose another port.",
    );
  });
});

describe("serve start", () => {
  it("returns a live server without spawning another process", async () => {
    writeState(paths, STATE);
    vi.mocked(isServeProcess).mockReturnValue(true);

    await expect(runServeStart(ARGS)).resolves.toBe(0);
    expect(startBackground).not.toHaveBeenCalled();
    expect(stdout).toHaveBeenCalledExactlyOnceWith(ENDPOINT);
    expect(stderr).toHaveBeenCalledExactlyOnceWith(`Log: ${paths.logPath}`);
  });

  it("waits through absent and unrelated state before printing its own child's endpoint", async () => {
    writeState(paths, STATE);
    vi.mocked(isServeProcess).mockReturnValue(false);
    const child = mockBackground();
    const actualReadState = stateFiles.readState;
    vi.mocked(startBackground).mockImplementationOnce(() => {
      expect(actualReadState(paths.statePath, PORT)).toBeUndefined();
      const read = vi.spyOn(stateFiles, "readState");
      read.mockImplementationOnce((path, port) => {
        expect(stdout).not.toHaveBeenCalled();
        expect(stderr).not.toHaveBeenCalled();
        const absent = actualReadState(path, port);
        writeState(paths, { ...STATE, pid: 999 });
        return absent;
      });
      read.mockImplementationOnce((path, port) => {
        expect(child.detach).not.toHaveBeenCalled();
        expect(stdout).not.toHaveBeenCalled();
        expect(stderr).not.toHaveBeenCalled();
        const unrelated = actualReadState(path, port);
        writeState(paths, { ...STATE, pid: child.pid });
        return unrelated;
      });
      return child;
    });

    await expect(runServeStart(ARGS)).resolves.toBe(0);
    expect(child.detach).toHaveBeenCalledOnce();
    expect(child.dispose).toHaveBeenCalledOnce();
    expect(stdout).toHaveBeenCalledExactlyOnceWith(ENDPOINT);
    expect(stderr).toHaveBeenCalledExactlyOnceWith(`Log: ${paths.logPath}`);
  });

  it.each(["dead", "not a serve process"] as const)(
    "stops recorded resources before spawning when the previous server is %s",
    async (scenario) => {
      writeState(paths, STATE_WITH_XVFB);
      const lifecycle = await mockShutdown();
      lifecycle.live.set(XVFB_PID, STATE_WITH_XVFB.xvfbStartedAt);
      if (scenario === "dead") lifecycle.live.delete(SERVER_PID);
      else vi.mocked(isServeProcess).mockReturnValue(false);

      const child = mockBackground();
      vi.mocked(startBackground).mockImplementationOnce(() => {
        expect(readState(paths.statePath, PORT)).toBeUndefined();
        expect(lifecycle.live.has(BROWSER_PID)).toBe(false);
        expect(lifecycle.live.has(XVFB_PID)).toBe(false);
        writeState(paths, { ...STATE, pid: child.pid });
        return child;
      });

      await expect(runServeStart(ARGS)).resolves.toBe(0);
      expect(lifecycle.signals.map(([, pid]) => pid)).toEqual([BROWSER_PID, XVFB_PID]);
      expect(stdout).toHaveBeenCalledExactlyOnceWith(ENDPOINT);
    },
  );

  it("does not spawn and preserves stale state if a recorded resource cannot be stopped", async () => {
    writeState(paths, STATE_WITH_XVFB);
    const lifecycle = await mockShutdown();
    lifecycle.live.delete(SERVER_PID);
    lifecycle.live.set(XVFB_PID, STATE_WITH_XVFB.xvfbStartedAt);
    lifecycle.refuseStop.add(BROWSER_PID);

    await expect(runServeStart(ARGS)).resolves.toBe(1);
    expect(startBackground).not.toHaveBeenCalled();
    expect(stdout).not.toHaveBeenCalled();
    expect(stderr).toHaveBeenCalledExactlyOnceWith(
      "Could not confirm that Camoufox process 789 exited.",
    );
    expect(readState(paths.statePath, PORT)?.state).toEqual(STATE_WITH_XVFB);
    expect(lifecycle.live.has(XVFB_PID)).toBe(false);
  });

  it.each`
    contents                                                     | scenario
    ${'{"pid":'}                                                 | ${"invalid JSON"}
    ${JSON.stringify({ ...STATE, browserStartedAt: undefined })} | ${"a missing required field"}
  `("removes a state file containing $scenario before spawning", async ({ contents }) => {
    writeBrokenState(contents);
    const child = mockBackground();
    vi.mocked(startBackground).mockImplementationOnce(() => {
      expect(readState(paths.statePath, PORT)).toBeUndefined();
      writeState(paths, { ...STATE, pid: child.pid });
      return child;
    });

    await expect(runServeStart(ARGS)).resolves.toBe(0);
    expect(isServeProcess).not.toHaveBeenCalled();
    expect(sendSignal).not.toHaveBeenCalled();
    expect(readState(paths.statePath, PORT)?.state).toEqual({ ...STATE, pid: child.pid });
  });

  it("reports the spawn error as one line without printing an endpoint when the background server cannot start", async () => {
    const spawnError = Object.assign(new Error("spawn /app/stealthserp/dist/cli.js\nENOENT"), {
      code: "ENOENT",
    });
    vi.mocked(startBackground).mockReturnValue({ ...mockBackground(), outcome: { spawnError } });

    await expect(runServeStart(ARGS)).resolves.toBe(1);
    expect(stdout).not.toHaveBeenCalled();
    expect(stderr).toHaveBeenCalledExactlyOnceWith("spawn /app/stealthserp/dist/cli.js ENOENT");
  });

  it("reports a synchronous startBackground failure as one stderr line", async () => {
    vi.mocked(startBackground).mockImplementationOnce(() => {
      throw new Error("open log failed\nEACCES");
    });

    await expect(runServeStart(ARGS)).resolves.toBe(1);
    expect(startBackground).toHaveBeenCalledOnce();
    expect(stdout).not.toHaveBeenCalled();
    expect(stderr).toHaveBeenCalledExactlyOnceWith("open log failed EACCES");
  });

  it("passes --port and --playwright-core to the background serve", async () => {
    const args = { port: PORT, playwrightCore: "/opt/playwright-cli/node_modules/playwright-core" };
    const child = mockBackground();
    vi.mocked(startBackground).mockImplementationOnce(() => {
      writeState(paths, { ...STATE, pid: child.pid });
      return child;
    });

    await expect(runServeStart({ ...args })).resolves.toBe(0);

    expect(startBackground).toHaveBeenCalledExactlyOnceWith(args, paths);
  });

  it("reports the child error without printing an endpoint when startup fails", async () => {
    const child = mockBackground();
    child.readError.mockResolvedValueOnce("Camoufox is missing");
    vi.mocked(startBackground).mockReturnValue({ ...child, outcome: {} });

    await expect(runServeStart(ARGS)).resolves.toBe(1);
    expect(stdout).not.toHaveBeenCalled();
    expect(stderr).toHaveBeenCalledExactlyOnceWith("Camoufox is missing");
  });

  it("reports one startup error when the child exits without a diagnostic", async () => {
    const child = mockBackground();
    vi.mocked(startBackground).mockReturnValue({ ...child, outcome: {} });

    await expect(runServeStart(ARGS)).resolves.toBe(1);
    expect(stdout).not.toHaveBeenCalled();
    expect(stderr).toHaveBeenCalledExactlyOnceWith("Background server exited before it was ready.");
  });

  it.each`
    signal       | exitCode
    ${"SIGINT"}  | ${130}
    ${"SIGTERM"} | ${143}
    ${"SIGHUP"}  | ${129}
  `("stops the startup child and returns $exitCode on $signal", async ({ signal, exitCode }) => {
    const child = mockBackground();
    vi.mocked(startBackground).mockReturnValue(child);
    const result = runServeStart(ARGS);
    await vi.waitFor(() => expect(startBackground).toHaveBeenCalledOnce());

    process.emit(signal, signal);

    await expect(result).resolves.toBe(exitCode);
    expect(child.stop).toHaveBeenCalledOnce();
    expect(stdout).not.toHaveBeenCalled();
  });
});

describe("serve stop", () => {
  it("does nothing when state is absent", async () => {
    await expect(runServeStop({ port: PORT })).resolves.toBe(0);
    expect(isServeProcess).not.toHaveBeenCalled();
    expect(sendSignal).not.toHaveBeenCalled();
    expect(requestWindowsStop).not.toHaveBeenCalled();
  });

  it.each`
    contents                                                     | scenario
    ${'{"pid":'}                                                 | ${"invalid JSON"}
    ${JSON.stringify({ ...STATE, browserStartedAt: undefined })} | ${"a missing required field"}
  `("removes a state file containing $scenario and exits with code 0", async ({ contents }) => {
    writeBrokenState(contents);

    await expect(runServeStop({ port: PORT })).resolves.toBe(0);
    expect(isServeProcess).not.toHaveBeenCalled();
    expect(sendSignal).not.toHaveBeenCalled();
    expect(requestWindowsStop).not.toHaveBeenCalled();
    expect(readState(paths.statePath, PORT)).toBeUndefined();
    expect(stderr).not.toHaveBeenCalled();
  });

  it("does not signal a PID that no longer belongs to the recorded server", async () => {
    writeState(paths, STATE);
    vi.mocked(isServeProcess).mockReturnValue(false);

    await expect(runServeStop({ port: PORT })).resolves.toBe(0);
    expect(sendSignal).not.toHaveBeenCalled();
    expect(requestWindowsStop).not.toHaveBeenCalled();
    expect(readState(paths.statePath, PORT)).toBeUndefined();
  });

  it("forces after 10 seconds and stops the recorded surviving browser and Xvfb", async () => {
    writeState(paths, STATE_WITH_XVFB);
    const lifecycle = await mockShutdown();
    lifecycle.live.set(XVFB_PID, STATE_WITH_XVFB.xvfbStartedAt);

    await expect(runServeStop({ port: PORT })).resolves.toBe(0);
    expect(lifecycle.signals).toEqual([
      [0, SERVER_PID, "SIGTERM"],
      [10_000, SERVER_PID, "SIGKILL"],
      [10_000, BROWSER_PID, "SIGTERM"],
      [10_000, XVFB_PID, "SIGTERM"],
    ]);
    expect(lifecycle.live.size).toBe(0);
    expect(readState(paths.statePath, PORT)).toBeUndefined();
  });

  it("stops Xvfb despite a browser stop failure and retries the browser after the server has exited", async () => {
    writeState(paths, STATE_WITH_XVFB);
    const lifecycle = await mockShutdown();
    lifecycle.live.set(XVFB_PID, STATE_WITH_XVFB.xvfbStartedAt);
    lifecycle.refuseStop.add(BROWSER_PID);

    await expect(runServeStop({ port: PORT })).resolves.toBe(1);
    expect(stderr).toHaveBeenCalledExactlyOnceWith(
      "Could not confirm that Camoufox process 789 exited.",
    );
    expect(readState(paths.statePath, PORT)?.state).toEqual(STATE_WITH_XVFB);
    expect([...lifecycle.live.keys()]).toEqual([BROWSER_PID]);

    lifecycle.refuseStop.delete(BROWSER_PID);
    lifecycle.signals.length = 0;
    await expect(runServeStop({ port: PORT })).resolves.toBe(0);
    expect(lifecycle.signals.map(([, pid]) => pid)).toEqual([BROWSER_PID]);
    expect(readState(paths.statePath, PORT)).toBeUndefined();
  });

  it("stops recorded resources without signalling a live process that is not the recorded serve", async () => {
    writeState(paths, STATE_WITH_XVFB);
    const lifecycle = await mockShutdown();
    lifecycle.live.set(XVFB_PID, STATE_WITH_XVFB.xvfbStartedAt);
    vi.mocked(isServeProcess).mockReturnValue(false);

    await expect(runServeStop({ port: PORT })).resolves.toBe(0);
    expect([...lifecycle.live.keys()]).toEqual([SERVER_PID]);
    expect(readState(paths.statePath, PORT)).toBeUndefined();
  });

  it("never signals a recycled browser PID during forced shutdown", async () => {
    writeState(paths, STATE);
    const lifecycle = await mockShutdown();
    lifecycle.live.set(BROWSER_PID, "unrelated");

    await expect(runServeStop({ port: PORT })).resolves.toBe(0);
    expect(lifecycle.signals.map(([, pid]) => pid)).toEqual([SERVER_PID, SERVER_PID]);
    expect(lifecycle.live.get(BROWSER_PID)).toBe("unrelated");
  });

  it("leaves the browser shutdown to a server that responds to the graceful request", async () => {
    writeState(paths, STATE);
    const lifecycle = await mockShutdown();
    lifecycle.endGracefully = true;

    await expect(runServeStop({ port: PORT })).resolves.toBe(0);
    expect(lifecycle.signals).toEqual([[0, SERVER_PID, "SIGTERM"]]);
    expect(lifecycle.live.size).toBe(0);
  });

  it("returns an error after 12 seconds and preserves state if neither request ends the server", async () => {
    writeState(paths, STATE);
    const lifecycle = await mockShutdown();
    lifecycle.refuseForce = true;

    await expect(runServeStop({ port: PORT })).resolves.toBe(1);
    expect(lifecycle.now()).toBe(12_000);
    expect(stderr).toHaveBeenCalledExactlyOnceWith(
      "Could not confirm that server process 123 exited.",
    );
    expect(readState(paths.statePath, PORT)?.state).toEqual(STATE);
  });
});

function mockForeground(timeoutMs = 1_000) {
  const live = new Map([
    [XVFB_PID, "102"],
    [BROWSER_PID, "103"],
  ]);
  const close = vi.fn(async () => {
    live.delete(BROWSER_PID);
  });
  const kill = vi.fn<() => Promise<void>>().mockResolvedValue(undefined);
  const server = Object.assign(new EventEmitter(), {
    close,
    kill,
    process: () => ({ pid: BROWSER_PID, exitCode: null, signalCode: null }),
    wsEndpoint: () => ENDPOINT,
  });
  const launchServer = vi.fn().mockResolvedValue(server as unknown as BrowserServer);
  vi.mocked(loadFirefox).mockResolvedValue({ launchServer });
  const launchOptions = {
    executablePath: "camoufox",
    timeout: timeoutMs,
    handleSIGINT: false,
    handleSIGTERM: false,
    handleSIGHUP: false,
  };
  const stopDisplay = vi.fn(async () => {
    live.delete(XVFB_PID);
  });
  vi.mocked(prepareLaunch).mockResolvedValue({
    launchOptions,
    displayMode: "virtual",
    display: { pid: XVFB_PID, displayName: ":100", displayNumber: 100, stop: stopDisplay },
    stop: stopDisplay,
  });
  vi.mocked(inspectProcess).mockReturnValue({ startedAt: "101", commandLine: "entry serve" });
  vi.mocked(processStartTime).mockImplementation((pid) => live.get(pid));
  vi.mocked(isXvfbProcess).mockImplementation((pid, startedAt) => live.get(pid) === startedAt);
  return { server, close, kill, stopDisplay, launchServer, launchOptions, live };
}

function mockBackground() {
  return {
    pid: 321,
    outcome: undefined,
    detach: vi.fn(),
    dispose: vi.fn(),
    stop: vi.fn().mockResolvedValue(undefined),
    readError: vi.fn().mockResolvedValue(undefined),
  };
}

function writeBrokenState(contents: string) {
  mkdirSync(paths.directory, { recursive: true });
  writeFileSync(paths.statePath, contents);
}

async function mockShutdown() {
  const actual = await vi.importActual<typeof import("./runtime.js")>("./runtime.js");
  let elapsedMs = 0;
  const clock = {
    now: () => elapsedMs,
    delay: (milliseconds: number) => {
      elapsedMs += milliseconds;
      return Promise.resolve();
    },
  };
  const lifecycle = {
    live: new Map([
      [SERVER_PID, STATE.startedAt],
      [BROWSER_PID, STATE.browserStartedAt],
    ]),
    signals: [] as Array<[milliseconds: number, pid: number, signal: string]>,
    endGracefully: false,
    refuseForce: false,
    refuseStop: new Set<number>(),
    now: clock.now,
  };
  function deliverSignal(pid: number, signal: "SIGTERM" | "SIGKILL"): void {
    lifecycle.signals.push([elapsedMs, pid, signal]);
    if (lifecycle.refuseStop.has(pid)) return;
    if (pid !== SERVER_PID || (signal === "SIGKILL" && !lifecycle.refuseForce)) {
      lifecycle.live.delete(pid);
    } else if (signal === "SIGTERM" && lifecycle.endGracefully) {
      lifecycle.live.delete(SERVER_PID);
      lifecycle.live.delete(BROWSER_PID);
    }
  }
  vi.mocked(sendSignal).mockImplementation(deliverSignal);
  vi.mocked(requestWindowsStop).mockImplementation((_statePath, { pid }) =>
    deliverSignal(pid, "SIGTERM"),
  );
  vi.mocked(processStartTime).mockImplementation((pid) => lifecycle.live.get(pid));
  vi.mocked(isServeProcess).mockImplementation(
    (state) => lifecycle.live.get(state.pid) === state.startedAt,
  );
  vi.mocked(isXvfbProcess).mockImplementation(
    (pid, startedAt) => lifecycle.live.get(pid) === startedAt,
  );
  vi.mocked(waitForExit).mockImplementation((isAlive, timeoutMs) =>
    actual.waitForExit(isAlive, timeoutMs, clock),
  );
  return lifecycle;
}
