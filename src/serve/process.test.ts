import { execFileSync } from "node:child_process";
import { readFileSync } from "node:fs";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";
import { inspectProcess, isServeProcess, listDescendants } from "./process.js";
import { type ServeState, wsEndpoint } from "./state.js";

vi.mock("node:child_process", () => ({ execFileSync: vi.fn() }));
vi.mock("node:fs", () => ({
  readFileSync: vi.fn(),
  readlinkSync: () => "/other/installation",
  realpathSync: (path: string) => path,
}));

const PID = 123;
const argvFromOtherInstall = ["/opt/node", "/other/installation/cli.js", "serve"];
const platformDescriptor = Object.getOwnPropertyDescriptor(process, "platform");

beforeEach(() => vi.resetAllMocks());
afterEach(() => {
  if (platformDescriptor) Object.defineProperty(process, "platform", platformDescriptor);
});

describe("recorded serve identity", () => {
  it.each`
    args                  | port    | scenario
    ${[]}                 | ${9379} | ${"the default port"}
    ${["--port", "9394"]} | ${9394} | ${"an explicit port"}
  `("recognizes another installation serving $scenario", ({ args, port }) => {
    const state = mockLinuxServe(args, port);
    expect(isServeProcess(state, port)).toBe(true);
  });

  it("rejects a process with the same PID and arguments after PID reuse", () => {
    const state = mockLinuxServe(["--port", "9394"], 9394);
    expect(isServeProcess({ ...state, startedAt: "boot:31337" }, 9394)).toBe(false);
  });

  it("rejects a different runtime command line even with the same start time", () => {
    const state = mockLinuxServe(["--port", "9394"], 9394);
    expect(isServeProcess({ ...state, commandLine: "another program" }, 9394)).toBe(false);
  });

  it("rejects a state file whose recorded entry does not match the live CLI invocation", () => {
    const state = mockLinuxServe(["--port", "9394"], 9394);
    const argv = [state.argv[0], "/unrelated/tool.js", ...state.argv.slice(2)];
    expect(isServeProcess({ ...state, argv }, 9394)).toBe(false);
  });

  it("accepts the relative live entry that produced the recorded absolute argv entry", () => {
    const state = mockLinuxServe(["--port", "9394"], 9394, "cli.js");
    expect(isServeProcess(state, 9394)).toBe(true);
  });

  it("rejects a recorded serve start invocation", () => {
    const state = mockLinuxServe(["start", "--port", "9394"], 9394);
    expect(isServeProcess(state, 9394)).toBe(false);
  });

  it.each`
    platform    | argv                                              | commandLine
    ${"darwin"} | ${argvFromOtherInstall}                           | ${argvFromOtherInstall.join(" ")}
    ${"win32"}  | ${["C:/node.exe", "C:/app/dist/cli.js", "serve"]} | ${'"C:/node.exe" "C:/app/dist/cli.js" serve'}
  `(
    "does not infer a nondefault port from an argv without --port on $platform",
    ({ platform, argv, commandLine }) => {
      const state = mockNonLinuxServe(platform, argv, commandLine, 9394);

      expect(isServeProcess(state, 9394)).toBe(false);
      expect(isServeProcess(state, 9379)).toBe(true);
    },
  );

  it.each`
    platform    | runtime                        | entry
    ${"darwin"} | ${"/opt/node"}                 | ${"/other installation/cli.js"}
    ${"win32"}  | ${"C:/Program Files/node.exe"} | ${"C:/other installation/cli.js"}
  `(
    "binds the recorded CLI entry and port to the live command line on $platform",
    ({ platform, runtime, entry }) => {
      const argv = [runtime, entry, "serve", "--port", "9394"];
      const commandLine =
        platform === "win32" ? `"${runtime}" "${entry}" serve --port 9394` : argv.join(" ");
      const state = mockNonLinuxServe(platform, argv, commandLine, 9394);

      expect(isServeProcess(state, 9394)).toBe(true);
      expect(
        isServeProcess({ ...state, argv: [runtime, "other.js", ...argv.slice(2)] }, 9394),
      ).toBe(false);
      expect(isServeProcess({ ...state, argv: [...argv.slice(0, -1), "9395"] }, 9395)).toBe(false);
    },
  );

  it("rejects a Windows command line that splits an expected path into separate arguments", () => {
    const argv = ["C:/node.exe", "C:/other installation/cli.js", "serve"];
    const state = mockNonLinuxServe("win32", argv, argv.join(" "), 9379);
    expect(isServeProcess(state, 9379)).toBe(false);
  });

  it("matches a quoted Windows path that ends in a backslash", () => {
    const corePath = "C:\\Program Files\\playwright-core\\";
    const argv = ["C:/node.exe", "C:/app/dist/cli.js", "serve", "--playwright-core", corePath];
    const commandLine = `C:/node.exe C:/app/dist/cli.js serve --playwright-core "${corePath}\\"`;
    const state = mockNonLinuxServe("win32", argv, commandLine, 9379);
    expect(isServeProcess(state, 9379)).toBe(true);
  });

  it.each`
    liveEntry                 | scenario
    ${"dist/cli.js"}          | ${"a bare relative entry"}
    ${"./dist/cli.js"}        | ${"a dot-prefixed relative entry"}
    ${"../dist/cli.js"}       | ${"a parent-relative entry"}
    ${"dist/./sub/../cli.js"} | ${"a relative entry with inner dot segments"}
    ${"/repo/dist/./cli.js"}  | ${"an absolute entry with a dot segment"}
  `("matches $scenario against the recorded absolute entry on darwin", ({ liveEntry }) => {
    const argv = ["/opt/node", "/repo/dist/cli.js", "serve", "--port", "9394"];
    const commandLine = `/opt/node ${liveEntry} serve --port 9394`;
    const state = mockNonLinuxServe("darwin", argv, commandLine, 9394);
    expect(isServeProcess(state, 9394)).toBe(true);
  });

  it.each`
    liveEntry                | scenario
    ${"evil-dist/cli.js"}    | ${"a suffix match that crosses a segment boundary"}
    ${"ist/cli.js"}          | ${"a partial directory suffix match"}
    ${"../other/cli.js"}     | ${"a different entry behind a parent reference"}
    ${"../evil-dist/cli.js"} | ${"a fake segment boundary behind a parent reference"}
    ${".."}                  | ${"a bare parent reference"}
    ${"."}                   | ${"a bare current directory reference"}
    ${"dist/cli.js/.."}      | ${"a trailing parent directory segment"}
    ${"dist/cli.js/."}       | ${"a trailing current directory segment"}
    ${"/dist/cli.js"}        | ${"an absolute path missing parent segments"}
    ${"/other/dist/cli.js"}  | ${"a different absolute entry"}
    ${"DIST/CLI.JS"}         | ${"different casing on darwin"}
  `("rejects $scenario on darwin", ({ liveEntry }) => {
    const argv = ["/opt/node", "/repo/dist/cli.js", "serve", "--port", "9394"];
    const commandLine = `/opt/node ${liveEntry} serve --port 9394`;
    const state = mockNonLinuxServe("darwin", argv, commandLine, 9394);
    expect(isServeProcess(state, 9394)).toBe(false);
  });

  it.each`
    liveEntry                 | scenario
    ${"dist\\cli.js"}         | ${"a backslash relative entry"}
    ${".\\dist\\cli.js"}      | ${"a dot-backslash relative entry"}
    ${"./dist/cli.js"}        | ${"a forward-slash relative entry"}
    ${"..\\dist\\cli.js"}     | ${"a parent-relative entry"}
    ${"DIST\\CLI.JS"}         | ${"a case-insensitive relative entry"}
    ${"c:/REPO/dist/cli.js"}  | ${"a case-insensitive absolute entry"}
    ${"C:dist\\cli.js"}       | ${"a same-drive relative entry"}
    ${"\\repo\\dist\\cli.js"} | ${"a drive-root entry"}
  `("matches $scenario against the recorded absolute entry on win32", ({ liveEntry }) => {
    const runtime = "C:\\Program Files\\nodejs\\node.exe";
    const argv = [runtime, "C:\\repo\\dist\\cli.js", "serve", "--port", "9394"];
    const commandLine = `"${runtime}" "${liveEntry}" serve --port 9394`;
    const state = mockNonLinuxServe("win32", argv, commandLine, 9394);
    expect(isServeProcess(state, 9394)).toBe(true);
  });

  it.each`
    liveEntry                   | scenario
    ${"evil-dist\\cli.js"}      | ${"a suffix match that crosses a segment boundary"}
    ${"ist\\cli.js"}            | ${"a partial directory suffix match"}
    ${"..\\other\\cli.js"}      | ${"a different entry behind a parent reference"}
    ${"..\\evil-dist\\cli.js"}  | ${"a fake segment boundary behind a parent reference"}
    ${".."}                     | ${"a bare parent reference"}
    ${"."}                      | ${"a bare current directory reference"}
    ${"\\dist\\cli.js"}         | ${"a drive-root path missing parent segments"}
    ${"D:dist\\cli.js"}         | ${"a relative entry on another drive"}
    ${"D:\\repo\\dist\\cli.js"} | ${"an absolute entry on another drive"}
  `("rejects $scenario on win32", ({ liveEntry }) => {
    const runtime = "C:\\Program Files\\nodejs\\node.exe";
    const argv = [runtime, "C:\\repo\\dist\\cli.js", "serve", "--port", "9394"];
    const commandLine = `"${runtime}" "${liveEntry}" serve --port 9394`;
    const state = mockNonLinuxServe("win32", argv, commandLine, 9394);
    expect(isServeProcess(state, 9394)).toBe(false);
  });

  it.each(["darwin", "win32"] as const)(
    "limits %s inspection to the caller's budget",
    (platform) => {
      setPlatform(platform);
      vi.mocked(execFileSync).mockReturnValue("");

      expect(inspectProcess(PID, 24)).toBeUndefined();
      expect(execFileSync).toHaveBeenCalledWith(
        expect.any(String),
        expect.any(Array),
        expect.objectContaining({ timeout: 24, killSignal: "SIGKILL" }),
      );
    },
  );
});

