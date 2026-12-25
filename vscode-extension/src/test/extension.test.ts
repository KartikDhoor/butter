import assert from "node:assert/strict";
import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";
import { describe, it } from "node:test";
import {
  BUTTER_TERMINAL_NAME,
  buildAskSelectionCommand,
  buildButterCommand,
  isInsideWorkspace,
  loadLatestBackup,
  openButterTerminal,
  quoteArg,
  resolveBackupDiffPaths,
  sendAskSelection,
} from "../butterTerminal";

interface MockTerminal {
  name: string;
  shown: boolean;
  sent: string[];
  show: (preserveFocus?: boolean) => void;
  sendText: (text: string, addNewLine?: boolean) => void;
}

function makeMockVscode(initialTerminals: MockTerminal[] = []) {
  const terminals = [...initialTerminals];
  return {
    terminals,
    api: {
      window: {
        terminals,
        createTerminal(name: string): MockTerminal {
          const term: MockTerminal = {
            name,
            shown: false,
            sent: [],
            show() {
              this.shown = true;
            },
            sendText(text: string) {
              this.sent.push(text);
            },
          };
          terminals.push(term);
          return term;
        },
      },
    },
  };
}

describe("Butter VS Code extension", () => {
  it("builds butter command with optional workspace quoting", () => {
    assert.equal(buildButterCommand(), "butter");
    assert.equal(buildButterCommand("   "), "butter");
    assert.equal(buildButterCommand("D:\\butter"), "butter --workspace D:\\butter");
    assert.equal(
      buildButterCommand("D:\\my repo\\butter"),
      'butter --workspace "D:\\my repo\\butter"'
    );
    assert.equal(quoteArg("plain"), "plain");
  });

  it("creates and reuses Butter terminal", () => {
    const mock = makeMockVscode();
    const term = openButterTerminal(mock.api as never, "D:\\butter-sandbox") as unknown as MockTerminal;
    assert.equal(term.name, BUTTER_TERMINAL_NAME);
    assert.equal(term.shown, true);
    assert.deepEqual(term.sent, ["butter --workspace D:\\butter-sandbox"]);

    const term2 = openButterTerminal(mock.api as never, "D:\\butter-sandbox") as unknown as MockTerminal;
    assert.equal(term2, term);
    assert.deepEqual(term.sent, ["butter --workspace D:\\butter-sandbox"]);
  });

  it("builds ask-about-selection command and blocks files outside workspace", () => {
    const ws = path.join(os.tmpdir(), "butter-ws-test");
    const inside = path.join(ws, "src", "app.py");
    const cmd = buildAskSelectionCommand(ws, inside, 10, 25, "Explain this function");
    assert.ok(cmd.includes("--file src/app.py"));
    assert.ok(cmd.includes("--selection 10-25"));
    assert.ok(cmd.includes('"Explain this function"'));

    const mock = makeMockVscode();
    const term = sendAskSelection(mock.api as never, ws, inside, 3, 7, "Review") as unknown as MockTerminal;
    assert.equal(term.sent.length, 1);

    const outside = path.join(ws, "..", "secret.txt");
    assert.equal(isInsideWorkspace(ws, outside), false);
    assert.throws(() => buildAskSelectionCommand(ws, outside, 1, 2), /outside workspace/);
  });

  it("loads latest backup on a sample project and rejects workspace escapes", () => {
    const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "butter-ext-69-"));
    try {
      assert.equal(loadLatestBackup(tmp), null);

      const backupDir = path.join(tmp, ".butter", "backups", "sess1");
      fs.mkdirSync(backupDir, { recursive: true });
      const targetFile = path.join(tmp, "calc.py");
      const backupFile = path.join(backupDir, "1-calc.py");
      fs.writeFileSync(backupFile, "return a - b\n", "utf-8");
      fs.writeFileSync(targetFile, "return a + b\n", "utf-8");

      fs.writeFileSync(
        path.join(tmp, ".butter", "backups", "index.json"),
        JSON.stringify([
          {
            id: 1,
            session_id: "sess1",
            target_path: "calc.py",
            backup_path: ".butter/backups/sess1/1-calc.py",
            existed: true,
            created_at: "2026-12-25T10:00:00Z",
            tool_name: "edit_file",
          },
        ]),
        "utf-8"
      );

      const latest = loadLatestBackup(tmp);
      assert.ok(latest);
      const diffPaths = resolveBackupDiffPaths(tmp, latest);
      assert.equal(diffPaths.beforePath, path.resolve(backupFile));
      assert.equal(diffPaths.afterPath, path.resolve(targetFile));
      assert.ok(diffPaths.title.includes("calc.py (#1)"));

      // Escape attempt must throw
      assert.throws(
        () =>
          resolveBackupDiffPaths(tmp, {
            ...latest,
            target_path: "../outside.py",
          }),
        /outside workspace/
      );
    } finally {
      fs.rmSync(tmp, { recursive: true, force: true });
    }
  });
});
