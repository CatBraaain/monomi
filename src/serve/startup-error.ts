import { readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { hasCode, type StatePaths } from "./state.js";

export const STARTUP_ID_ENV = "STEALTHSERP_SERVE_STARTUP_ID";
const MARKED_ERROR_PREFIX = `stealthserp: startup error ${STARTUP_ID_ENV}=`;

export function startupErrorPath(
  paths: StatePaths,
  attemptId: string | undefined,
): string | undefined {
  if (!attemptId || !/^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/.test(attemptId)) {
    return undefined;
  }
  return join(paths.directory, `${attemptId}.error`);
}

export function reportStartupError(paths: StatePaths, attemptId: string, line: string): string {
  const errorPath = startupErrorPath(paths, attemptId);
  if (errorPath === undefined || writeStartupError(errorPath, line)) return line;
  return `${MARKED_ERROR_PREFIX}${attemptId}: ${line}`;
}

export function readStartupError(path: string): string | undefined {
  try {
    return readFileSync(path, "utf8").trim() || undefined;
  } catch (error) {
    if (error instanceof Error && "code" in error) return undefined;
    throw error;
  }
}

export function readMarkedStartupError(logPath: string, attemptId: string): string | undefined {
  const marker = `${MARKED_ERROR_PREFIX}${attemptId}: `;
  const markedLines = (readTextOrAbsent(logPath) ?? "").split("\n").flatMap((line) => {
    const start = line.indexOf(marker);
    return start === -1 ? [] : [line.slice(start + marker.length)];
  });
  return markedLines.at(-1)?.trim() || undefined;
}

function writeStartupError(path: string, line: string): boolean {
  try {
    writeFileSync(path, `${line}\n`, { flag: "wx", mode: 0o600 });
    return true;
  } catch (error) {
    if (!(error instanceof Error && "code" in error)) throw error;
    return false;
  }
}

function readTextOrAbsent(path: string): string | undefined {
  try {
    return readFileSync(path, "utf8");
  } catch (error) {
    if (hasCode(error, "ENOENT")) return undefined;
    throw error;
  }
}
