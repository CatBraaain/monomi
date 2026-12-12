import { type ChildProcess, spawn } from "node:child_process";
import { EventEmitter } from "node:events";
import {
  appendFileSync,
  existsSync,
  mkdirSync,
  mkdtempSync,
  readFileSync,
  rmSync,
  writeFileSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";
import { startBackground } from "./background.js";
import { listDescendants, processStartTime, sendSignal } from "./process.js";
import { STARTUP_STOP_MESSAGE, waitForExit } from "./runtime.js";
import { reportStartupError, STARTUP_ID_ENV, startupErrorPath } from "./startup-error.js";
import { statePaths } from "./state.js";

vi.mock(import("node:child_process"), async (original) => ({
  ...(await original()),
  spawn: vi.fn(),
}));
vi.mock(import("./process.js"), async (original) => ({
  ...(await original()),
  cliEntry: () => "/app/stealthserp/dist/cli.js",
  listDescendants: vi.fn(),
  processStartTime: vi.fn(),
  sendSignal: vi.fn(),
}));
vi.mock(import("./runtime.js"), async (original) => ({
  ...(await original()),
  waitForExit: vi.fn(),
}));

const PORT = 9394;
const ARGS = { port: PORT, playwrightCore: undefined };

let root: string;
let paths: ReturnType<typeof statePaths>;

beforeEach(async () => {
  vi.resetAllMocks();
  const realProcess = await vi.importActual<typeof import("./process.js")>("./process.js");
  vi.mocked(listDescendants).mockReturnValue([]);
  vi.mocked(processStartTime).mockImplementation(realProcess.processStartTime);
  vi.mocked(sendSignal).mockImplementation(realProcess.sendSignal);
  root = mkdtempSync(join(tmpdir(), "stealthserp-background-"));
  paths = statePaths(PORT, "linux", { XDG_STATE_HOME: root });
});

afterEach(() => rmSync(root, { recursive: true, force: true }));

describe("background serve process", () => {
  it.each`
    playwrightCore                                        | scenario
    ${undefined}                                          | ${"without --playwright-core"}
    ${"/opt/playwright-cli/node_modules/playwright-core"} | ${"with --playwright-core"}
  `("spawns serve with --port $scenario", ({ playwrightCore }) => {
    mockChild();

    startBackground({ port: PORT, playwrightCore }, paths);

    const childArgs = ["/app/stealthserp/dist/cli.js", "serve", "--port", String(PORT)];
    if (playwrightCore !== undefined) childArgs.push("--playwright-core", playwrightCore);
    expect(spawn).toHaveBeenCalledExactlyOnceWith(process.execPath, childArgs, expect.anything());
  });

  it("keeps the spawn error when the child emits error and then close", () => {
    const child = mockChild();
    const background = startBackground(ARGS, paths);
    const spawnError = Object.assign(new Error("spawn failed\nwith a newline"), {
      code: "ENOENT",
    });

    child.emit("error", spawnError);
    child.emit("close", -2, null);
    expect(background.outcome).toEqual({ spawnError });
    background.dispose();
  });

  it("reads each overlapping child's own error rather than the last shared log line", async () => {
    mockChild();
    const first = startBackground(ARGS, paths);
    mockChild();
    const second = startBackground(ARGS, paths);
    const errors = vi.mocked(spawn).mock.calls.map(([, , options]) => {
      const path = startupErrorPath(paths, options?.env?.[STARTUP_ID_ENV]);
      if (path === undefined) throw new Error("Missing attempt ID");
      return path;
    });

    writeFileSync(errors[0], "first failure\n");
    writeFileSync(errors[1], "second failure\n");
    appendFileSync(paths.logPath, "first failure\nsecond failure\n");

    expect(errors[0]).not.toBe(errors[1]);
    await expect(first.readError()).resolves.toBe("first failure");
    await expect(second.readError()).resolves.toBe("second failure");
    first.dispose();
    second.dispose();
    expect(errors.some(existsSync)).toBe(false);
  });

  it("ignores shared log lines when no attempt file exists", async () => {
    mockChild();
    const child = startBackground(ARGS, paths);
    appendFileSync(paths.logPath, "first line\n last failure\n\n");

    await expect(child.readError()).resolves.toBeUndefined();
  });

  it("reads the child's own marked stderr line from the shared log when its error file cannot be written", async () => {
    mockChild();
    const first = startBackground(ARGS, paths);
    mockChild();
    const second = startBackground(ARGS, paths);
    const attemptIds = vi.mocked(spawn).mock.calls.map(([, , options]) => {
      const attemptId = options?.env?.[STARTUP_ID_ENV];
      if (attemptId === undefined) throw new Error("Missing attempt ID");
      return attemptId;
    });
    const firstErrorPath = startupErrorPath(paths, attemptIds[0]);
    if (firstErrorPath === undefined) throw new Error("Missing error path");
    mkdirSync(firstErrorPath);

    const markedLine = reportStartupError(paths, attemptIds[0], "browser launch failed");
    appendFileSync(paths.logPath, `ordinary stderr noise\n${markedLine}\ntrailing log line\n`);

    expect(markedLine).toContain(attemptIds[0]);
    await expect(first.readError()).resolves.toBe("browser launch failed");
    await expect(second.readError()).resolves.toBeUndefined();
    expect(() => first.dispose()).not.toThrow();
    second.dispose();
  });

  it("ignores marked log lines belonging to another startup attempt", async () => {
    mockChild();
    const child = startBackground(ARGS, paths);
    const otherAttemptId = "11111111-2222-4333-8444-555555555555";
    const otherErrorPath = startupErrorPath(paths, otherAttemptId);
    if (otherErrorPath === undefined) throw new Error("Missing error path");
    mkdirSync(otherErrorPath);

    const otherMarkedLine = reportStartupError(paths, otherAttemptId, "another child failed");
    appendFileSync(paths.logPath, `${otherMarkedLine}\n`);

    await expect(child.readError()).resolves.toBeUndefined();
  });

  it("forcibly stops a startup child that ignores SIGTERM, using the 10 second and 2 second budgets", async () => {
    const child = mockChild();
    const background = startBackground(ARGS, paths);
    const actual = await vi.importActual<typeof import("./runtime.js")>("./runtime.js");
    let elapsedMs = 0;
    const clock = {
      now: () => elapsedMs,
      delay: (ms: number) => {
        elapsedMs += ms;
        return Promise.resolve();
      },
    };
    const signals: Array<[number, string]> = [];
    child.kill.mockImplementation((signal) => {
      signals.push([elapsedMs, signal]);
      if (signal === "SIGKILL") child.signalCode = "SIGKILL";
      return true;
    });
    vi.mocked(waitForExit).mockImplementation((isAlive, budgetMs) =>
      actual.waitForExit(isAlive, budgetMs, clock),
    );

    await expect(background.stop()).resolves.toBeUndefined();
    expect(signals).toEqual([
      [0, "SIGTERM"],
      [10_000, "SIGKILL"],
    ]);
    expect(waitForExit).toHaveBeenLastCalledWith(expect.any(Function), 2_000);
  });

  it("records descendants before sending IPC stop and stops surviving descendants after a graceful exit", async () => {
    const child = mockChild();
    child.connected = true;
    const events: string[] = [];
    const liveDescendants = new Map([[456, "descendant-start"]]);
    vi.mocked(listDescendants).mockImplementationOnce(() => {
      events.push("inspect");
      return [{ pid: 456, startedAt: "descendant-start" }];
    });
    child.send.mockImplementation(() => {
      events.push("ipc-stop");
      child.emit("close");
      return true;
    });
    vi.mocked(processStartTime).mockImplementation((pid) => liveDescendants.get(pid));
    vi.mocked(sendSignal).mockImplementation((pid, signal) => {
      events.push(`signal:${pid}:${signal}`);
      liveDescendants.delete(pid);
    });
    vi.mocked(waitForExit).mockImplementation(async (isAlive) => !isAlive(10_000));
    const background = startBackground(ARGS, paths);

    await expect(background.stop()).resolves.toBeUndefined();
    expect(child.send).toHaveBeenCalledExactlyOnceWith(STARTUP_STOP_MESSAGE);
    expect(child.kill).not.toHaveBeenCalled();
    expect(events).toEqual(["inspect", "ipc-stop", "signal:456:SIGTERM"]);
  });

  it("records descendants before sending SIGTERM and stops surviving descendants after a normal exit", async () => {
    const child = mockChild();
    const events: string[] = [];
    const liveDescendants = new Map([[789, "browser-start"]]);
    vi.mocked(listDescendants).mockImplementationOnce(() => {
      events.push("inspect");
      return [{ pid: 789, startedAt: "browser-start" }];
    });
    child.kill.mockImplementation((signal) => {
      events.push(`child:${signal}`);
      if (signal === "SIGTERM") {
        child.exitCode = 0;
        child.emit("close");
      }
      return true;
    });
    vi.mocked(processStartTime).mockImplementation((pid) => liveDescendants.get(pid));
    vi.mocked(sendSignal).mockImplementation((pid, signal) => {
      events.push(`descendant:${pid}:${signal}`);
      liveDescendants.delete(pid);
    });
    vi.mocked(waitForExit).mockImplementation(async (isAlive) => !isAlive(10_000));
    const background = startBackground(ARGS, paths);

    await expect(background.stop()).resolves.toBeUndefined();
    expect(events).toEqual(["inspect", "child:SIGTERM", "descendant:789:SIGTERM"]);
  });

  it("reports a process tree inspection failure after forcibly stopping the startup child", async () => {
    const child = mockChild();
    child.kill.mockImplementation((signal) => {
      if (signal === "SIGKILL") child.signalCode = "SIGKILL";
      return true;
    });
    vi.mocked(listDescendants).mockImplementationOnce(() => {
      throw new Error("inspection failed");
    });
    vi.mocked(waitForExit).mockImplementation(async (isAlive, budgetMs) => !isAlive(budgetMs));
    const background = startBackground(ARGS, paths);

    await expect(background.stop()).rejects.toThrow(
      "Could not inspect descendants of background process 123.",
    );
    expect(child.kill).toHaveBeenLastCalledWith("SIGKILL");
    expect(child.signalCode).toBe("SIGKILL");
  });

  it.skipIf(process.platform !== "linux")(
    "stops a real detached descendant that survives after the startup child exits normally on SIGTERM",
    async () => {
      const child = await runRealDescendantStopTest(
        'process.on("SIGTERM", () => process.exit(0));',
        "normal-exit-descendant.pid",
      );
      expect(child.exitCode).toBe(0);
    },
    20_000,
  );

  it.skipIf(process.platform !== "linux")(
    "forcibly stops a real startup child and its detached descendant that ignore SIGTERM",
    async () => {
      const child = await runRealDescendantStopTest(
        'process.on("SIGTERM", () => {});',
        "descendant.pid",
      );
      expect(child.signalCode).toBe("SIGKILL");
    },
    20_000,
  );
});

async function runRealDescendantStopTest(
  sigtermHandler: string,
  markerName: string,
): Promise<ChildProcess> {
  const realProcess = await vi.importActual<typeof import("./process.js")>("./process.js");
  const realRuntime = await vi.importActual<typeof import("./runtime.js")>("./runtime.js");
  const realChildProcess =
    await vi.importActual<typeof import("node:child_process")>("node:child_process");
  const marker = join(root, markerName);
  const descendantScript = `
    process.on("SIGTERM", () => {});
    require("node:fs").writeFileSync(process.argv[1], String(process.pid));
    setInterval(() => {}, 1000);
  `;
  const startupScript = `
    ${sigtermHandler}
    require("node:child_process").spawn(process.execPath, ["-e", ${JSON.stringify(descendantScript)}, process.argv[1]], {
      detached: true,
      stdio: "ignore",
    });
    setInterval(() => {}, 1000);
  `;
  let child: ChildProcess | undefined;
  vi.mocked(spawn).mockImplementationOnce((exe, _args, options) => {
    child = realChildProcess.spawn(exe, ["-e", startupScript, marker], options);
    return child;
  });
  vi.mocked(listDescendants).mockImplementation(realProcess.listDescendants);
  vi.mocked(waitForExit).mockImplementation(realRuntime.waitForExit);
  const background = startBackground(ARGS, paths);
  if (!child || child.pid === undefined)
    throw new Error("Could not spawn the test startup process.");
  const startupPid = child.pid;
  let descendant: { pid: number; startedAt: string } | undefined;
  try {
    await vi.waitFor(() => expect(existsSync(marker)).toBe(true));
    const pid = Number(readFileSync(marker, "utf8"));
    const startedAt = processStartTime(pid);
    if (!startedAt) throw new Error("Could not identify the test descendant.");
    descendant = { pid, startedAt };

    await background.stop();

    expect(processStartTime(pid)).toBeUndefined();
    return child;
  } finally {
    if (descendant && processStartTime(descendant.pid) === descendant.startedAt) {
      sendSignal(descendant.pid, "SIGKILL");
    }
    if (child.exitCode === null && child.signalCode === null) {
      for (const { pid, startedAt } of realProcess.listDescendants(startupPid)) {
        if (processStartTime(pid) === startedAt) sendSignal(pid, "SIGKILL");
      }
      child.kill("SIGKILL");
    }
    background.dispose();
  }
}

function mockChild() {
  const child = Object.assign(new EventEmitter(), {
    pid: 123,
    exitCode: null as number | null,
    signalCode: null as string | null,
    connected: false,
    kill: vi.fn((_signal: string) => true),
    send: vi.fn(() => true),
    unref: vi.fn(),
  });
  vi.mocked(spawn).mockReturnValueOnce(child as unknown as ChildProcess);
  return child;
}
