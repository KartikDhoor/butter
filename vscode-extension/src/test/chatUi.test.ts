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

test("Markdown renderer supports h1-h6, nested lists, and tables", () => {
  const html = loadChatViewHtml();
  assert.ok(html.includes("#{1,6}"));
  assert.ok(html.includes("document.createElement('table')"));
  assert.ok(html.includes("listStack"));
});

test("Tool card renders readable args without raw JSON or --- separator", () => {
  const html = loadChatViewHtml();
  assert.ok(html.includes("formatReadableArgs"));
  assert.ok(!html.includes("JSON.stringify(args) + '\\n---\\n'"));
});

test("HunkReviewManager refreshes all visible editors on baselines_updated", () => {
  const src = fs.readFileSync(path.join(__dirname, "..", "..", "src", "hunkReview.ts"), "utf8");
  assert.ok(src.includes('ev.event === "baselines_updated"'));
  assert.ok(src.includes("refreshAllVisibleEditors"));
});

test("Latest pill is in normal flow and failed/no-change tool cards render cleanly", () => {
  const html = loadChatViewHtml();
  const btnCss = html.match(/\.scroll-bottom-btn\s*\{[\s\S]*?\}/)?.[0] ?? "";
  assert.ok(!btnCss.includes("position: fixed"));
  assert.ok(html.includes("'Edit failed: '"));
  assert.ok(html.includes("'No changes: '"));
  assert.ok(html.includes("repeated calls skipped"));
});

test("Stop state updates plan card to Stopped and suppresses duplicate Cancelled message", () => {
  const html = loadChatViewHtml();
  assert.ok(html.includes("'Stopped - '"));
  assert.ok(html.includes("st.status === 'stopped'"));
  assert.ok(html.includes("m.data.reason === 'cancelled' ? 'Stopped' : m.data.text"));
});

test("Cloud custom modes show cloud badge and block run when API key is missing", () => {
  const html = loadChatViewHtml();
  assert.ok(html.includes("customModeCloudInfo"));
  assert.ok(html.includes("cloud · needs API key"));
  assert.ok(html.includes("needs ' + ci.missingKey + ' API key"));
});

test("Memory list, Final overview label, and multi-step Chat tip are present", () => {
  const html = loadChatViewHtml();
  assert.ok(html.includes('id="memoryList"'));
  assert.ok(html.includes("deleteMemory"));
  assert.ok(html.includes("mentions file · may be stale"));
  assert.ok(html.includes("Final overview"));
  assert.ok(html.includes("Tip: This looks like a multi-step task. Use Plan mode?"));
  assert.ok(!html.includes("modeSel"));
  assert.ok(html.includes("(net)"));
  assert.ok(html.includes("diff-line-add"));
  assert.ok(html.includes("m.type === 'activeModel'"));
  assert.ok(html.includes(">connecting...</button>"));
  assert.ok(html.includes("webviewReady"));
  assert.ok(html.includes("mismatch: UI="));
});

test("Attachment button, drag-drop, paste, and chip lifecycle are wired", () => {
  const html = loadChatViewHtml();
  assert.ok(html.includes('id="attachBtn"'));
  assert.ok(html.includes("pickAttachment"));
  assert.ok(html.includes("uploadAttachmentBytes"));
  assert.ok(html.includes("attachmentUploaded"));
  assert.ok(html.includes("attachedIds"));
});

test("Block 13I panels include unified tabs, readable dates, built-in rules, and integrations", () => {
  const html = loadChatViewHtml();
  assert.ok(html.includes("panel-tabs"));
  assert.ok(html.includes("formatReadableDate"));
  assert.ok(html.includes("[built-in]"));
  assert.ok(html.includes("MCP Servers:"));
  assert.ok(html.includes('id="settingsSummary"'));
});

test("Block A: new chat busy confirm, saved toast with undo, and back from history", () => {
  const html = loadChatViewHtml();
  assert.ok(html.includes("A task is still running. Stop it and start a new chat?"));
  assert.ok(html.includes("Stop & New"));
  assert.ok(html.includes("Chat saved to History. Started a new chat."));
  assert.ok(html.includes("showSavedChatToast"));
  assert.ok(html.includes("openedFromHistory"));
  assert.ok(html.includes("← Back to History"));
  assert.ok(html.includes("goBack()"));
});

test("Block B: skills panel, new skill form, token warning, toggle, and last-used note", () => {
  const html = loadChatViewHtml();
  assert.ok(html.includes('id="skillsPanel"'));
  assert.ok(html.includes('id="newSkillBtn"'));
  assert.ok(html.includes('id="skillNameInput"'));
  assert.ok(html.includes('id="skillDescInput"'));
  assert.ok(html.includes('id="skillTextInput"'));
  assert.ok(html.includes("Used in last prompt:"));
  assert.ok(html.includes("toggleSkill"));
  assert.ok(html.includes("deleteSkill"));
});

