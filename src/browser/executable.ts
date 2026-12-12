import path from "node:path";
import { nodeDeps, type BrowserDeps } from "./deps.js";

const EXECUTABLE_PATH_ENV_VAR = "CAMOUFOX_EXECUTABLE_PATH";
const CACHE_BINARY_NAME = "camoufox-bin";

type ExecutableDeps = Pick<BrowserDeps, "env" | "fileExists" | "isExecutableFile" | "realpath">;

export function resolveCamoufoxExecutable(
  installDir: string,
  deps: ExecutableDeps = nodeDeps,
): string | undefined {
  const configuredPath = deps.env[EXECUTABLE_PATH_ENV_VAR]?.trim();
  if (configuredPath) {
    const executablePath = path.resolve(configuredPath);
    if (!deps.isExecutableFile(executablePath)) {
      throw new Error(
        `${EXECUTABLE_PATH_ENV_VAR} does not point to an executable file: ${executablePath}`,
      );
    }
    return executablePath;
  }
  const cachedBinaryPath = path.join(installDir, CACHE_BINARY_NAME);
  if (!deps.fileExists(cachedBinaryPath)) {
    return undefined;
  }
  return deps.realpath(cachedBinaryPath);
}
