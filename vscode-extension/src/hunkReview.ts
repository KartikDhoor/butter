import * as path from "path";
import * as vscode from "vscode";
import { ButterServeClient } from "./serveClient";

export interface HunkItem {
  hunk_id: string;
  old_start: number;
  old_count: number;
  new_start: number;
  new_count: number;
  old_lines: string[];
  new_lines: string[];
}

export class HunkReviewManager implements vscode.CodeLensProvider, vscode.Disposable {
  private client?: ButterServeClient;
  private readonly onDidChangeCodeLensesEmitter = new vscode.EventEmitter<void>();
  public readonly onDidChangeCodeLenses = this.onDidChangeCodeLensesEmitter.event;
  private readonly addDeco = vscode.window.createTextEditorDecorationType({
    backgroundColor: "rgba(52, 211, 153, 0.16)",
    isWholeLine: true,
  });
  private readonly delDeco = vscode.window.createTextEditorDecorationType({
    after: { color: "#f87171", margin: "0 0 0 12px" },
  });
  private cache = new Map<string, HunkItem[]>();
  private disposables: vscode.Disposable[] = [];

  constructor() {
    this.disposables.push(
      vscode.languages.registerCodeLensProvider({ scheme: "file" }, this),
      vscode.window.onDidChangeActiveTextEditor(() => void this.refreshActiveEditor()),
      vscode.commands.registerCommand(
        "butter.acceptHunk",
        async (relPath: string, hunkId: string) => {
          if (!this.client) return;
          await this.client.acceptHunk(relPath, hunkId);
          await this.refreshActiveEditor();
        }
      ),
      vscode.commands.registerCommand(
        "butter.rejectHunk",
        async (relPath: string, hunkId: string) => {
          if (!this.client) return;
          const res = await this.client.rejectHunk(relPath, hunkId);
          if (res.conflict) {
            vscode.window.showWarningMessage(String(res.error || "Hunk conflict detected."));
          }
          await this.refreshActiveEditor();
        }
      )
    );
  }

  setClient(client: ButterServeClient): void {
    this.client = client;
    void this.refreshActiveEditor();
  }

  private relPathFor(doc: vscode.TextDocument): string | undefined {
    const folder = vscode.workspace.workspaceFolders?.[0]?.uri.fsPath;
    if (!folder || doc.uri.scheme !== "file") return undefined;
    const rel = path.relative(folder, doc.uri.fsPath).replace(/\\/g, "/");
    if (!rel || rel.startsWith("..")) return undefined;
    return rel;
  }

  async refreshActiveEditor(): Promise<void> {
    const editor = vscode.window.activeTextEditor;
    if (!editor || !this.client) return;
    const rel = this.relPathFor(editor.document);
    if (!rel) return;
    try {
      const res = await this.client.getBaselineHunks(rel);
      const hunks = Array.isArray(res.hunks) ? (res.hunks as HunkItem[]) : [];
      this.cache.set(rel, hunks);
      this.applyDecorations(editor, hunks);
      this.onDidChangeCodeLensesEmitter.fire();
    } catch {
      this.cache.delete(rel);
    }
  }

  private applyDecorations(editor: vscode.TextEditor, hunks: HunkItem[]): void {
    const addRanges: vscode.Range[] = [];
    const delOpts: vscode.DecorationOptions[] = [];
    const maxLine = Math.max(0, editor.document.lineCount - 1);
    for (const h of hunks) {
      const start = Math.max(0, Math.min(maxLine, (h.new_start || 1) - 1));
      const count = Math.max(1, h.new_count || 1);
      const end = Math.min(maxLine, start + count - 1);
      if (h.new_count > 0) {
        addRanges.push(new vscode.Range(start, 0, end, 0));
      }
      if (Array.isArray(h.old_lines) && h.old_lines.length > 0) {
        const preview = h.old_lines.map((l) => "- " + l.trimEnd()).join(" | ").slice(0, 120);
        delOpts.push({
          range: new vscode.Range(start, 0, start, 0),
          renderOptions: { after: { contentText: `  ${preview}` } },
        });
      }
    }
    editor.setDecorations(this.addDeco, addRanges);
    editor.setDecorations(this.delDeco, delOpts);
  }

  provideCodeLenses(document: vscode.TextDocument): vscode.CodeLens[] {
    const rel = this.relPathFor(document);
    if (!rel) return [];
    const hunks = this.cache.get(rel) || [];
    const lenses: vscode.CodeLens[] = [];
    for (const h of hunks) {
      const ln = Math.max(0, Math.min(document.lineCount - 1, (h.new_start || 1) - 1));
      const range = new vscode.Range(ln, 0, ln, 0);
      lenses.push(
        new vscode.CodeLens(range, {
          title: "$(check) Accept Hunk",
          command: "butter.acceptHunk",
          arguments: [rel, h.hunk_id],
        }),
        new vscode.CodeLens(range, {
          title: "$(discard) Reject Hunk",
          command: "butter.rejectHunk",
          arguments: [rel, h.hunk_id],
        })
      );
    }
    return lenses;
  }

  dispose(): void {
    this.addDeco.dispose();
    this.delDeco.dispose();
    this.onDidChangeCodeLensesEmitter.dispose();
    for (const d of this.disposables) d.dispose();
  }
}
