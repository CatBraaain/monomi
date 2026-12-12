import type { Browser } from "playwright-core";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";
import { LAUNCH_TIMEOUT_MS, launchBrowser, prepareLaunch, type LaunchedBrowser } from "./launch.js";
import { sleep } from "./sleep.js";
import {
  asBrowser,
  createFakeBrowser,
  createFakeDeps,
  lastSpawned,
  makeXvfbReady,
  type FakeBrowser,
  type FakeDeps,
  type ManagedInstallState,
} from "./test-doubles.js";

const FIRST_DISPLAY_NUMBER = 100;
const CACHED_BINARY = "/fake/cache/camoufox/camoufox-bin";
const DOWNLOAD_TIME_MS = 70_000;
const PLAYWRIGHT_DEBUG_KEYS = [
  "PWDEBUG",
  "npm_config_pwdebug",
  "npm_package_config_pwdebug",
] as const;

it.each([launchBrowser, prepareLaunch])("%s bounds the launcher import", async (launch) => {
  vi.useFakeTimers();
  try {
    const deps = createFakeDeps();
    deps.loadLauncher = () => new Promise(() => {});

    await Promise.all([
      expect(launch(deps)).rejects.toThrow("Browser launch timed out after 60 seconds"),
      vi.advanceTimersByTimeAsync(LAUNCH_TIMEOUT_MS),
    ]);
    expect(deps.spawned).toHaveLength(0);
  } finally {
    vi.useRealTimers();
  }
});

