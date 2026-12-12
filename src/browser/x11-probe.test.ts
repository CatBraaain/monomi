import { mkdtempSync, rmSync } from "node:fs";
import net from "node:net";
import os from "node:os";
import path from "node:path";
import { afterEach, beforeEach, describe, expect, it } from "vite-plus/test";
import { xServerAcceptsConnections } from "./x11-probe.js";

const X11_SETUP_SUCCEEDED = 1;
const X11_SETUP_FAILED = 0;

describe("xServerAcceptsConnections", () => {
  let socketDir: string;

  beforeEach(() => {
    socketDir = mkdtempSync(path.join(os.tmpdir(), "stealthserp-x11-probe-"));
  });

  afterEach(() => {
    rmSync(socketDir, { recursive: true, force: true });
  });

  it("returns true when an X server accepts the connection setup", async () => {
    const socketPath = path.join(socketDir, "X101");
    const server = await listen(socketPath, (socket) => {
      socket.once("data", () => socket.write(Buffer.from([X11_SETUP_SUCCEEDED])));
    });

    const isAccepted = await xServerAcceptsConnections(socketPath);

    expect(isAccepted).toBe(true);
    await close(server);
  });

  it("returns true when the X server refuses the connection setup", async () => {
    const socketPath = path.join(socketDir, "X102");
    const server = await listen(socketPath, (socket) => {
      socket.once("data", () => socket.write(Buffer.from([X11_SETUP_FAILED])));
    });

    const isAccepted = await xServerAcceptsConnections(socketPath);

    expect(isAccepted).toBe(true);
    await close(server);
  });

  it("returns false when nothing listens on the socket", async () => {
    const socketPath = path.join(socketDir, "X103");

    const isAccepted = await xServerAcceptsConnections(socketPath);

    expect(isAccepted).toBe(false);
  });

  it("returns false when the socket accepts the connection but nothing answers", async () => {
    const socketPath = path.join(socketDir, "X104");
    const server = await listen(socketPath, () => {});

    const isAccepted = await xServerAcceptsConnections(socketPath);

    expect(isAccepted).toBe(false);
    await close(server);
  }, 2_000);

  it.skipIf(process.platform !== "linux")(
    "reaches the abstract socket namespace when the path starts with a NUL byte",
    async () => {
      const abstractPath = `\0stealthserp-x11-probe-${process.pid}`;
      const server = await listen(abstractPath, (socket) => {
        socket.once("data", () => {
          socket.write(Buffer.from([X11_SETUP_SUCCEEDED]));
        });
      });

      const isAccepted = await xServerAcceptsConnections(abstractPath);

      expect(isAccepted).toBe(true);
      await close(server);
    },
  );
});

function listen(
  socketPath: string,
  onConnection: (socket: net.Socket) => void,
): Promise<TestServer> {
  return new Promise((resolve, reject) => {
    const connections = new Set<net.Socket>();
    const server = net.createServer((socket) => {
      connections.add(socket);
      socket.once("close", () => {
        connections.delete(socket);
      });
      onConnection(socket);
    });
    server.once("error", reject);
    server.listen(socketPath, () => {
      resolve({ server, connections });
    });
  });
}

async function close(testServer: TestServer): Promise<void> {
  for (const socket of testServer.connections) {
    socket.destroy();
  }
  await new Promise<void>((resolve) => {
    testServer.server.close(() => {
      resolve();
    });
  });
}

interface TestServer {
  readonly server: net.Server;
  readonly connections: Set<net.Socket>;
}
