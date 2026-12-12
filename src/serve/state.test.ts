import { mkdirSync, mkdtempSync, readdirSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterEach, beforeEach, describe, expect, it } from "vite-plus/test";
import { readState, removeState, type ServeState, statePaths, writeState } from "./state.js";

const PORT = 9391;
const STATE: ServeState = {
  pid: 120,
  startedAt: "boot:1337",
  wsEndpoint: "ws://127.0.0.1:9391/camoufox",
  argv: ["node", "/opt/stealthserp/dist/cli.js", "serve", "--port", "9391"],
  commandLine: "node /opt/stealthserp/dist/cli.js serve --port 9391",
  browserPid: 122,
  browserStartedAt: "boot:1339",
  xvfbPid: 121,
  xvfbStartedAt: "boot:1338",
};

describe("state locations", () => {
  it.each`
    env                                          | stateDirectory                     | scenario
    ${{ XDG_STATE_HOME: join(tmpdir(), "xdg") }} | ${join(tmpdir(), "xdg")}           | ${"XDG_STATE_HOME"}
    ${{}}                                        | ${join("home", ".local", "state")} | ${"the home directory default"}
    ${{ XDG_STATE_HOME: "relative" }}            | ${join("home", ".local", "state")} | ${"the default if XDG_STATE_HOME is relative"}
  `("resolves state and log names from $scenario", ({ env, stateDirectory }) => {
    const directory = join(stateDirectory, "stealthserp");
    expect(statePaths(PORT, "linux", env, "home")).toEqual({
      directory,
      statePath: join(directory, "serve-9391.json"),
      logPath: join(directory, "serve-9391.log"),
    });
  });
});

describe("serve state file", () => {
  let root: string;
  let paths: ReturnType<typeof statePaths>;

  beforeEach(() => {
    root = mkdtempSync(join(tmpdir(), "stealthserp-state-"));
    paths = statePaths(PORT, "linux", { XDG_STATE_HOME: root });
  });

  afterEach(() => {
    rmSync(root, { recursive: true, force: true });
  });

  it("reads the complete state written by rename", () => {
    const contents = writeState(paths, STATE);

    expect(readState(paths.statePath, PORT)).toEqual({ contents, state: STATE });
    expect(readdirSync(paths.directory)).toEqual(["serve-9391.json"]);
  });

  it("reports an absent state file without writing anything", () => {
    expect(readState(paths.statePath, PORT)).toBeUndefined();
    expect(readdirSync(root)).toEqual([]);
  });

  it.each`
    contents                                                                    | scenario
    ${'{"pid":'}                                                                | ${"incomplete JSON"}
    ${JSON.stringify({ ...STATE, pid: -120 })}                                  | ${"a negative process ID"}
    ${JSON.stringify({ ...STATE, xvfbPid: STATE.pid })}                         | ${"an Xvfb PID identical to the server"}
    ${JSON.stringify({ ...STATE, browserStartedAt: undefined })}                | ${"no Camoufox start time"}
    ${JSON.stringify({ ...STATE, argv: ["node", null, "serve"] })}              | ${"an invalid argument array"}
    ${JSON.stringify({ ...STATE, xvfbStartedAt: undefined })}                   | ${"no Xvfb start time"}
    ${JSON.stringify({ ...STATE, wsEndpoint: "ws://127.0.0.1:9392/camoufox" })} | ${"an endpoint for another port"}
    ${JSON.stringify({ ...STATE, wsEndpoint: "ws://192.0.2.1:9391/camoufox" })} | ${"an endpoint outside loopback"}
  `("rejects a state file containing $scenario", ({ contents }) => {
    mkdirSync(paths.directory);
    writeFileSync(paths.statePath, contents);

    expect(readState(paths.statePath, PORT)).toEqual({ contents, state: undefined });
  });

  it("removes the matching state file and tolerates its absence", () => {
    const contents = writeState(paths, STATE);

    removeState(paths.statePath, contents);
    removeState(paths.statePath, contents);

    expect(readState(paths.statePath, PORT)).toBeUndefined();
  });

  it("leaves a replacement state file intact", () => {
    const olderContents = writeState(paths, STATE);
    const newerState = { ...STATE, startedAt: "boot:4444" };
    const newerContents = writeState(paths, newerState);

    removeState(paths.statePath, olderContents);

    expect(readState(paths.statePath, PORT)).toEqual({
      contents: newerContents,
      state: newerState,
    });
  });

  it("removes the temporary file when publishing the state fails", () => {
    mkdirSync(paths.statePath, { recursive: true });

    expect(() => writeState(paths, STATE)).toThrow();
    expect(readdirSync(paths.directory)).toEqual(["serve-9391.json"]);
  });
});