describe("startup process descendants", () => {
  it("reads transitive descendants and skips zombies on macOS", () => {
    setPlatform("darwin");
    const startedAt = "Mon Jan 12 11:22:33 2026";
    vi.mocked(execFileSync).mockReturnValue(
      [
        `${PID} 1 S ${startedAt}`,
        `456 ${PID} S ${startedAt}`,
        `789 456 S ${startedAt}`,
        `998 ${PID} Z ${startedAt}`,
        `999 1 S ${startedAt}`,
      ].join("\n"),
    );
    expect(listDescendants(PID)).toEqual([
      expect.objectContaining({ pid: 456, startedAt }),
      expect.objectContaining({ pid: 789, startedAt }),
    ]);
    expect(execFileSync).toHaveBeenCalledWith(
      "ps",
      expect.arrayContaining(["ppid=", "lstart="]),
      expect.any(Object),
    );
  });

  it("uses Windows creation times to exclude children of an earlier owner of a recycled PID", () => {
    setPlatform("win32");
    vi.mocked(execFileSync).mockReturnValue(
      JSON.stringify([
        { pid: PID, parentPid: 1, startedAt: "100" },
        { pid: 456, parentPid: PID, startedAt: "101" },
        { pid: 789, parentPid: 456, startedAt: "102" },
        { pid: 999, parentPid: PID, startedAt: "99" },
      ]),
    );
    expect(listDescendants(PID)).toEqual([
      expect.objectContaining({ pid: 456, startedAt: "101" }),
      expect.objectContaining({ pid: 789, startedAt: "102" }),
    ]);
    expect(execFileSync).toHaveBeenCalledWith(
      "powershell.exe",
      expect.arrayContaining([expect.stringContaining("Get-CimInstance Win32_Process")]),
      expect.any(Object),
    );
  });
});

