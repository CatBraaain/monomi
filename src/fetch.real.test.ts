import { execFile } from "node:child_process";
import { once } from "node:events";
import { mkdirSync, mkdtempSync, readFileSync, rmSync } from "node:fs";
import { createServer } from "node:http";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { promisify } from "node:util";
import { describe, expect, it } from "vite-plus/test";

const CLI_ENTRY = fileURLToPath(new URL("../dist/cli.js", import.meta.url));
const REAL_BROWSER_TEST_TIMEOUT_MS = 90_000;
const COMMAND_TIMEOUT_MS = 80_000;
const runFile = promisify(execFile);
const runReal = process.env.STEALTHSERP_REAL_BROWSER === "1";

describe.skipIf(!runReal)("fetch with a real Camoufox", () => {
  it(
    "follows an HTTP 301 and outputs the final URL",
    async () => {
      const article = readFileSync(
        new URL("./fixtures/flow/article.html", import.meta.url),
        "utf8",
      );
      const stateRoot = process.env.XDG_STATE_HOME ?? tmpdir();
      mkdirSync(stateRoot, { recursive: true });
      const stateHome = mkdtempSync(join(stateRoot, "stealthserp-fetch-e2e-"));
      const server = createServer((request, response) => {
        if (request.url === "/redirect") {
          response.writeHead(301, { Location: "/article" }).end();
        } else if (request.url === "/article") {
          response.writeHead(200, { "Content-Type": "text/html; charset=utf-8" }).end(article);
        } else {
          response.writeHead(404).end();
        }
      });

      try {
        await once(server.listen(0, "127.0.0.1"), "listening");
        const address = server.address();
        if (!address || typeof address === "string")
          throw new Error("No HTTP server port assigned");
        expect(address.port < 9391 || address.port > 9999).toBe(true);
        const baseUrl = `http://127.0.0.1:${address.port}`;
        const command = runFile(process.execPath, [CLI_ENTRY, "fetch", `${baseUrl}/redirect`], {
          env: { ...process.env, XDG_STATE_HOME: stateHome },
          timeout: COMMAND_TIMEOUT_MS,
        });

        const { stdout } = await command;
        expect(command.child.exitCode).toBe(0);
        expect(stdout.split("\n")).toContain(`- URL: ${baseUrl}/article`);
      } finally {
        try {
          if (server.listening) await promisify(server.close.bind(server))();
        } finally {
          rmSync(stateHome, { recursive: true, force: true });
        }
      }
    },
    REAL_BROWSER_TEST_TIMEOUT_MS,
  );
});
