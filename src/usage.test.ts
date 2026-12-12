import { describe, expect, it } from "vite-plus/test";
import { formatUsage } from "./usage.js";

const FULL_USAGE = [
  'usage: stealthserp search "<query>" [--engine <name>] [--json]',
  "       stealthserp fetch <url>",
  "       stealthserp serve [--port <port>] [--playwright-core <path>]",
  "       stealthserp serve start [--port <port>] [--playwright-core <path>]",
  "       stealthserp serve stop [--port <port>]",
].join("\n");

describe("formatUsage", () => {
  it("prefixes the first line with 'usage: ' and the following lines with 7 spaces", () => {
    expect(formatUsage("full")).toBe(FULL_USAGE + "\n");
  });

  it("prints only the search line for search", () => {
    expect(formatUsage("search")).toBe(
      'usage: stealthserp search "<query>" [--engine <name>] [--json]\n',
    );
  });

  it("prints only the fetch line for fetch", () => {
    expect(formatUsage("fetch")).toBe("usage: stealthserp fetch <url>\n");
  });

  it("prints the serve, serve start, and serve stop lines for serve", () => {
    expect(formatUsage("serve")).toBe(
      [
        "usage: stealthserp serve [--port <port>] [--playwright-core <path>]",
        "       stealthserp serve start [--port <port>] [--playwright-core <path>]",
        "       stealthserp serve stop [--port <port>]",
      ].join("\n") + "\n",
    );
  });

  it.each(["search", "fetch", "serve"] as const)(
    "copies the %s usage lines from the full usage",
    (kind) => {
      const fullBodyLines = FULL_USAGE.split("\n").map(stripUsagePrefix);
      const partialBodyLines = formatUsage(kind).split("\n").filter(Boolean).map(stripUsagePrefix);

      expect(fullBodyLines).toEqual(expect.arrayContaining(partialBodyLines));
    },
  );
});

function stripUsagePrefix(line: string): string {
  return line.replace(/^(usage: | {7})/, "");
}
