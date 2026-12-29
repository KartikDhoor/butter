import test from "node:test";
import assert from "node:assert/strict";
import { parseServeHandshake, parseSseChunk } from "../serveClient";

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