describe("launchBrowser", () => {
  let deps: FakeDeps;
  let browser: FakeBrowser;

  beforeEach(() => {
    vi.useFakeTimers();
    deps = createFakeDeps();
    browser = createFakeBrowser();
    deps.executables.add(CACHED_BINARY);
    deps.fakeLauncher.camoufoxImpl = () => Promise.resolve(asBrowser(browser));
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it("starts the browser headed on the virtual display through the official launcher", async () => {
    deps.env.CAMOUFOX_EXECUTABLE_PATH = "/opt/camoufox/camoufox-bin";
    deps.executables.add("/opt/camoufox/camoufox-bin");

    const launched = await launchUntilReady();

    expect(deps.fakeLauncher.launchOptionsCalls).toStrictEqual([
      {
        headless: false,
        virtual_display: ":100",
        executable_path: "/opt/camoufox/camoufox-bin",
        timeout: expect.any(Number),
        handleSIGINT: false,
        handleSIGTERM: false,
        handleSIGHUP: false,
      },
    ]);
    const browserStartTimeout = browserLaunchTimeout();
    expect(browserStartTimeout).toBeGreaterThan(0);
    expect(browserStartTimeout).toBeLessThanOrEqual(LAUNCH_TIMEOUT_MS);
    expect(launched).toStrictEqual({
      browser,
      displayMode: "virtual",
      display: {
        displayName: ":100",
        displayNumber: 100,
        pid: lastSpawned(deps).pid,
        stop: expect.any(Function),
      },
      interrupted: expect.any(Promise),
      close: expect.any(Function),
    });
  });

  it("passes the symlink target of the cached camoufox-bin when the environment variable is not set", async () => {
    const symlinkTarget = "/fake/cache/camoufox/browsers/official/152.0.4-beta.30/camoufox-bin";
    deps.realpaths.set(CACHED_BINARY, symlinkTarget);

    await launchUntilReady();

    expect(launcherOptions().executable_path).toBe(symlinkTarget);
  });

  it("uses the cached binary even without execute permission and forwards a launch failure", async () => {
    deps.executables.delete(CACHED_BINARY);
    deps.files.set(CACHED_BINARY, "");
    deps.findExecutable = () => undefined;
    deps.fakeLauncher.managedInstallState = "missing";
    deps.fakeLauncher.camoufoxImpl = () => Promise.reject(new Error("EACCES"));

    await expect(launchBrowser(deps)).rejects.toThrow("EACCES");

    expect(launcherOptions().executable_path).toBe(CACHED_BINARY);
    expect(deps.fakeLauncher.managedInstallState).toBe("missing");
  });

  it("leaves executable_path unset when neither the environment variable nor the cache names the browser", async () => {
    deps.executables.clear();

    await launchUntilReady();

    expect(launcherOptions()).not.toHaveProperty("executable_path");
  });

  it("starts headless on Linux without Xvfb", async () => {
    deps.findExecutable = () => undefined;

    const launched = await launchBrowser(deps);

    expect(deps.spawned).toStrictEqual([]);
    expect(deps.fakeLauncher.launchOptionsCalls).toStrictEqual([
      {
        headless: true,
        executable_path: CACHED_BINARY,
        timeout: LAUNCH_TIMEOUT_MS,
        handleSIGINT: false,
        handleSIGTERM: false,
        handleSIGHUP: false,
      },
    ]);
    expect(launched).toStrictEqual({
      browser,
      displayMode: "headless",
      display: undefined,
      interrupted: expect.any(Promise),
      close: expect.any(Function),
    });
  });

  it.each`
    platform    | scenario
    ${"darwin"} | ${"macOS"}
    ${"win32"}  | ${"Windows"}
  `("starts headless on $scenario even when Xvfb is on PATH", async ({ platform }) => {
    deps.platform = platform;

    const launched = await launchBrowser(deps);

    expect(deps.spawned).toStrictEqual([]);
    expect(launcherOptions().headless).toBe(true);
    expect(launched.displayMode).toBe("headless");
  });

  it("sends the launcher's stdout output to stderr and gives stdout back afterwards", async () => {
    let isChunkFlushed = false;
    deps.fakeLauncher.camoufoxImpl = async () => {
      deps.stdout.write("Downloading package: camoufox.zip\n");
      deps.stdout.write("45%", "utf8", () => {
        isChunkFlushed = true;
      });
      return asBrowser(browser);
    };

    await launchUntilReady();
    deps.stdout.write("search result\n");

    expect(isChunkFlushed).toBe(true);
    expect(deps.fakeStdout.chunks).toStrictEqual(["search result\n"]);
    expect(deps.fakeStderr.chunks).toStrictEqual(["Downloading package: camoufox.zip\n", "45%"]);
  });

  it("gives stdout back when the launcher fails", async () => {
    deps.fakeLauncher.camoufoxImpl = async () => {
      deps.stdout.write("progress\n");
      throw new Error("fonts.conf not found");
    };
    const launching = launchBrowser(deps);
    const rejection = expect(launching).rejects.toThrow("fonts.conf not found");
    await settleUntilXvfbIsSpawned(deps);
    makeXvfbReady(deps, lastSpawned(deps), FIRST_DISPLAY_NUMBER);
    await vi.advanceTimersByTimeAsync(20);

    await rejection;
    deps.stdout.write("after\n");

    expect(deps.fakeStdout.chunks).toStrictEqual(["after\n"]);
  });

  it("fails before starting Xvfb when CAMOUFOX_EXECUTABLE_PATH points to a missing file", async () => {
    deps.env.CAMOUFOX_EXECUTABLE_PATH = "/missing/camoufox-bin";

    await expect(launchBrowser(deps)).rejects.toThrow(
      "CAMOUFOX_EXECUTABLE_PATH does not point to an executable file: /missing/camoufox-bin",
    );

    expect(deps.spawned).toStrictEqual([]);
    expect(deps.fakeLauncher.camoufoxCalls).toStrictEqual([]);
  });

  it("stops the virtual display and rethrows when the launcher fails", async () => {
    deps.fakeLauncher.camoufoxImpl = () => Promise.reject(new Error("fonts.conf not found"));
    const launching = launchBrowser(deps);
    const rejection = expect(launching).rejects.toThrow("fonts.conf not found");
    await settleUntilXvfbIsSpawned(deps);
    makeXvfbReady(deps, lastSpawned(deps), FIRST_DISPLAY_NUMBER);
    await vi.advanceTimersByTimeAsync(20);

    await rejection;

    expect(lastSpawned(deps).killSignals).toStrictEqual(["SIGTERM"]);
  });

  it("fails after 60 seconds and stops the virtual display when the browser does not start", async () => {
    let resolveLaunch = (_browser: Browser): void => {};
    deps.fakeLauncher.camoufoxImpl = () =>
      new Promise<Browser>((resolve) => {
        resolveLaunch = resolve;
      });
    const launching = launchBrowser(deps);
    const rejection = expect(launching).rejects.toThrow(
      "Browser launch timed out after 60 seconds",
    );
    await settleUntilXvfbIsSpawned(deps);
    makeXvfbReady(deps, lastSpawned(deps), FIRST_DISPLAY_NUMBER);

    await vi.advanceTimersByTimeAsync(LAUNCH_TIMEOUT_MS + 100);
    await rejection;

    expect(lastSpawned(deps).killSignals).toStrictEqual(["SIGTERM"]);
    expect(browser.closeCalls).toBe(0);

    resolveLaunch(asBrowser(browser));
    await waitForMicrotasks();

    expect(browser.closeCalls).toBe(1);
  });

  it("excludes installation but counts import, Xvfb, fingerprint generation and browser startup", async () => {
    simulateLongDownload(deps, 1_000, 1_000);
    deps.fakeLauncher.camoufoxImpl = async () => {
      await sleep(56_900);
      return asBrowser(browser);
    };
    const launching = launchBrowser(deps);
    await vi.advanceTimersByTimeAsync(DOWNLOAD_TIME_MS);
    expect(deps.spawned).toHaveLength(0);
    expect(deps.fakeLauncher.launchOptionsCalls).toHaveLength(0);

    await vi.advanceTimersByTimeAsync(2_000);
    makeXvfbReady(deps, lastSpawned(deps), FIRST_DISPLAY_NUMBER);
    await vi.advanceTimersByTimeAsync(58_000);
    const launched = await launching;

    expect(launched.browser).toBe(browser);
    expect(browserLaunchTimeout()).toBe(56_990);
    await launched.close();
  });

  it("fails when browser startup exceeds the budget left after installation and preparation", async () => {
    simulateLongDownload(deps, 1_000, 1_000);
    deps.fakeLauncher.camoufoxImpl = async () => {
      await sleep(59_000);
      return asBrowser(browser);
    };
    deps.findExecutable = () => undefined;
    const launching = launchBrowser(deps);
    await Promise.all([
      expect(launching).rejects.toThrow("Browser launch timed out after 60 seconds"),
      vi.advanceTimersByTimeAsync(DOWNLOAD_TIME_MS + LAUNCH_TIMEOUT_MS),
    ]);
    expect(browserLaunchTimeout()).toBe(58_000);
    await vi.advanceTimersByTimeAsync(1_000);
    expect(browser.hasClosed).toBe(true);
  });

  it("still times out when the launcher has the browser and only resolves its path", async () => {
    deps.executables.clear();
    deps.fakeLauncher.camoufoxImpl = () => new Promise<Browser>(() => {});
    const launching = launchBrowser(deps);
    const rejection = expect(launching).rejects.toThrow(
      "Browser launch timed out after 60 seconds",
    );
    await settleUntilXvfbIsSpawned(deps);
    makeXvfbReady(deps, lastSpawned(deps), FIRST_DISPLAY_NUMBER);

    await vi.advanceTimersByTimeAsync(LAUNCH_TIMEOUT_MS + 100);
    await rejection;

    expect(lastSpawned(deps).killSignals).toStrictEqual(["SIGTERM"]);
  });

  it("excludes a managed-cache reinstall from the launch budget and redirects its stdout to stderr", async () => {
    simulateLongDownload(deps, 1_000, 1_000, "outdated");
    const install = vi.fn(async () => {
      deps.stdout.write("Downloading updated Camoufox\n");
      await sleep(DOWNLOAD_TIME_MS);
    });
    deps.fakeLauncher.installImpl = install;
    deps.fakeLauncher.camoufoxImpl = async () => {
      await sleep(56_900);
      return asBrowser(browser);
    };
    const launching = launchBrowser(deps);
    await vi.advanceTimersByTimeAsync(DOWNLOAD_TIME_MS);
    expect(deps.spawned).toHaveLength(0);
    expect(deps.fakeLauncher.launchOptionsCalls).toHaveLength(0);

    await vi.advanceTimersByTimeAsync(2_000);
    makeXvfbReady(deps, lastSpawned(deps), FIRST_DISPLAY_NUMBER);
    await vi.advanceTimersByTimeAsync(58_000);
    const launched = await launching;

    expect(launched.browser).toBe(browser);
    expect(install).toHaveBeenCalledOnce();
    expect(browserLaunchTimeout()).toBe(56_990);
    expect(deps.fakeStdout.chunks).toStrictEqual([]);
    expect(deps.fakeStderr.chunks).toStrictEqual(["Downloading updated Camoufox\n"]);
    await launched.close();
  });

  it("fails when browser startup exceeds the remaining budget after a managed-cache reinstall", async () => {
    simulateLongDownload(deps, 1_000, 1_000, "outdated");
    deps.fakeLauncher.camoufoxImpl = async () => {
      await sleep(59_000);
      return asBrowser(browser);
    };
    deps.findExecutable = () => undefined;
    const launching = launchBrowser(deps);
    await Promise.all([
      expect(launching).rejects.toThrow("Browser launch timed out after 60 seconds"),
      vi.advanceTimersByTimeAsync(DOWNLOAD_TIME_MS + LAUNCH_TIMEOUT_MS),
    ]);
    expect(browserLaunchTimeout()).toBe(58_000);
    await vi.advanceTimersByTimeAsync(1_000);
    expect(browser.hasClosed).toBe(true);
  });

  it("forwards an incompatible-interface error from managed-cache resolution without downloading", async () => {
    deps.executables.clear();
    deps.findExecutable = () => undefined;
    const install = vi.fn(deps.fakeLauncher.installImpl);
    deps.fakeLauncher.installImpl = install;
    deps.fakeLauncher.camoufoxPathImpl = () => {
      throw new Error("Camoufox needs a newer camoufox package");
    };
    deps.fakeLauncher.ensureCamoufoxInstalledImpl = () =>
      Promise.reject(new Error("Camoufox needs a newer camoufox package"));

    await expect(launchBrowser(deps)).rejects.toThrow("Camoufox needs a newer camoufox package");

    expect(install).not.toHaveBeenCalled();
    expect(deps.fakeLauncher.launchOptionsCalls).toStrictEqual([]);
  });

  it("strips PWDEBUG vars before loadLauncher through Camoufox and restores them afterwards", async () => {
    deps.findExecutable = () => undefined;
    await withProcessEnv(
      { PWDEBUG: "1", npm_config_pwdebug: "1", npm_package_config_pwdebug: "1" },
      async () => {
        deps.env.PWDEBUG = "1";
        deps.env.npm_config_pwdebug = "1";
        deps.env.npm_package_config_pwdebug = "1";
        const observed: {
          stage: string;
          depsEnv: DebugEnvSnapshot;
          processEnv: DebugEnvSnapshot;
        }[] = [];
        const loadLauncher = deps.loadLauncher.bind(deps);
        deps.loadLauncher = async () => {
          observed.push({
            stage: "loadLauncher",
            depsEnv: snapshotDebugEnv(deps.env),
            processEnv: snapshotDebugEnv(process.env),
          });
          return loadLauncher();
        };
        const launchOptions = deps.fakeLauncher.launchOptionsImpl;
        deps.fakeLauncher.launchOptionsImpl = async (options) => {
          observed.push({
            stage: "launchOptions",
            depsEnv: snapshotDebugEnv(deps.env),
            processEnv: snapshotDebugEnv(process.env),
          });
          const resolved = await launchOptions(options);
          return {
            ...resolved,
            env: {
              DISPLAY: ":100",
              PWDEBUG: "1",
              npm_config_pwdebug: "1",
              npm_package_config_pwdebug: "1",
            },
          };
        };
        deps.fakeLauncher.camoufoxImpl = async () => {
          observed.push({
            stage: "Camoufox",
            depsEnv: snapshotDebugEnv(deps.env),
            processEnv: snapshotDebugEnv(process.env),
          });
          return asBrowser(browser);
        };

        const launched = await launchBrowser(deps);
        await launched.close();

        const emptySnapshot = emptyDebugEnvSnapshot();
        expect(observed).toStrictEqual([
          { stage: "loadLauncher", depsEnv: emptySnapshot, processEnv: emptySnapshot },
          { stage: "launchOptions", depsEnv: emptySnapshot, processEnv: emptySnapshot },
          { stage: "Camoufox", depsEnv: emptySnapshot, processEnv: emptySnapshot },
        ]);
        const camoufoxCall = deps.fakeLauncher.camoufoxCalls[0] as {
          from_options: { env: Record<string, unknown> };
        };
        expect(camoufoxCall.from_options.env).toStrictEqual({ DISPLAY: ":100" });
        expect(snapshotDebugEnv(deps.env)).toStrictEqual({
          PWDEBUG: "1",
          npm_config_pwdebug: "1",
          npm_package_config_pwdebug: "1",
        });
        expect(snapshotDebugEnv(process.env)).toStrictEqual({
          PWDEBUG: "1",
          npm_config_pwdebug: "1",
          npm_package_config_pwdebug: "1",
        });
      },
    );
  });

  it("restores PWDEBUG when launchBrowser fails", async () => {
    deps.findExecutable = () => undefined;
    await withProcessEnv({ PWDEBUG: "1" }, async () => {
      deps.env.PWDEBUG = "1";
      let processEnvAtLaunch: string | undefined = "sentinel";
      deps.fakeLauncher.camoufoxImpl = async () => {
        processEnvAtLaunch = process.env.PWDEBUG;
        throw new Error("launch failed");
      };

      await expect(launchBrowser(deps)).rejects.toThrow("launch failed");

      expect(processEnvAtLaunch).toBeUndefined();
      expect(deps.env.PWDEBUG).toBe("1");
      expect(process.env.PWDEBUG).toBe("1");
    });
  });

  it("leaves PWDEBUG unset after launchBrowser when it was not set", async () => {
    deps.findExecutable = () => undefined;
    await withProcessEnv({ PWDEBUG: undefined }, async () => {
      delete deps.env.PWDEBUG;

      const launched = await launchBrowser(deps);
      await launched.close();

      expect("PWDEBUG" in deps.env).toBe(false);
      expect("PWDEBUG" in process.env).toBe(false);
    });
  });

  it("keeps PWDEBUG suppressed across concurrent launches until every launch finishes", async () => {
    deps.findExecutable = () => undefined;
    await withProcessEnv({ PWDEBUG: "1" }, async () => {
      deps.env.PWDEBUG = "1";
      let releaseSecondLaunchOptions = (): void => {};
      let launchOptionsCount = 0;
      const baseLaunchOptions = deps.fakeLauncher.launchOptionsImpl;
      deps.fakeLauncher.launchOptionsImpl = async (options) => {
        launchOptionsCount += 1;
        if (launchOptionsCount === 2) {
          await new Promise<void>((resolve) => {
            releaseSecondLaunchOptions = resolve;
          });
        }
        return baseLaunchOptions(options);
      };
      const seenAtCamoufox: {
        depsPwdebug: string | undefined;
        processPwdebug: string | undefined;
      }[] = [];
      deps.fakeLauncher.camoufoxImpl = async () => {
        seenAtCamoufox.push({
          depsPwdebug: deps.env.PWDEBUG,
          processPwdebug: process.env.PWDEBUG,
        });
        return asBrowser(browser);
      };

      const firstLaunch = launchBrowser(deps);
      const secondLaunch = launchBrowser(deps);
      const first = await firstLaunch;
      expect(deps.env.PWDEBUG).toBeUndefined();
      expect(process.env.PWDEBUG).toBeUndefined();

      releaseSecondLaunchOptions();
      const second = await secondLaunch;

      expect(seenAtCamoufox).toStrictEqual([
        { depsPwdebug: undefined, processPwdebug: undefined },
        { depsPwdebug: undefined, processPwdebug: undefined },
      ]);
      expect(deps.env.PWDEBUG).toBe("1");
      expect(process.env.PWDEBUG).toBe("1");
      await Promise.all([first.close(), second.close()]);
    });
  });

  describe("close", () => {
    it("closes the browser, stops the virtual display, and is safe to call again", async () => {
      const launched = await launchUntilReady();

      await Promise.all([launched.close(), launched.close()]);
      await launched.close();

      expect({
        closeCalls: browser.closeCalls,
        killSignals: lastSpawned(deps).killSignals,
      }).toStrictEqual({ closeCalls: 1, killSignals: ["SIGTERM"] });
    });

    it("still stops the virtual display and does not throw when the browser cannot be closed", async () => {
      browser.closeImpl = () =>
        Promise.reject(new Error("Target page, context or browser has been closed"));
      const launched = await launchUntilReady();

      await expect(launched.close()).resolves.toBeUndefined();

      expect(deps.fakeStderr.chunks).toStrictEqual([
        "stealthserp: failed to close the browser: Target page, context or browser has been closed\n",
      ]);
      expect(lastSpawned(deps).killSignals).toStrictEqual(["SIGTERM"]);
    });

    it("resolves even when Xvfb's lock cannot be removed", async () => {
      deps.removeFile = () => {
        throw new Error("permission denied");
      };
      const launched = await launchUntilReady();

      await expect(launched.close()).resolves.toBeUndefined();

      expect(lastSpawned(deps).hasExited).toBe(true);
      expect(deps.fakeStderr.chunks).toStrictEqual([
        "stealthserp: failed to stop Xvfb on display :100: permission denied\n",
      ]);
    });

    it("does not clean up again when a signal arrives after close()", async () => {
      const launched = await launchUntilReady();
      await launched.close();

      deps.fakeSignals.send("SIGINT");
      await waitForMicrotasks();

      expect({
        closeCalls: browser.closeCalls,
        killSignals: lastSpawned(deps).killSignals,
        exitCodes: deps.fakeSignals.exitCodes,
      }).toStrictEqual({
        closeCalls: 1,
        killSignals: ["SIGTERM"],
        exitCodes: [130],
      });
    });
  });

  describe("signals", () => {
    it.each`
      signal       | exitCode | scenario
      ${"SIGINT"}  | ${130}   | ${"Ctrl-C"}
      ${"SIGHUP"}  | ${129}   | ${"a closed terminal"}
      ${"SIGTERM"} | ${143}   | ${"a termination request"}
    `(
      "closes the browser and Xvfb, then exits with $exitCode on $scenario",
      async ({ signal, exitCode }) => {
        await launchUntilReady();

        const exits = observeExit();
        deps.fakeSignals.send(signal);
        await waitForMicrotasks();

        expect(exits).toStrictEqual([{ exitCode, browserClosed: true, displayExited: true }]);
      },
    );

    it("rejects interrupted when a signal arrives, and keeps it pending before that", async () => {
      const launched = await launchUntilReady();

      expect(isPending(launched.interrupted)).toBe(true);

      deps.fakeSignals.send("SIGINT");
      await waitForMicrotasks();

      await expect(launched.interrupted).rejects.toThrow("Interrupted by a signal");
    });

    it("exits before the flow resumes from close() after a signal", async () => {
      const launched = await launchUntilReady();
      let isExitedWhenFlowResumed = false;

      deps.fakeSignals.send("SIGTERM");
      await launched.close().then(() => {
        isExitedWhenFlowResumed = deps.fakeSignals.exitCodes.length > 0;
      });

      expect(isExitedWhenFlowResumed).toBe(true);
    });

    it("closes a browser that is still starting and waits for Xvfb to exit", async () => {
      deps.fakeLauncher.camoufoxImpl = async () => {
        await sleep(100);
        return asBrowser(browser);
      };
      const launching = launchBrowser(deps);
      const rejection = expect(launching).rejects.toThrow("interrupted by a signal");
      await settleUntilXvfbIsSpawned(deps);
      makeXvfbReady(deps, lastSpawned(deps), FIRST_DISPLAY_NUMBER);
      await vi.advanceTimersByTimeAsync(20);
      expect(deps.fakeLauncher.camoufoxCalls).toHaveLength(1);

      const exits = observeExit();
      deps.fakeSignals.send("SIGTERM");
      expect(exits).toStrictEqual([]);
      await vi.advanceTimersByTimeAsync(100);
      await rejection;

      expect(exits).toStrictEqual([{ exitCode: 143, browserClosed: true, displayExited: true }]);
    });

    it("waits for an in-progress close, including forced Xvfb shutdown, before exiting", async () => {
      browser.closeImpl = () => sleep(6_000);
      const launched = await launchUntilReady();
      const display = lastSpawned(deps);
      display.ignoreSigterm = true;
      const exits = observeExit();
      const closing = launched.close();
      await vi.advanceTimersByTimeAsync(1);
      deps.fakeSignals.send("SIGINT");
      deps.fakeSignals.send("SIGTERM");
      await vi.advanceTimersByTimeAsync(8_000);

      expect(browser.hasClosed).toBe(true);
      expect(display.hasExited).toBe(false);
      expect(exits).toStrictEqual([]);
      await vi.advanceTimersByTimeAsync(1_000);
      await closing;

      expect(display.killSignals).toStrictEqual(["SIGTERM", "SIGKILL"]);
      expect(exits).toStrictEqual([{ exitCode: 130, browserClosed: true, displayExited: true }]);
    });

    it("stops Xvfb even if Playwright never reports completion of browser cleanup", async () => {
      browser.closeImpl = () => new Promise<void>(() => {});
      await launchUntilReady();
      const exits = observeExit();

      deps.fakeSignals.send("SIGINT");
      await vi.advanceTimersByTimeAsync(35_020);

      expect(exits).toStrictEqual([{ exitCode: 130, browserClosed: false, displayExited: true }]);
      expect(deps.fakeStderr.chunks).toStrictEqual([
        "stealthserp: failed to close the browser: the browser did not close within 35 seconds\n",
      ]);
    });

    function observeExit() {
      const display = lastSpawned(deps);
      const exits: { exitCode: number; browserClosed: boolean; displayExited: boolean }[] = [];
      deps.fakeSignals.onExit = (exitCode) => {
        exits.push({
          exitCode,
          browserClosed: browser.hasClosed,
          displayExited: display.hasExited,
        });
      };
      return exits;
    }
  });

  async function launchUntilReady(): Promise<LaunchedBrowser> {
    const launching = launchBrowser(deps);
    await settleUntilXvfbIsSpawned(deps);
    makeXvfbReady(deps, lastSpawned(deps), FIRST_DISPLAY_NUMBER);
    await vi.advanceTimersByTimeAsync(20);
    return launching;
  }

  function launcherOptions(): LauncherCall {
    return deps.fakeLauncher.launchOptionsCalls[0] as LauncherCall;
  }

  function browserLaunchTimeout(): number {
    const call = deps.fakeLauncher.camoufoxCalls[0] as { from_options: { timeout: number } };
    return call.from_options.timeout;
  }
});

describe("prepareLaunch", () => {
  let deps: FakeDeps;

  beforeEach(() => {
    vi.useFakeTimers();
    deps = createFakeDeps();
    deps.executables.add(CACHED_BINARY);
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it("returns Playwright launch options from the official launcher with the remaining time budget", async () => {
    const preparation = await prepareUntilReady();

    expect(deps.fakeLauncher.launchOptionsCalls).toStrictEqual([
      {
        headless: false,
        virtual_display: ":100",
        executable_path: CACHED_BINARY,
        timeout: LAUNCH_TIMEOUT_MS,
        handleSIGINT: false,
        handleSIGTERM: false,
        handleSIGHUP: false,
      },
    ]);
    const { timeout, ...launchOptions } = preparation.launchOptions;
    expect(launchOptions).toStrictEqual({
      executablePath: CACHED_BINARY,
      args: [],
      env: {},
      firefoxUserPrefs: {},
      headless: false,
      handleSIGINT: false,
      handleSIGTERM: false,
      handleSIGHUP: false,
    });
    expect(timeout).toBeGreaterThan(0);
    expect(timeout).toBeLessThanOrEqual(LAUNCH_TIMEOUT_MS);
    expect({
      displayMode: preparation.displayMode,
      displayName: preparation.display?.displayName,
      hasStop: typeof preparation.stop === "function",
    }).toStrictEqual({
      displayMode: "virtual",
      displayName: ":100",
      hasStop: true,
    });
  });

  it("passes only the remaining shared launch budget after a long installation", async () => {
    simulateLongDownload(deps, 1_000, 2_000);
    const preparing = prepareLaunch(deps);
    await vi.advanceTimersByTimeAsync(DOWNLOAD_TIME_MS + 1_100);
    makeXvfbReady(deps, lastSpawned(deps), FIRST_DISPLAY_NUMBER);
    await vi.advanceTimersByTimeAsync(2_020);
    const preparation = await preparing;

    expect(preparation.launchOptions.timeout).toBe(56_890);
    await preparation.stop();
  });

  it("excludes a managed-cache reinstall from the launch budget and redirects its stdout to stderr", async () => {
    simulateLongDownload(deps, 1_000, 2_000, "outdated");
    const install = vi.fn(async () => {
      deps.stdout.write("Downloading updated Camoufox\n");
      await sleep(DOWNLOAD_TIME_MS);
    });
    deps.fakeLauncher.installImpl = install;
    const preparing = prepareLaunch(deps);
    await vi.advanceTimersByTimeAsync(DOWNLOAD_TIME_MS + 1_100);
    makeXvfbReady(deps, lastSpawned(deps), FIRST_DISPLAY_NUMBER);
    await vi.advanceTimersByTimeAsync(2_020);
    const preparation = await preparing;

    expect(install).toHaveBeenCalledOnce();
    expect(preparation.launchOptions.timeout).toBe(56_890);
    expect(deps.fakeStdout.chunks).toStrictEqual([]);
    expect(deps.fakeStderr.chunks).toStrictEqual(["Downloading updated Camoufox\n"]);
    await preparation.stop();
  });

  it("fails when option generation exceeds the remaining budget after a managed-cache reinstall", async () => {
    simulateLongDownload(deps, 1_000, 59_500, "outdated");
    deps.findExecutable = () => undefined;
    const preparing = prepareLaunch(deps);

    await Promise.all([
      expect(preparing).rejects.toThrow("Browser launch timed out after 60 seconds"),
      vi.advanceTimersByTimeAsync(DOWNLOAD_TIME_MS + LAUNCH_TIMEOUT_MS),
    ]);
  });

  it("strips PWDEBUG before loadLauncher through launchOptions, omits it from launchOptions.env, and restores it", async () => {
    deps.platform = "darwin";
    await withProcessEnv(
      { PWDEBUG: "1", npm_config_pwdebug: "1", npm_package_config_pwdebug: "1" },
      async () => {
        deps.env.PWDEBUG = "1";
        deps.env.npm_config_pwdebug = "1";
        deps.env.npm_package_config_pwdebug = "1";
        const observed: {
          stage: string;
          depsEnv: DebugEnvSnapshot;
          processEnv: DebugEnvSnapshot;
        }[] = [];
        const loadLauncher = deps.loadLauncher.bind(deps);
        deps.loadLauncher = async () => {
          observed.push({
            stage: "loadLauncher",
            depsEnv: snapshotDebugEnv(deps.env),
            processEnv: snapshotDebugEnv(process.env),
          });
          return loadLauncher();
        };
        const baseLaunchOptions = deps.fakeLauncher.launchOptionsImpl;
        deps.fakeLauncher.launchOptionsImpl = async (options) => {
          observed.push({
            stage: "launchOptions",
            depsEnv: snapshotDebugEnv(deps.env),
            processEnv: snapshotDebugEnv(process.env),
          });
          const resolved = await baseLaunchOptions(options);
          return {
            ...resolved,
            env: {
              DISPLAY: ":100",
              PWDEBUG: "1",
              npm_config_pwdebug: "1",
              npm_package_config_pwdebug: "1",
            },
          };
        };

        const preparation = await prepareLaunch(deps);
        await preparation.stop();

        const emptySnapshot = emptyDebugEnvSnapshot();
        expect(observed).toStrictEqual([
          { stage: "loadLauncher", depsEnv: emptySnapshot, processEnv: emptySnapshot },
          { stage: "launchOptions", depsEnv: emptySnapshot, processEnv: emptySnapshot },
        ]);
        expect(preparation.launchOptions.env).toStrictEqual({ DISPLAY: ":100" });
        expect(snapshotDebugEnv(deps.env)).toStrictEqual({
          PWDEBUG: "1",
          npm_config_pwdebug: "1",
          npm_package_config_pwdebug: "1",
        });
        expect(snapshotDebugEnv(process.env)).toStrictEqual({
          PWDEBUG: "1",
          npm_config_pwdebug: "1",
          npm_package_config_pwdebug: "1",
        });
      },
    );
  });

  it("restores PWDEBUG when prepareLaunch fails", async () => {
    deps.platform = "darwin";
    await withProcessEnv({ PWDEBUG: "1" }, async () => {
      deps.env.PWDEBUG = "1";
      deps.fakeLauncher.launchOptionsImpl = () => Promise.reject(new Error("options failed"));

      await expect(prepareLaunch(deps)).rejects.toThrow("options failed");

      expect(deps.env.PWDEBUG).toBe("1");
      expect(process.env.PWDEBUG).toBe("1");
    });
  });

  it("restores PWDEBUG when prepareLaunch is aborted during launchOptions", async () => {
    deps.platform = "darwin";
    await withProcessEnv({ PWDEBUG: "1" }, async () => {
      deps.env.PWDEBUG = "1";
      deps.fakeLauncher.launchOptionsImpl = () => new Promise(() => {});
      const abort = new AbortController();
      const preparing = prepareLaunch(deps, abort.signal);
      await waitForMicrotasks();

      expect(deps.env.PWDEBUG).toBeUndefined();
      expect(process.env.PWDEBUG).toBeUndefined();

      abort.abort(new Error("Options cancelled"));

      await expect(preparing).rejects.toBe(abort.signal.reason);
      expect(deps.env.PWDEBUG).toBe("1");
      expect(process.env.PWDEBUG).toBe("1");
    });
  });

  it("resolves and reports a one-line warning when Xvfb's lock cannot be removed", async () => {
    deps.removeFile = () => {
      throw new Error("permission denied\nlock file");
    };
    const preparation = await prepareUntilReady();

    await expect(preparation.stop()).resolves.toBeUndefined();

    expect(lastSpawned(deps).hasExited).toBe(true);
    expect(deps.fakeStderr.chunks).toStrictEqual([
      "stealthserp: failed to stop Xvfb on display :100: permission denied lock file\n",
    ]);
  });

  it("asks for a headless browser on macOS", async () => {
    deps.platform = "darwin";

    const preparation = await prepareLaunch(deps);

    expect(deps.fakeLauncher.launchOptionsCalls).toStrictEqual([
      {
        headless: true,
        executable_path: CACHED_BINARY,
        timeout: LAUNCH_TIMEOUT_MS,
        handleSIGINT: false,
        handleSIGTERM: false,
        handleSIGHUP: false,
      },
    ]);
    expect(preparation.launchOptions).toStrictEqual({
      executablePath: CACHED_BINARY,
      args: [],
      env: {},
      firefoxUserPrefs: {},
      headless: true,
      timeout: LAUNCH_TIMEOUT_MS,
      handleSIGINT: false,
      handleSIGTERM: false,
      handleSIGHUP: false,
    });
    expect(preparation.display).toBeUndefined();
  });

  it("sends the launcher's stdout output to stderr", async () => {
    deps.fakeLauncher.launchOptionsImpl = async () => {
      deps.stdout.write("Downloading package: camoufox.zip\n");
      return {};
    };

    await prepareUntilReady();

    expect(deps.fakeStdout.chunks).toStrictEqual([]);
    expect(deps.fakeStderr.chunks).toStrictEqual(["Downloading package: camoufox.zip\n"]);
  });

  it("stops the virtual display and rethrows when the launcher fails", async () => {
    deps.fakeLauncher.launchOptionsImpl = () => Promise.reject(new Error("fonts.conf not found"));
    const preparing = prepareLaunch(deps);
    const rejection = expect(preparing).rejects.toThrow("fonts.conf not found");
    await settleUntilXvfbIsSpawned(deps);
    makeXvfbReady(deps, lastSpawned(deps), FIRST_DISPLAY_NUMBER);
    await vi.advanceTimersByTimeAsync(20);

    await rejection;

    expect(lastSpawned(deps).killSignals).toStrictEqual(["SIGTERM"]);
  });

  it("fails after 60 seconds and stops the virtual display when the launcher does not answer", async () => {
    deps.fakeLauncher.launchOptionsImpl = () => new Promise(() => {});
    const preparing = prepareLaunch(deps);
    const rejection = expect(preparing).rejects.toThrow(
      "Browser launch timed out after 60 seconds",
    );
    await settleUntilXvfbIsSpawned(deps);
    makeXvfbReady(deps, lastSpawned(deps), FIRST_DISPLAY_NUMBER);

    await vi.advanceTimersByTimeAsync(LAUNCH_TIMEOUT_MS + 100);
    await rejection;

    expect(lastSpawned(deps).killSignals).toStrictEqual(["SIGTERM"]);
  });

  it("does not load the launcher if preparation is already aborted", async () => {
    const loadLauncher = vi.spyOn(deps, "loadLauncher");
    const reason = new Error("Prepare cancelled");

    await expect(prepareLaunch(deps, AbortSignal.abort(reason))).rejects.toBe(reason);
    expect(loadLauncher).not.toHaveBeenCalled();
    expect(deps.spawned).toEqual([]);
  });

  it("aborts while the launcher import is pending without waiting for the launch deadline", async () => {
    const abort = new AbortController();
    deps.loadLauncher = () => new Promise(() => {});
    const preparing = prepareLaunch(deps, abort.signal);

    abort.abort(new Error("Import cancelled"));

    await expect(preparing).rejects.toBe(abort.signal.reason);
    expect(deps.spawned).toEqual([]);
    expect(vi.getTimerCount()).toBe(0);
  });

  it.each`
    state         | scenario
    ${"missing"}  | ${"an initial download"}
    ${"outdated"} | ${"a managed-cache reinstall"}
  `(
    "returns on abort during $scenario without waiting for installation or starting Xvfb",
    async ({ state }: { state: ManagedInstallState }) => {
      simulateLongDownload(deps, 0, 0, state);
      const install = vi.fn(deps.fakeLauncher.installImpl);
      deps.fakeLauncher.installImpl = install;
      const abort = new AbortController();
      const preparing = prepareLaunch(deps, abort.signal);
      await vi.advanceTimersByTimeAsync(20);
      expect(install).toHaveBeenCalledOnce();
      expect(deps.fakeLauncher.managedInstallState).toBe(state);

      abort.abort(new Error("Download cancelled"));

      await expect(preparing).rejects.toBe(abort.signal.reason);
      expect(deps.fakeLauncher.managedInstallState).toBe(state);
      expect(deps.spawned).toEqual([]);
      await vi.advanceTimersByTimeAsync(DOWNLOAD_TIME_MS);
      expect(deps.spawned).toEqual([]);
    },
  );

  it("waits for a starting Xvfb to exit before rejecting on abort", async () => {
    const abort = new AbortController();
    const preparing = prepareLaunch(deps, abort.signal);
    await settleUntilXvfbIsSpawned(deps);
    const xvfb = lastSpawned(deps);
    xvfb.ignoreSigterm = true;
    const reason = new Error("Display cancelled");
    const rejected = expect(preparing).rejects.toBe(reason);
    const settled = vi.fn();
    void preparing.then(settled, settled);

    abort.abort(reason);
    await vi.advanceTimersByTimeAsync(20);

    expect(xvfb.killSignals).toEqual(["SIGTERM"]);
    expect(settled).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(3_000);
    await rejected;
    expect(xvfb.killSignals).toEqual(["SIGTERM", "SIGKILL"]);
    expect(xvfb.hasExited).toBe(true);
    expect(deps.fakeLauncher.launchOptionsCalls).toEqual([]);
  });

  it("stops the ready Xvfb when option generation is interrupted", async () => {
    const abort = new AbortController();
    deps.fakeLauncher.launchOptionsImpl = () => new Promise(() => {});
    const preparing = prepareLaunch(deps, abort.signal);
    await settleUntilXvfbIsSpawned(deps);
    const xvfb = lastSpawned(deps);
    makeXvfbReady(deps, xvfb, FIRST_DISPLAY_NUMBER);
    await vi.advanceTimersByTimeAsync(20);
    expect(deps.fakeLauncher.launchOptionsCalls).toHaveLength(1);

    abort.abort(new Error("Options cancelled"));

    await expect(preparing).rejects.toBe(abort.signal.reason);
    expect(xvfb.killSignals).toEqual(["SIGTERM"]);
    expect(xvfb.hasExited).toBe(true);
  });

  it("stop() stops the virtual display and is safe to call again", async () => {
    const preparation = await prepareUntilReady();

    await Promise.all([preparation.stop(), preparation.stop()]);
    await preparation.stop();

    expect(lastSpawned(deps).killSignals).toStrictEqual(["SIGTERM"]);
  });

  async function prepareUntilReady() {
    const preparing = prepareLaunch(deps);
    await settleUntilXvfbIsSpawned(deps);
    makeXvfbReady(deps, lastSpawned(deps), FIRST_DISPLAY_NUMBER);
    await vi.advanceTimersByTimeAsync(20);
    return preparing;
  }
});

interface LauncherCall {
  headless: boolean;
  virtual_display?: string;
  executable_path?: string;
  timeout: number;
  handleSIGINT: boolean;
  handleSIGTERM: boolean;
  handleSIGHUP: boolean;
}

function simulateLongDownload(
  deps: FakeDeps,
  importTimeMs: number,
  fingerprintTimeMs: number,
  state: ManagedInstallState = "missing",
): void {
  deps.executables.clear();
  deps.fakeLauncher.managedInstallState = state;
  deps.fakeLauncher.installImpl = () => sleep(DOWNLOAD_TIME_MS);
  const loadLauncher = deps.loadLauncher.bind(deps);
  deps.loadLauncher = async () => {
    await sleep(importTimeMs);
    return loadLauncher();
  };
  const launchOptions = deps.fakeLauncher.launchOptionsImpl;
  deps.fakeLauncher.launchOptionsImpl = async (options) => {
    await sleep(fingerprintTimeMs);
    return launchOptions(options);
  };
}

type DebugEnvSnapshot = Record<(typeof PLAYWRIGHT_DEBUG_KEYS)[number], string | undefined>;

function emptyDebugEnvSnapshot(): DebugEnvSnapshot {
  return {
    PWDEBUG: undefined,
    npm_config_pwdebug: undefined,
    npm_package_config_pwdebug: undefined,
  };
}

function snapshotDebugEnv(env: NodeJS.ProcessEnv): DebugEnvSnapshot {
  return {
    PWDEBUG: env.PWDEBUG,
    npm_config_pwdebug: env.npm_config_pwdebug,
    npm_package_config_pwdebug: env.npm_package_config_pwdebug,
  };
}

async function withProcessEnv(
  overrides: Partial<DebugEnvSnapshot>,
  run: () => Promise<void>,
): Promise<void> {
  const previous = snapshotDebugEnv(process.env);
  for (const key of PLAYWRIGHT_DEBUG_KEYS) {
    if (!(key in overrides)) {
      continue;
    }
    const value = overrides[key];
    if (value === undefined) {
      delete process.env[key];
    } else {
      process.env[key] = value;
    }
  }
  try {
    await run();
  } finally {
    for (const key of PLAYWRIGHT_DEBUG_KEYS) {
      const value = previous[key];
      if (value === undefined) {
        delete process.env[key];
      } else {
        process.env[key] = value;
      }
    }
  }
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

async function settleUntilXvfbIsSpawned(deps: FakeDeps): Promise<void> {
  await waitForMicrotasks();
  lastSpawned(deps);
}

function waitForMicrotasks(): Promise<void> {
  return new Promise((resolve) => {
    process.nextTick(resolve);
  });
}
