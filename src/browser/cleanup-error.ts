import type { OutputLike } from "./deps.js";

export function reportCleanupFailure(stderr: OutputLike, action: string, error: unknown): void {
  const reason = error instanceof Error ? error.message : String(error);
  const singleLine = reason.replace(/\s+/g, " ").trim();
  try {
    stderr.write(`stealthserp: failed to ${action}: ${singleLine}\n`);
  } catch {
    // A broken stderr must not interrupt cleanup.
  }
}
