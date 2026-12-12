import path from "node:path";
import { describe, expect, it } from "vite-plus/test";
import { resolveCamoufoxExecutable } from "./executable.js";
import { createFakeDeps } from "./test-doubles.js";

const INSTALL_DIR = "/home/me/.cache/camoufox";
const CACHED_BINARY = `${INSTALL_DIR}/camoufox-bin`;
const ENV_VARS = "CAMOUFOX_EXECUTABLE_PATH";

describe("resolveCamoufoxExecutable", () => {
  it("returns the absolute path from CAMOUFOX_EXECUTABLE_PATH", () => {
    const deps = createFakeDeps();
    const configuredPath = path.resolve("browsers/official/camoufox-bin");
    deps.env[ENV_VARS] = ` browsers/official/camoufox-bin `;
    deps.executables.add(configuredPath);

    expect(resolveCamoufoxExecutable(INSTALL_DIR, deps)).toBe(configuredPath);
  });

  it("prefers CAMOUFOX_EXECUTABLE_PATH over the cached browser", () => {
    const deps = createFakeDeps();
    deps.env[ENV_VARS] = "/opt/camoufox/camoufox-bin";
    deps.executables.add("/opt/camoufox/camoufox-bin");
    deps.executables.add(CACHED_BINARY);

    expect(resolveCamoufoxExecutable(INSTALL_DIR, deps)).toBe("/opt/camoufox/camoufox-bin");
  });

  it.each`
    value   | scenario
    ${""}   | ${"an empty value"}
    ${"  "} | ${"a whitespace-only value"}
  `("ignores $scenario in CAMOUFOX_EXECUTABLE_PATH", ({ value }) => {
    const deps = createFakeDeps();
    deps.env[ENV_VARS] = value;

    expect(resolveCamoufoxExecutable(INSTALL_DIR, deps)).toBeUndefined();
  });

  it("fails when CAMOUFOX_EXECUTABLE_PATH does not point to an executable file", () => {
    const deps = createFakeDeps();
    deps.env[ENV_VARS] = "/missing/camoufox-bin";

    expect(() => resolveCamoufoxExecutable(INSTALL_DIR, deps)).toThrow(
      "CAMOUFOX_EXECUTABLE_PATH does not point to an executable file: /missing/camoufox-bin",
    );
  });

  it("returns the symlink target of the cached camoufox-bin", () => {
    const deps = createFakeDeps();
    const symlinkTarget = "/home/me/.cache/camoufox/browsers/official/152.0.4-beta.30/camoufox-bin";
    deps.executables.add(CACHED_BINARY);
    deps.realpaths.set(CACHED_BINARY, symlinkTarget);

    expect(resolveCamoufoxExecutable(INSTALL_DIR, deps)).toBe(symlinkTarget);
  });

  it("returns a cached camoufox-bin even when it has no execute permission", () => {
    const deps = createFakeDeps();
    deps.files.set(CACHED_BINARY, "");

    expect(resolveCamoufoxExecutable(INSTALL_DIR, deps)).toBe(CACHED_BINARY);
  });

  it("leaves the lookup to the launcher when the cache has no camoufox-bin", () => {
    const deps = createFakeDeps();

    expect(resolveCamoufoxExecutable(INSTALL_DIR, deps)).toBeUndefined();
  });
});
