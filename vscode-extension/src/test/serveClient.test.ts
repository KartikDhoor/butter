import test from "node:test";
import assert from "node:assert/strict";
import * as http from "node:http";
import { ButterServeClient, parseServeHandshake, parseSseChunk } from "../serveClient";

test("parseServeHandshake extracts localhost url and token", () => {
  const hs = parseServeHandshake('{"url":"http://127.0.0.1:51234","token":"abc123"}\n');
  assert.deepEqual(hs, { url: "http://127.0.0.1:51234", token: "abc123" });
  assert.equal(parseServeHandshake("not json"), undefined);
});

test("parseSseChunk parses multiple events and preserves partial tail", () => {
  const raw =
    ": connected\n\n" +
    'event: tool_finished\ndata: {"name":"read_file","ok":true}\n\n' +
    'event: task_finished\ndata: {"text":"Done"}\n\n' +
    "event: partial\ndata: ";
  const { events, rest } = parseSseChunk(raw);
  assert.equal(events.length, 2);
  assert.equal(events[0].event, "tool_finished");
  assert.equal(events[0].data.name, "read_file");
  assert.equal(events[1].event, "task_finished");
  assert.equal(events[1].data.text, "Done");
  assert.ok(rest.startsWith("event: partial"));
});

test("requestJson rejects non-2xx responses with server error text or HTTP status", async () => {
  const srv = http.createServer((req, res) => {
    if (req.url === "/err-json") {
      res.writeHead(404, { "Content-Type": "application/json" });
      res.end(JSON.stringify({ ok: false, error: "not found" }));
      return;
    }
    if (req.url === "/err-raw") {
      res.writeHead(500, { "Content-Type": "text/plain" });
      res.end("boom");
      return;
    }
    res.writeHead(200, { "Content-Type": "application/json" });
    res.end(JSON.stringify({ ok: true, attachment: { id: "att1" } }));
  });
  await new Promise<void>((resolve) => srv.listen(0, "127.0.0.1", () => resolve()));
  try {
    const addr = srv.address() as { port: number };
    const client = new ButterServeClient({
      url: `http://127.0.0.1:${addr.port}`,
      token: "tok",
    });
    const okRes = await client.requestJson("GET", "/ok");
    assert.equal(okRes.ok, true);
    await assert.rejects(() => client.requestJson("GET", "/err-json"), /not found/);
    await assert.rejects(() => client.requestJson("GET", "/err-raw"), /HTTP 500/);
  } finally {
    await new Promise<void>((resolve) => srv.close(() => resolve()));
  }
});
