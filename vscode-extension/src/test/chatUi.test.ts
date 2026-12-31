import * as assert from "node:assert/strict";
import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";
import test from "node:test";
// eslint-disable-next-line @typescript-eslint/no-require-imports
const Module = require("node:module");

function loadChatViewHtml(): string {
  const origLoad = Module._load;
  Module._load = (req: string, ...args: unknown[]) => (req === "vscode" ? {} : origLoad(req, ...args));
  try {
    // eslint-disable-next-line @typescript-eslint/no-require-imports
    const { ButterChatViewProvider } = require("../chatView.js");
    const prov = new ButterChatViewProvider();
    return prov.getHtml() as string;
  } finally {
    Module._load = origLoad;
  }
}

test("Pending Changes bar uses normal flex layout with no overlapping position", () => {
  const html = loadChatViewHtml();
  const pendingCss = html.match(/\.pending-bar\s*\{[\s\S]*?\}/)?.[0] ?? "";
  const listCss = html.match(/\.pending-list\s*\{[\s\S]*?\}/)?.[0] ?? "";
  assert.ok(!pendingCss.includes("position: absolute") && !pendingCss.includes("position: fixed"));
  assert.ok(!listCss.includes("position: absolute") && !listCss.includes("position: fixed"));
  assert.ok(html.includes('id="pendingBar"'));
});

test("Pending file row click handler posts openDiff with path", () => {
  const html = loadChatViewHtml();
  assert.ok(html.includes("vscode.postMessage({ type: 'openDiff', path: e.path })"));
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "butter-ui-"));
  fs.mkdirSync(path.join(tmp, ".butter", "baselines", "s1"), { recursive: true });
  fs.writeFileSync(path.join(tmp, "a.py"), "x = 2\n", "utf8");
  fs.writeFileSync(path.join(tmp, ".butter", "baselines", "s1", "blob.orig"), "x = 1\n", "utf8");
  fs.writeFileSync(
    path.join(tmp, ".butter", "baselines", "s1", "manifest.json"),
    JSON.stringify({
      entries: {
        "a.py": { status: "pending", existed: true, orig_blob: "blob.orig" },
      },
    }),
    "utf8"
  );
  assert.ok(fs.existsSync(path.join(tmp, ".butter", "baselines", "s1", "blob.orig")));
  fs.rmSync(tmp, { recursive: true, force: true });
});
