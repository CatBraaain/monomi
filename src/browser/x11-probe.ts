import net from "node:net";

const CONNECTION_SETUP_REQUEST_LENGTH = 12;
const BYTE_ORDER_LITTLE_ENDIAN = 0x6c;
const X11_PROTOCOL_MAJOR_VERSION = 11;
const X11_SETUP_FAILED = 0;
const X11_SETUP_SUCCEEDED = 1;
const REPLY_TIMEOUT_MS = 1_000;

export function xServerAcceptsConnections(socketPath: string): Promise<boolean> {
  return new Promise((resolve) => {
    const socket = net.createConnection(socketPath);
    const finish = (isAccepted: boolean) => {
      socket.destroy();
      resolve(isAccepted);
    };
    socket.setTimeout(REPLY_TIMEOUT_MS, () => finish(false));
    socket.once("error", () => finish(false));
    socket.once("connect", () => {
      socket.write(createConnectionSetupRequest());
    });
    socket.once("data", (chunk: Buffer) => {
      finish(isSetupReply(chunk));
    });
  });
}

function createConnectionSetupRequest(): Buffer {
  const request = Buffer.alloc(CONNECTION_SETUP_REQUEST_LENGTH);
  request[0] = BYTE_ORDER_LITTLE_ENDIAN;
  request.writeUInt16LE(X11_PROTOCOL_MAJOR_VERSION, 2);
  return request;
}

function isSetupReply(chunk: Buffer): boolean {
  return chunk.length > 0 && (chunk[0] === X11_SETUP_SUCCEEDED || chunk[0] === X11_SETUP_FAILED);
}
