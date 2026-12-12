export type UsageKind = "full" | "search" | "fetch" | "serve";

const USAGE_PREFIX = "usage: ";
const CONTINUATION_INDENT = "       ";

const SEARCH_USAGE_LINES = ['stealthserp search "<query>" [--engine <name>] [--json]'];
const FETCH_USAGE_LINES = ["stealthserp fetch <url>"];
const SERVE_USAGE_LINES = [
  "stealthserp serve [--port <port>] [--playwright-core <path>]",
  "stealthserp serve start [--port <port>] [--playwright-core <path>]",
  "stealthserp serve stop [--port <port>]",
];

const FULL_USAGE_LINES = [...SEARCH_USAGE_LINES, ...FETCH_USAGE_LINES, ...SERVE_USAGE_LINES];

export function formatUsage(kind: UsageKind): string {
  const [firstLine, ...restLines] = selectUsageLines(kind);
  const lines = [USAGE_PREFIX + firstLine, ...restLines.map((line) => CONTINUATION_INDENT + line)];
  return lines.join("\n") + "\n";
}

function selectUsageLines(kind: UsageKind): readonly string[] {
  switch (kind) {
    case "full":
      return FULL_USAGE_LINES;
    case "search":
      return SEARCH_USAGE_LINES;
    case "fetch":
      return FETCH_USAGE_LINES;
    case "serve":
      return SERVE_USAGE_LINES;
  }
}
