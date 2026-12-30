import * as http from "node:http";

export interface ServeHandshake {
  url: string;
  token: string;
}

export interface ServeEvent {
  event: string;
  data: Record<string, unknown>;
}

export function parseServeHandshake(line: string): ServeHandshake | undefined {
  const trimmed = line.trim();
  if (!trimmed.startsWith("{")) {
    return undefined;
  }
  try {
    const parsed = JSON.parse(trimmed) as Partial<ServeHandshake>;
    if (typeof parsed.url === "string" && typeof parsed.token === "string") {
      return { url: parsed.url, token: parsed.token };
    }
  } catch {
    return undefined;
  }
  return undefined;
}

export function parseSseChunk(
  buffer: string
): { events: ServeEvent[]; rest: string } {
  const events: ServeEvent[] = [];
  const normalized = buffer.replace(/\r\n/g, "\n");
  const blocks = normalized.split("\n\n");
  const rest = blocks.pop() ?? "";
  for (const block of blocks) {
    let eventName = "message";
    const dataLines: string[] = [];
    for (const line of block.split("\n")) {
      if (line.startsWith(":") || !line.trim()) {
        continue;
      }
      if (line.startsWith("event:")) {
        eventName = line.slice(6).trim();
      } else if (line.startsWith("data:")) {
        dataLines.push(line.slice(5).trim());
      }
    }
    if (dataLines.length > 0) {
      try {
        const data = JSON.parse(dataLines.join("\n")) as Record<string, unknown>;
        events.push({ event: eventName, data });
      } catch {
        // Ignore malformed SSE payload
      }
    }
  }
  return { events, rest };
}

export class ButterServeClient {
  constructor(private readonly handshake: ServeHandshake) {}

  requestJson(
    method: "GET" | "POST",
    path: string,
    body?: Record<string, unknown>
  ): Promise<Record<string, unknown>> {
    return new Promise((resolve, reject) => {
      const target = new URL(path, this.handshake.url);
      const payload = body ? JSON.stringify(body) : undefined;
      const req = http.request(
        target,
        {
          method,
          headers: {
            Authorization: `Bearer ${this.handshake.token}`,
            ...(payload
              ? {
                  "Content-Type": "application/json",
                  "Content-Length": Buffer.byteLength(payload).toString(),
                }
              : {}),
          },
        },
        (res) => {
          const chunks: Buffer[] = [];
          res.on("data", (c: Buffer) => chunks.push(c));
          res.on("end", () => {
            const raw = Buffer.concat(chunks).toString("utf8");
            try {
              resolve(JSON.parse(raw) as Record<string, unknown>);
            } catch {
              resolve({ status: res.statusCode ?? 0, raw });
            }
          });
        }
      );
      req.on("error", reject);
      if (payload) {
        req.write(payload);
      }
      req.end();
    });
  }

  sendTask(prompt: string): Promise<Record<string, unknown>> {
    return this.requestJson("POST", "/task", { prompt });
  }

  sendPermission(id: string, choice: "y" | "n" | "a" | "x"): Promise<Record<string, unknown>> {
    return this.requestJson("POST", "/permission", { id, choice });
  }

  updateSettings(patch: Record<string, unknown>): Promise<Record<string, unknown>> {
    return this.requestJson("POST", "/settings", patch);
  }

  getModels(): Promise<Record<string, unknown>> {
    return this.requestJson("GET", "/models");
  }

  getSessions(): Promise<Record<string, unknown>> {
    return this.requestJson("GET", "/sessions");
  }

  loadSession(id: string): Promise<Record<string, unknown>> {
    return this.requestJson("POST", "/load_session", { id });
  }

  runCommand(command: string): Promise<Record<string, unknown>> {
    return this.requestJson("POST", "/command", { command });
  }

  stopTask(): Promise<Record<string, unknown>> {
    return this.requestJson("POST", "/stop", {});
  }

  newSession(): Promise<Record<string, unknown>> {
    return this.requestJson("POST", "/new_session", {});
  }

  saveKey(provider: string, secret: string): Promise<Record<string, unknown>> {
    return this.requestJson("POST", "/key", { provider, secret });
  }

  subscribeEvents(onEvent: (ev: ServeEvent) => void, onError?: (err: Error) => void): () => void {
    const target = new URL("/events", this.handshake.url);
    const req = http.request(
      target,
      {
        method: "GET",
        headers: { Authorization: `Bearer ${this.handshake.token}` },
      },
      (res) => {
        let buf = "";
        res.setEncoding("utf8");
        res.on("data", (chunk: string) => {
          const parsed = parseSseChunk(buf + chunk);
          buf = parsed.rest;
          for (const ev of parsed.events) {
            onEvent(ev);
          }
        });
      }
    );
    if (onError) {
      req.on("error", onError);
    }
    req.end();
    return () => req.destroy();
  }
}