function mockNonLinuxServe(
  platform: "darwin" | "win32",
  argv: string[],
  commandLine: string,
  port: number,
): ServeState {
  setPlatform(platform);
  const startedAt = platform === "darwin" ? "Mon Jan 12 11:22:33 2026" : "123";
  vi.mocked(execFileSync).mockReturnValue(
    platform === "darwin"
      ? `S ${startedAt} ${commandLine}\n`
      : JSON.stringify({ startedAt, commandLine }),
  );
  return stateFor(argv, commandLine, startedAt, port);
}

function mockLinuxServe(
  args: string[],
  port: number,
  liveEntry = argvFromOtherInstall[1],
): ServeState {
  setPlatform("linux");
  const argv = [...argvFromOtherInstall, ...args];
  const commandLine = `${[argv[0], liveEntry, ...argv.slice(2)].join("\0")}\0`;
  vi.mocked(readFileSync).mockImplementation((path) => {
    if (path === `/proc/${PID}/stat`) return `${PID} (test) S ${"0 ".repeat(18)}1234\n`;
    if (path === "/proc/sys/kernel/random/boot_id") return "boot\n";
    if (path === `/proc/${PID}/cmdline`) return commandLine;
    throw new Error(`Unexpected inspection of ${String(path)}`);
  });
  return stateFor(argv, commandLine, "boot:1234", port);
}

function stateFor(
  argv: string[],
  commandLine: string,
  startedAt: string,
  port: number,
): ServeState {
  return {
    pid: PID,
    argv,
    commandLine,
    startedAt,
    wsEndpoint: wsEndpoint(port),
    browserPid: 456,
    browserStartedAt: "browser",
  };
}

function setPlatform(platform: string): void {
  Object.defineProperty(process, "platform", { ...platformDescriptor, value: platform });
}