test("Block C: orchestration modes cards, badges, role help, paid search, and key check", () => {
  const html = loadChatViewHtml();
  assert.ok(html.includes("local (free)"));
  assert.ok(html.includes("cloud (paid)"));
  assert.ok(html.includes("SearXNG (default, local)"));
  assert.ok(html.includes("Tavily (paid)"));
  assert.ok(html.includes("Exa (paid)"));
  assert.ok(html.includes("needs API key"));
  assert.ok(html.includes("Open Settings"));
});

test("Block D: rules budget bar, templates, lean warning, and grouped settings", () => {
  const html = loadChatViewHtml();
  assert.ok(html.includes('id="rulesBudgetBar"'));
  assert.ok(html.includes('id="rulesLeanWarn"'));
  assert.ok(html.includes('data-rtpl="safety"'));
  assert.ok(html.includes("6,144 tokens (default 3B, lean tier)"));
  assert.ok(html.includes('id="sxStartBtn"'));
  assert.ok(html.includes('id="mcpAddBtn"'));
  assert.ok(html.includes('id="clearAttBtn"'));
  assert.ok(html.includes('id="settingsPermSelect"'));
});

test("Safety confirmations exist for Clear Store and MCP preset add", () => {
  const fs = require("fs");
  const path = require("path");
  const src = fs.readFileSync(
    path.join(__dirname, "..", "..", "src", "chatView.ts"),
    "utf8"
  );
  assert.ok(src.includes("This cannot be undone."));
  assert.ok(src.includes("Add MCP preset"));
  assert.ok(src.includes("uvx mcp-server-fetch"));
});

test("Webview script parses cleanly with vm.Script (no template-literal syntax errors)", () => {
  // eslint-disable-next-line @typescript-eslint/no-require-imports
  const vm = require("node:vm");
  const html = loadChatViewHtml();
  const match = html.match(/<script>([\s\S]*?)<\/script>/);
  assert.ok(match && match[1], "Expected <script> block in webview HTML");
  new vm.Script(match[1]);
});

test("Reload triggers /extras/ensure and settings shows OCR status", () => {
  const fs = require("node:fs");
  const path = require("node:path");
  const src = fs.readFileSync(
    path.join(__dirname, "..", "..", "src", "chatView.ts"),
    "utf8"
  );
  assert.ok(src.includes("/extras/ensure"));
  assert.ok(src.includes("OCR support:"));
});

test("Items 8-10: install card, progress stages, word count preview, no-text image, and send guard", () => {
  const html = loadChatViewHtml();
  assert.ok(html.includes('id="installCard"'));
  assert.ok(html.includes("Always install when needed"));
  assert.ok(html.includes("Installing... (takes about a minute)"));
  assert.ok(html.includes("Installed. Reading your image now..."));
  assert.ok(html.includes("needs "));
  assert.ok(html.includes("First OCR run loads the model, it can take ~20 s"));
  assert.ok(html.includes("no text found (image only)"));
  assert.ok(html.includes("A vision model is not available, so the model will not see the picture itself."));
  assert.ok(html.includes("Attachment still processing"));
  assert.ok(html.includes('id="attPreview"'));
});

test("Items 1-7: upload error handling, 48px image thumbnail, paste screenshot naming, health check, docs consent", () => {
  const fs = require("fs");
  const path = require("path");
  const src = fs.readFileSync(
    path.join(__dirname, "..", "..", "src", "chatView.ts"),
    "utf8"
  );
  assert.ok(src.includes("Could not attach "));
  assert.ok(src.includes("If this says 404, restart butter serve."));
  assert.ok(src.includes("butter serve is older than the extension, please restart it"));

  const html = loadChatViewHtml();
  assert.ok(html.includes(".att-thumb"));
  assert.ok(html.includes("width: 48px"));
  assert.ok(html.includes('id="attPreviewImg"'));
  assert.ok(html.includes("Attaching "));
  assert.ok(html.includes("screenshot-"));
  assert.ok(html.includes("An image is on the clipboard but could not be read."));
  assert.ok(html.includes("needs PDF/Office support"));
  assert.ok(html.includes("about 10 MB"));

  // Regression: attachmentAttaching/Uploaded/Failed must run before the serveEvent guard,
  // and the send guard must not be inside the serveEvent handler.
  const idxAttaching = html.indexOf("m.type === 'attachmentAttaching'");
  const idxUploaded = html.indexOf("m.type === 'attachmentUploaded'");
  const idxFailed = html.indexOf("m.type === 'attachmentFailed'");
  const idxServeGuard = html.indexOf("if (m.type !== 'serveEvent') return;");
  assert.ok(idxAttaching > 0 && idxAttaching < idxServeGuard);
  assert.ok(idxUploaded > 0 && idxUploaded < idxServeGuard);
  assert.ok(idxFailed > 0 && idxFailed < idxServeGuard);
  const idxSendGuard = html.indexOf("showAttachmentProcessingNotice");
  assert.ok(idxSendGuard > 0 && idxSendGuard < idxServeGuard);
});

