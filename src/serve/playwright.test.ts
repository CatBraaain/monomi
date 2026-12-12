import { join, resolve } from "node:path";
import { pathToFileURL } from "node:url";
import { afterEach, describe, expect, it, vi } from "vite-plus/test";
import { CORE_NOT_FOUND, loadFirefox } from "./playwright.js";

afterEach(() => vi.unstubAllEnvs());

describe("client playwright-core lookup", () => {
  it("resolves playwright-core as a dependency of the real PATH entry", async () => {
    const deps = makeDeps();

    await expect(loadFirefox(undefined, deps)).resolves.toBe(firefox);
    expect(deps.realpath).toHaveBeenCalledWith(PATH_ENTRY);
    expect(deps.resolveFrom).toHaveBeenCalledWith(REAL_CLI, "playwright-core");
    expect(deps.importFrom).toHaveBeenCalledWith(pathToFileURL(CORE_ENTRY).href);
  });

  it("uses the explicit package directory without searching PATH", async () => {
    const deps = makeDeps();
    const override = "custom playwright-core";

    await expect(loadFirefox(override, deps)).resolves.toBe(firefox);
    expect(deps.readManifest).toHaveBeenCalledWith(resolve(override, "package.json"));
    expect(deps.importFrom).toHaveBeenCalledWith(pathToFileURL(resolve(override, "index.js")).href);
    expect(deps.isExecutable).not.toHaveBeenCalled();
    expect(deps.resolveFrom).not.toHaveBeenCalled();
  });

  it("reports a missing executable without importing the project dependency", async () => {
    const deps = makeDeps();
    deps.isExecutable.mockReturnValue(false);

    await expect(loadFirefox(undefined, deps)).rejects.toThrow(CORE_NOT_FOUND);
    expect(deps.importFrom).not.toHaveBeenCalled();
  });

  it("reports an unreadable override without falling back to PATH", async () => {
    const deps = makeDeps();
    deps.importFrom.mockRejectedValueOnce(new Error("ERR_MODULE_NOT_FOUND"));

    await expect(loadFirefox("missing", deps)).rejects.toThrow(CORE_NOT_FOUND);
    expect(deps.isExecutable).not.toHaveBeenCalled();
  });

  it("rejects a different package without importing its entry", async () => {
    const deps = makeDeps();
    deps.readManifest.mockReturnValueOnce('{"name":"other-package"}');

    await expect(loadFirefox("other-package", deps)).rejects.toThrow(CORE_NOT_FOUND);
    expect(deps.importFrom).not.toHaveBeenCalled();
  });

  it("rejects an unreadable package manifest without importing its entry", async () => {
    const deps = makeDeps();
    deps.readManifest.mockImplementationOnce(() => {
      throw new Error("ENOENT");
    });

    await expect(loadFirefox("missing-manifest", deps)).rejects.toThrow(CORE_NOT_FOUND);
    expect(deps.importFrom).not.toHaveBeenCalled();
  });

  it("rejects an import that does not provide firefox.launchServer()", async () => {
    const deps = makeDeps();
    deps.importFrom.mockResolvedValueOnce({ firefox: {} });

    await expect(loadFirefox("wrong-package", deps)).rejects.toThrow(CORE_NOT_FOUND);
  });

  it("hides PWDEBUG while importing playwright-core and restores it afterwards", async () => {
    vi.stubEnv("PWDEBUG", "1");
    vi.stubEnv("npm_config_pwdebug", "console");
    let observedPwDebug: string | undefined = "not-checked";
    let observedNpmConfigPwDebug: string | undefined = "not-checked";
    const deps = makeDeps();
    deps.importFrom.mockImplementationOnce(async () => {
      observedPwDebug = process.env.PWDEBUG;
      observedNpmConfigPwDebug = process.env.npm_config_pwdebug;
      return { default: { firefox } };
    });

    await expect(loadFirefox(undefined, deps)).resolves.toBe(firefox);
    expect(observedPwDebug).toBeUndefined();
    expect(observedNpmConfigPwDebug).toBeUndefined();
    expect(process.env.PWDEBUG).toBe("1");
    expect(process.env.npm_config_pwdebug).toBe("console");
  });

  it("restores PWDEBUG even when importing playwright-core fails", async () => {
    vi.stubEnv("PWDEBUG", "1");
    const deps = makeDeps();
    deps.importFrom.mockRejectedValueOnce(new Error("boom"));

    await expect(loadFirefox(undefined, deps)).rejects.toThrow(CORE_NOT_FOUND);
    expect(process.env.PWDEBUG).toBe("1");
  });

  it("leaves PWDEBUG unset when it was absent before loading playwright-core", async () => {
    delete process.env.PWDEBUG;
    const deps = makeDeps();

    await expect(loadFirefox(undefined, deps)).resolves.toBe(firefox);
    expect("PWDEBUG" in process.env).toBe(false);
  });
});

const BIN_DIRECTORY = resolve("bin");
const PATH_ENTRY = join(BIN_DIRECTORY, "playwright-cli");
const REAL_CLI = resolve("global", "node_modules", "@playwright", "cli", "playwright-cli.js");
const CORE_ENTRY = resolve("global", "node_modules", "playwright-core", "index.js");
const firefox = { launchServer: vi.fn() };

function makeDeps() {
  return {
    pathEnv: BIN_DIRECTORY,
    platform: "linux" as const,
    isExecutable: vi.fn((candidate: string) => candidate === PATH_ENTRY),
    realpath: vi.fn((_candidate: string) => REAL_CLI),
    resolveFrom: vi.fn((_entry: string, _specifier: string) => CORE_ENTRY),
    readManifest: vi.fn((_path: string) => '{"name":"playwright-core"}'),
    importFrom: vi.fn((_url: string): Promise<unknown> =>
      Promise.resolve({ default: { firefox } }),
    ),
  };
}
