import assert from "node:assert/strict";
import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";
import { describe, it } from "node:test";

import {
  EDITOR_CONTEXT_RELATIVE,
  MAX_DIAGNOSTICS,
  MAX_OPEN_TABS,
  buildEditorContext,
  cleanMessage,
  collectDiagnostics,
  editorContextPath,
  severityName,
  writeEditorContext,
} from "../editorContext";

function makeWorkspace(): string {
  return fs.mkdtempSync(path.join(os.tmpdir(), "butter-editor-context-"));
}

describe("Butter editor context bridge", () => {
  it("builds a workspace-relative context with the active file first", () => {
    const ws = makeWorkspace();
    const ctx = buildEditorContext(ws, {
      activeFile: path.join(ws, "src", "app.py"),
      openFiles: [path.join(ws, "src", "util.py"), path.join(ws, "src", "app.py")],
      diagnostics: [],
      generatedAt: "2026-12-27T10:00:00",
    });

    assert.equal(ctx.version, 1);
    assert.equal(ctx.generated_at, "2026-12-27T10:00:00");
    assert.equal(ctx.active_file, "src/app.py");
    assert.deepEqual(ctx.open_tabs, ["src/app.py", "src/util.py"]);
    assert.deepEqual(ctx.diagnostics, []);
  });

  it("drops files outside the workspace and caps tabs at 20", () => {
    const ws = makeWorkspace();
    const outside = path.join(os.tmpdir(), "elsewhere", "secret.py");
    const openFiles = [outside];
    for (let i = 0; i < 30; i += 1) {
      openFiles.push(path.join(ws, "src", `file_${i}.py`));
    }
    const ctx = buildEditorContext(ws, { openFiles, diagnostics: [] });

    assert.equal(ctx.open_tabs.length, MAX_OPEN_TABS);
    assert.ok(!ctx.open_tabs.includes("../elsewhere/secret.py"));
    assert.equal(ctx.active_file, "");
  });

  it("normalizes severities, line numbers, and long messages", () => {
    assert.equal(severityName(0), "error");
    assert.equal(severityName(1), "warning");
    assert.equal(severityName(2), "information");
    assert.equal(severityName(3), "hint");
    assert.equal(severityName(99), "error");

    const long = "x".repeat(400);
    const cleaned = cleanMessage(long);
    assert.ok(cleaned.length <= 163);
    assert.ok(cleaned.endsWith("..."));
    assert.equal(cleanMessage("   "), "(no message)");

    const ws = makeWorkspace();
    const diags = collectDiagnostics(ws, [
      [
        path.join(ws, "app.py"),
        [{ message: "undefined name", severity: 0, range: { start: { line: 11 } } }],
      ],
    ]);
    assert.deepEqual(diags, [
      { file: "app.py", line: 12, message: "undefined name", severity: "error" },
    ]);
  });

  it("caps collected diagnostics at 50", () => {
    const ws = makeWorkspace();
    const list = Array.from({ length: 80 }, (_, i) => ({
      message: `problem ${i}`,
      severity: 1,
      range: { start: { line: i } },
    }));
    const diags = collectDiagnostics(ws, [[path.join(ws, "a.py"), list]]);
    assert.equal(diags.length, MAX_DIAGNOSTICS);
    assert.equal(diags[0]?.line, 1);
    assert.equal(diags[0]?.severity, "warning");
  });

  it("writes .butter/editor-context.json that Butter can read", () => {
    const ws = makeWorkspace();
    const ctx = buildEditorContext(ws, {
      activeFile: path.join(ws, "src", "app.py"),
      openFiles: [path.join(ws, "src", "util.py")],
      diagnostics: [
        { file: path.join(ws, "src", "app.py"), line: 4, message: "boom", severity: "error" },
      ],
      generatedAt: "2026-12-27T10:00:00",
    });
    const written = writeEditorContext(ws, ctx);

    assert.equal(written, editorContextPath(ws));
    assert.ok(fs.existsSync(path.join(ws, EDITOR_CONTEXT_RELATIVE)));
    const raw = JSON.parse(fs.readFileSync(written, "utf-8")) as Record<string, unknown>;
    assert.equal(raw.active_file, "src/app.py");
    assert.deepEqual(raw.open_tabs, ["src/app.py", "src/util.py"]);
    assert.equal((raw.diagnostics as unknown[]).length, 1);
  });
});