test("Items 1-5: serveEvent never blocked by processing, single notice on 5 Send clicks, 120s timeout unblocks", () => {
  // eslint-disable-next-line @typescript-eslint/no-require-imports
  const vm = require("node:vm");
  const html = loadChatViewHtml();
  const match = html.match(/<script>([\s\S]*?)<\/script>/);
  assert.ok(match && match[1]);
  const script = match[1];

  // Verify no stray isAttachmentProcessing outside helper, timer, sendPrompt, send.onclick, attachment_ready
  const guardMatches = script.match(/if \(attachedIds\.some\(isAttachmentProcessing\)\)/g) || [];
  assert.equal(guardMatches.length, 2, "Only sendPrompt and send.onclick should guard on isAttachmentProcessing");

  // Minimal DOM mock to run the actual functions in vm
  const byId = new Map<string, any>();
  const makeEl = (tag: string): any => {
    const el: any = {
      tagName: tag.toUpperCase(),
      id: "",
      className: "",
      textContent: "",
      value: "",
      title: "",
      style: {},
      children: [] as any[],
      classList: {
        _set: new Set<string>(),
        add(c: string) { this._set.add(c); },
        remove(c: string) { this._set.delete(c); },
        contains(c: string) { return this._set.has(c); },
        toggle(c: string, force?: boolean) {
          if (force === true) { this._set.add(c); return true; }
          if (force === false) { this._set.delete(c); return false; }
          if (this._set.has(c)) { this._set.delete(c); return false; }
          this._set.add(c); return true;
        },
      },
      setAttribute() {},
      getAttribute() { return ""; },
      addEventListener() {},
      appendChild(c: any) {
        this.children.push(c);
        if (c && c.id) byId.set(c.id, c);
        return c;
      },
      remove() {
        if (this.id) byId.delete(this.id);
      },
      querySelector() { return null; },
      querySelectorAll() { return []; },
      focus() {},
      scrollTop: 0,
      scrollHeight: 0,
      clientHeight: 100,
    };
    Object.defineProperty(el, "innerHTML", {
      get() { return ""; },
      set() { this.children = []; },
    });
    return el;
  };

  const listeners = new Map<string, Function>();
  const logEl = makeEl("div");
  logEl.id = "log";
  const chipsBarEl = makeEl("div");
  chipsBarEl.id = "chipsBar";
  const sendEl = makeEl("button");
  sendEl.id = "send";
  const promptEl = makeEl("textarea");
  promptEl.id = "prompt";
  for (const el of [logEl, chipsBarEl, sendEl, promptEl]) {
    byId.set(el.id, el);
  }
  const ctx: any = {
    window: {
      addEventListener: (ev: string, fn: Function) => listeners.set(ev, fn),
    },
    document: {
      addEventListener: () => {},
      getElementById: (id: string) => {
        if (id === "attProcessingNotice") {
          return byId.get(id) ?? null;
        }
        if (!byId.has(id)) {
          const stub = makeEl("div");
          stub.id = id;
          byId.set(id, stub);
        }
        return byId.get(id);
      },
      createElement: (tag: string) => makeEl(tag),
      querySelectorAll: () => [],
      querySelector: () => null,
    },
    acquireVsCodeApi: () => ({ postMessage() {}, getState() { return {}; }, setState() {} }),
    setInterval: () => 1,
    clearInterval: () => {},
    setTimeout: () => 1,
    clearTimeout: () => {},
    requestAnimationFrame: (fn: Function) => { fn(); return 1; },
    Date,
    Math,
    JSON,
    Array,
    Set,
    Map,
    RegExp,
    String,
    Number,
    Boolean,
    Object,
  };
  vm.runInNewContext(script, ctx);
  const onMsg = listeners.get("message");
  assert.ok(onMsg, "message listener registered");

  // (a) Upload starts processing; serveEvent progress & ready still update it
  onMsg!({
    data: {
      type: "attachmentUploaded",
      attachment: { id: "att1", name: "img.png", kind: "image", status: "processing" },
    },
  });
  assert.equal(sendEl.onclick(), undefined);
  // (b) Click Send 5 times while processing -> at most 1 attProcessingNotice in log
  for (let i = 0; i < 4; i++) {
    sendEl.onclick();
  }
  const notices = logEl.children.filter((c: any) => c.id === "attProcessingNotice");
  assert.equal(notices.length, 1);

  // Progress event arrives while processing
  onMsg!({
    data: {
      type: "serveEvent",
      event: "attachment_progress",
      data: { id: "att1", done: 1, total: 1, stage: "Reading image (OCR)..." },
    },
  });
  // Ready event clears processing and removes notice
  onMsg!({
    data: {
      type: "serveEvent",
      event: "attachment_ready",
      data: { attachment: { id: "att1", name: "img.png", kind: "image", status: "ready", word_count: 5, tokens_estimate: 10 } },
    },
  });
  assert.equal(byId.has("attProcessingNotice"), false);

  // (c) 120s timeout marks processing chip failed and unblocks sending
  onMsg!({
    data: {
      type: "attachmentUploaded",
      attachment: { id: "att2", name: "slow.png", kind: "image", status: "processing" },
    },
  });
  ctx.checkAttachmentTimeouts(Date.now() + 125000);
  // Now clicking Send with empty prompt won't re-add attProcessingNotice because att2 is failed
  sendEl.onclick();
  assert.equal(byId.has("attProcessingNotice"), false);
});




