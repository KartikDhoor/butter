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
  private unsubscribeEvents?: () => void;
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
    if (this.unsubscribeEvents) {
      this.unsubscribeEvents();
      this.unsubscribeEvents = undefined;
    }
    this.client = client;
    this.unsubscribeEvents = client.subscribeEvents((ev) => {
      if (ev.event === "baselines_updated" || ev.event === "file_changed") {
        void this.refreshAllVisibleEditors();
      }
    });
    void this.refreshAllVisibleEditors();
  }

  private relPathFor(doc: vscode.TextDocument): string | undefined {
    const folder = vscode.workspace.workspaceFolders?.[0]?.uri.fsPath;
    if (!folder || doc.uri.scheme !== "file") return undefined;
    const rel = path.relative(folder, doc.uri.fsPath).replace(/\\/g, "/");
    if (!rel || rel.startsWith("..")) return undefined;
    return rel;
  }

  async refreshAllVisibleEditors(): Promise<void> {
    const editors = vscode.window.visibleTextEditors;
    if (!editors.length) {
      await this.refreshActiveEditor();
      return;
    }
    for (const editor of editors) {
      await this.refreshEditor(editor);
    }
    this.onDidChangeCodeLensesEmitter.fire();
  }

  async refreshActiveEditor(): Promise<void> {
    const editor = vscode.window.activeTextEditor;
    if (!editor) return;
    await this.refreshEditor(editor);
    this.onDidChangeCodeLensesEmitter.fire();
  }

  private async refreshEditor(editor: vscode.TextEditor): Promise<void> {
    if (!this.client) return;
    const rel = this.relPathFor(editor.document);
    if (!rel) return;
    try {
      const res = await this.client.getBaselineHunks(rel);
      const hunks = Array.isArray(res.hunks) ? (res.hunks as HunkItem[]) : [];
      if (hunks.length === 0) {
        this.cache.delete(rel);
        editor.setDecorations(this.addDeco, []);
        editor.setDecorations(this.delDeco, []);
      } else {
        this.cache.set(rel, hunks);
        this.applyDecorations(editor, hunks);
      }
    } catch {
      this.cache.delete(rel);
      editor.setDecorations(this.addDeco, []);
      editor.setDecorations(this.delDeco, []);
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
