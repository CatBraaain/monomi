import type { BrowserServer } from "playwright-core";
import { describe, expect, it, vi } from "vite-plus/test";
import { closeServer } from "./close.js";

describe("closing Playwright browser server", () => {
  it("resolves as closed without calling kill when close succeeds", async () => {
    const server = makeServer();

    await expect(closeServer(server)).resolves.toEqual({ closed: true });
    expect(server.close).toHaveBeenCalledOnce();
    expect(server.kill).not.toHaveBeenCalled();
  });

  it("falls back to kill when close rejects", async () => {
    const server = makeServer();
    server.close.mockRejectedValueOnce(new Error("close failed"));

    await expect(closeServer(server)).resolves.toEqual({ closed: true });
    expect(server.kill).toHaveBeenCalledOnce();
  });

  it("falls back to kill when close times out", async () => {
    const server = makeServer();
    server.close.mockImplementationOnce(() => new Promise(() => {}));

    await expect(closeServer(server, { closeMs: 10, killMs: 50 })).resolves.toEqual({
      closed: true,
    });
    expect(server.kill).toHaveBeenCalledOnce();
  });

  it("returns an unclosed result without throwing when kill rejects", async () => {
    const killError = new Error("kill refused");
    const server = makeServer();
    server.close.mockRejectedValueOnce(new Error("close failed"));
    server.kill.mockRejectedValueOnce(killError);

    await expect(closeServer(server)).resolves.toEqual({ closed: false, error: killError });
  });

  it("returns an unclosed result without throwing when kill throws synchronously", async () => {
    const killError = new Error("kill threw");
    const server = makeServer();
    server.close.mockRejectedValueOnce(new Error("close failed"));
    server.kill.mockImplementationOnce(() => {
      throw killError;
    });

    await expect(closeServer(server)).resolves.toEqual({ closed: false, error: killError });
  });

  it("returns an unclosed result without throwing when kill times out", async () => {
    const server = makeServer();
    server.close.mockImplementationOnce(() => new Promise(() => {}));
    server.kill.mockImplementationOnce(() => new Promise(() => {}));

    const result = await closeServer(server, { closeMs: 10, killMs: 10 });
    expect(result.closed).toBe(false);
    if (!result.closed) {
      expect(result.error).toBeInstanceOf(Error);
    }
  });
});

function makeServer() {
  return {
    close: vi.fn<() => Promise<void>>().mockResolvedValue(undefined),
    kill: vi.fn<() => Promise<void>>().mockResolvedValue(undefined),
  } as unknown as BrowserServer & {
    close: ReturnType<typeof vi.fn<() => Promise<void>>>;
    kill: ReturnType<typeof vi.fn<() => Promise<void>>>;
  };
}
