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
    method: "GET" | "POST" | "PUT" | "PATCH" | "DELETE",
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
            const status = res.statusCode ?? 0;
            let parsed: Record<string, unknown> | undefined;
            try {
              parsed = JSON.parse(raw) as Record<string, unknown>;
            } catch {
              parsed = undefined;
            }
            if (status < 200 || status >= 300) {
              const errMsg =
                parsed && typeof parsed.error === "string" && parsed.error.trim()
                  ? parsed.error.trim()
                  : `HTTP ${status}`;
              reject(new Error(errMsg));
              return;
            }
            resolve(parsed ?? { status, raw });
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

  getHealth(): Promise<Record<string, unknown>> {
    return this.requestJson("GET", "/health");
  }

  sendTask(
    prompt: string,
    attachments?: Array<{ path?: string; id?: string }>
  ): Promise<Record<string, unknown>> {
    return this.requestJson("POST", "/task", attachments && attachments.length > 0 ? { prompt, attachments } : { prompt });
  }

  listAttachments(): Promise<{ attachments?: Array<Record<string, unknown>> }> {
    return this.requestJson("GET", "/attachments") as Promise<{
      attachments?: Array<Record<string, unknown>>;
    }>;
  }

  uploadAttachment(
    name: string,
    contentBase64: string,
    source: string
  ): Promise<{ ok?: boolean; attachment?: Record<string, unknown>; error?: string }> {
    return this.requestJson("POST", "/attachments/upload", {
      name,
      content_base64: contentBase64,
      source,
    }) as Promise<{ ok?: boolean; attachment?: Record<string, unknown>; error?: string }>;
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

  getRules(): Promise<Record<string, unknown>> {
    return this.requestJson("GET", "/rules");
  }

  getRule(name: string): Promise<Record<string, unknown>> {
    return this.requestJson("GET", `/rules/${encodeURIComponent(name)}`);
  }

  createRule(rule: { name: string; text: string; enabled: boolean; priority: number }): Promise<Record<string, unknown>> {
    return this.requestJson("POST", "/rules", rule);
  }

  getSkills(): Promise<Record<string, unknown>> {
    return this.requestJson("GET", "/skills");
  }

  saveSkill(skill: {
    name: string;
    description: string;
    instructions: string;
    overwrite?: boolean;
  }): Promise<Record<string, unknown>> {
    return this.requestJson("POST", "/skills", skill);
  }

  toggleSkill(name: string, enabled: boolean): Promise<Record<string, unknown>> {
    return this.requestJson("POST", "/skills/toggle", { name, enabled });
  }

  deleteSkill(name: string): Promise<Record<string, unknown>> {
    return this.requestJson("POST", "/skills/delete", { name });
  }

  updateRule(
    name: string,
    rule: { text: string; enabled: boolean; priority: number }
  ): Promise<Record<string, unknown>> {
    return this.requestJson("PUT", `/rules/${encodeURIComponent(name)}`, rule);
  }

  toggleRule(name: string, enabled: boolean): Promise<Record<string, unknown>> {
    return this.requestJson("PATCH", `/rules/${encodeURIComponent(name)}`, { enabled });
  }

  deleteRule(name: string): Promise<Record<string, unknown>> {
    return this.requestJson("DELETE", `/rules/${encodeURIComponent(name)}`);
  }

  getFiles(query: string, limit = 50): Promise<Record<string, unknown>> {
    return this.requestJson(
      "GET",
      `/files?q=${encodeURIComponent(query)}&limit=${encodeURIComponent(String(limit))}`
    );
  }

  getModes(): Promise<Record<string, unknown>> {
    return this.requestJson("GET", "/modes");
  }

  getTools(): Promise<Record<string, unknown>> {
    return this.requestJson("GET", "/tools");
  }

  getBaselines(): Promise<Record<string, unknown>> {
    return this.requestJson("GET", "/baselines");
  }

  acceptBaseline(payload: Record<string, unknown>): Promise<Record<string, unknown>> {
    return this.requestJson("POST", "/baselines/accept", payload);
  }

  rejectBaseline(payload: Record<string, unknown>): Promise<Record<string, unknown>> {
    return this.requestJson("POST", "/baselines/reject", payload);
  }

  getBaselineHunks(relPath: string): Promise<Record<string, unknown>> {
    return this.requestJson("GET", `/baselines/hunks?path=${encodeURIComponent(relPath)}`);
  }

  acceptHunk(relPath: string, hunkId: string): Promise<Record<string, unknown>> {
    return this.requestJson("POST", "/baselines/hunk/accept", { path: relPath, hunk_id: hunkId });
  }

  rejectHunk(relPath: string, hunkId: string): Promise<Record<string, unknown>> {
    return this.requestJson("POST", "/baselines/hunk/reject", { path: relPath, hunk_id: hunkId });
  }

  createMode(mode: Record<string, unknown>): Promise<Record<string, unknown>> {
    return this.requestJson("POST", "/modes", mode);
  }

  updateMode(id: string, mode: Record<string, unknown>): Promise<Record<string, unknown>> {
    return this.requestJson("PUT", `/modes/${encodeURIComponent(id)}`, mode);
  }

  deleteMode(id: string): Promise<Record<string, unknown>> {
    return this.requestJson("DELETE", `/modes/${encodeURIComponent(id)}`);
  }

  validateMode(id: string): Promise<Record<string, unknown>> {
    return this.requestJson("POST", `/modes/${encodeURIComponent(id)}/validate`, {});
  }

  getRuns(): Promise<Record<string, unknown>> {
    return this.requestJson("GET", "/runs");
  }

  getRunReport(id: string): Promise<Record<string, unknown>> {
    return this.requestJson("GET", `/runs/${encodeURIComponent(id)}/report`);
  }

  getActiveRun(): Promise<Record<string, unknown>> {
    return this.requestJson("GET", "/runs/active");
  }

  retryTask(): Promise<Record<string, unknown>> {
    return this.requestJson("POST", "/retry", {});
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

  getMemory(): Promise<{
    facts?: Array<{ id: string; text: string; tags?: string[]; mentions_file?: boolean }>;
  }> {
    return this.requestJson("GET", "/memory");
  }

  deleteMemory(id: string): Promise<{ ok?: boolean }> {
    return this.requestJson("POST", "/memory/delete", { id });
  }

  subscribeEvents(onEvent: (ev: ServeEvent) => void, onError?: (err: Error) => void): () => void {
    let closed = false;
    let activeReq: http.ClientRequest | undefined;
    let lastEventId = "";
    let backoffMs = 250;

    const connect = (): void => {
      if (closed) return;
      const target = new URL("/events", this.handshake.url);
      const headers: Record<string, string> = {
        Authorization: `Bearer ${this.handshake.token}`,
      };
      if (lastEventId) {
        headers["Last-Event-ID"] = lastEventId;
      }
      let buf = "";
      activeReq = http.request(target, { method: "GET", headers }, (res) => {
        backoffMs = 250;
        res.setEncoding("utf8");
        res.on("data", (chunk: string) => {
          const idMatches = chunk.match(/^id:\s*(\d+)/gm);
          if (idMatches && idMatches.length > 0) {
            lastEventId = idMatches[idMatches.length - 1].replace(/^id:\s*/, "").trim();
          }
          const parsed = parseSseChunk(buf + chunk);
          buf = parsed.rest;
          for (const ev of parsed.events) {
            onEvent(ev);
          }
        });
        res.on("end", () => {
          if (!closed) {
            setTimeout(connect, backoffMs);
            backoffMs = Math.min(5000, backoffMs * 2);
          }
        });
      });
      activeReq.on("error", (err: Error) => {
        if (onError) {
          onError(err);
        }
        if (!closed) {
          setTimeout(connect, backoffMs);
          backoffMs = Math.min(5000, backoffMs * 2);
        }
      });
      activeReq.end();
    };
    connect();
    return () => {
      closed = true;
      activeReq?.destroy();
    };
  }
}
