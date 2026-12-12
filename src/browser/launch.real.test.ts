import { execFileSync } from "node:child_process";
import { readFileSync } from "node:fs";
import { firefox, type Browser, type BrowserServer } from "playwright-core";
import { describe, expect, it } from "vite-plus/test";
import { nodeDeps } from "./deps.js";
import { type LaunchedBrowser, launchBrowser, prepareLaunch } from "./launch.js";

const isRealBrowserRun = process.env.STEALTHSERP_REAL_BROWSER === "1";
const EXAMPLE_URL = "https://example.com";
const REAL_BROWSER_TEST_TIMEOUT_MS = 90_000;

describe.skipIf(!isRealBrowserRun)("browser launch with a real Camoufox", () => {
  it(
    "opens a page headed on a virtual display and leaves no Xvfb, browser or display lock behind",
    async () => {
      const existingChildren = camoufoxChildren();
      const session = await launchBrowser();
      let title;
      let browserPid: number;
      try {
        browserPid = launchedCamoufoxPid(existingChildren);
        const context = await session.browser.newContext();
        const page = await context.newPage();
        await page.goto(EXAMPLE_URL, { timeout: 30_000, waitUntil: "domcontentloaded" });
        title = await page.title();
        await context.close();
      } finally {
        await session.close();
      }

      expect(session.displayMode).toBe("virtual");
      expect(title).toBe("Example Domain");
      expectLaunchCleanedUp(session, browserPid);
    },
    REAL_BROWSER_TEST_TIMEOUT_MS,
  );

  it.skipIf(process.platform !== "linux")(
    "lets Playwright force-kill an unresponsive Camoufox before stopping Xvfb",
    async () => {
      const existingChildren = camoufoxChildren();
      const session = await launchBrowser();
      let browserPid: number;
      try {
        browserPid = launchedCamoufoxPid(existingChildren);
        process.kill(browserPid, "SIGSTOP");
      } finally {
        await session.close();
      }
      expectLaunchCleanedUp(session, browserPid);
    },
    REAL_BROWSER_TEST_TIMEOUT_MS,
  );

  it(
    "launches two browsers at once on different display numbers",
    async () => {
      const [first, second] = await Promise.all([launchBrowser(), launchBrowser()]);
      const titles = [];
      try {
        for (const session of [first, second]) {
          const context = await session.browser.newContext();
          const page = await context.newPage();
          await page.goto(EXAMPLE_URL, { timeout: 30_000, waitUntil: "domcontentloaded" });
          titles.push(await page.title());
          await context.close();
        }
      } finally {
        await Promise.all([first.close(), second.close()]);
      }

      expect(first.display?.displayName).toBeDefined();
      expect(first.display?.displayName).not.toBe(second.display?.displayName);
      expect(titles).toStrictEqual(["Example Domain", "Example Domain"]);
    },
    REAL_BROWSER_TEST_TIMEOUT_MS * 2,
  );

  it(
    "writes nothing to stdout while the browser starts and stops",
    async () => {
      const stdoutChunks: string[] = [];
      const originalWrite = process.stdout.write.bind(process.stdout);
      process.stdout.write = ((chunk: string | Uint8Array) => {
        stdoutChunks.push(String(chunk));
        return originalWrite(chunk);
      }) as typeof process.stdout.write;
      try {
        const session = await launchBrowser();
        await session.close();
      } finally {
        process.stdout.write = originalWrite;
      }

      expect(stdoutChunks).toStrictEqual([]);
    },
    REAL_BROWSER_TEST_TIMEOUT_MS,
  );

  it(
    "starts headless when Xvfb is not on PATH",
    async () => {
      const deps = {
        ...nodeDeps,
        findExecutable: (name: string) =>
          name === "Xvfb" ? undefined : nodeDeps.findExecutable(name),
      };

      const session = await launchBrowser(deps);
      let title;
      try {
        const context = await session.browser.newContext();
        const page = await context.newPage();
        await page.goto(EXAMPLE_URL, { timeout: 30_000, waitUntil: "domcontentloaded" });
        title = await page.title();
        await context.close();
      } finally {
        await session.close();
      }

      expect(session.displayMode).toBe("headless");
      expect(session.display).toBeUndefined();
      expect(title).toBe("Example Domain");
    },
    REAL_BROWSER_TEST_TIMEOUT_MS,
  );

  it("fails within 60 seconds when CAMOUFOX_EXECUTABLE_PATH points to a missing file", async () => {
    const deps = {
      ...nodeDeps,
      env: { ...process.env, CAMOUFOX_EXECUTABLE_PATH: "/nonexistent/camoufox-bin" },
    };

    await expect(launchBrowser(deps)).rejects.toThrow(
      "CAMOUFOX_EXECUTABLE_PATH does not point to an executable file: /nonexistent/camoufox-bin",
    );
  }, 60_000);

  it(
    "uses prepared options to launch and connect with stealthserp's playwright-core dependency",
    async () => {
      const preparation = await prepareLaunch();
      let server: BrowserServer | undefined;
      let serverBrowser: Browser | undefined;
      try {
        server = await firefox.launchServer({
          ...preparation.launchOptions,
          wsPath: "stealthserp-check",
        });
        serverBrowser = await firefox.connect(server.wsEndpoint());
        const page = await serverBrowser.newPage();
        await page.goto(EXAMPLE_URL, { timeout: 30_000, waitUntil: "domcontentloaded" });
        expect(await page.title()).toBe("Example Domain");
      } finally {
        await serverBrowser?.close();
        await server?.close();
        await preparation.stop();
      }

      expect(preparation.displayMode).toBe("virtual");
      expect(preparation.launchOptions.headless).toBe(false);
      expect(preparation.launchOptions.executablePath).toBeTruthy();
    },
    REAL_BROWSER_TEST_TIMEOUT_MS,
  );
});

function camoufoxChildren(): string[] {
  return listProcesses("[c]amoufox-bin", ["-P", String(process.pid)]);
}

function launchedCamoufoxPid(existingChildren: string[]): number {
  const newChildren = camoufoxChildren().filter((child) => !existingChildren.includes(child));
  expect(newChildren).toHaveLength(1);
  const pid = Number.parseInt(newChildren[0] ?? "", 10);
  expect(pid).toBeGreaterThan(0);
  return pid;
}

function expectLaunchCleanedUp(session: LaunchedBrowser, browserPid: number): void {
  const display = session.display;
  if (display?.pid === undefined) throw new Error("Expected the launch to have an Xvfb process");
  expect(listProcesses("[c]amoufox-bin", ["-g", String(browserPid)])).toEqual([]);
  expect(listProcesses("[X]vfb", ["-g", String(display.pid)])).toEqual([]);
  expect(displayLockOwner(display.displayNumber)).not.toBe(display.pid);
}

function displayLockOwner(displayNumber: number): number | undefined {
  try {
    return Number(readFileSync(`/tmp/.X${displayNumber}-lock`, "utf8").trim());
  } catch (error) {
    if (error instanceof Error && "code" in error && error.code === "ENOENT") return undefined;
    throw error;
  }
}

function listProcesses(pattern: string, options: string[] = []): string[] {
  try {
    return execFileSync("pgrep", [...options, "-af", pattern], { encoding: "utf8" })
      .split("\n")
      .filter(Boolean);
  } catch (error) {
    if (error instanceof Error && "status" in error && error.status === 1) return [];
    throw error;
  }
}
