import * as vscode from "vscode";
import {
  loadLatestBackup,
  openButterTerminal,
  resolveBackupDiffPaths,
  sendAskSelection,
} from "./butterTerminal";

export function activate(context: vscode.ExtensionContext): void {
  const openCmd = vscode.commands.registerCommand("butter.openTerminal", () => {
    const folder = vscode.workspace.workspaceFolders?.[0]?.uri.fsPath;
    openButterTerminal(vscode, folder);
  });

  const askCmd = vscode.commands.registerCommand("butter.askSelection", async () => {
    const folder = vscode.workspace.workspaceFolders?.[0]?.uri.fsPath;
    const editor = vscode.window.activeTextEditor;
    if (!folder || !editor) {
      vscode.window.showWarningMessage("Open a workspace file and select code first.");
      return;
    }
    const sel = editor.selection;
    const startLine = sel.start.line + 1;
    const endLine = sel.end.line + 1;
    const prompt = await vscode.window.showInputBox({
      prompt: "Question for Butter about this selection (optional)",
      placeHolder: "Explain or review this selection",
    });
    if (prompt === undefined) {
      return;
    }
    try {
      sendAskSelection(vscode, folder, editor.document.uri.fsPath, startLine, endLine, prompt);
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      vscode.window.showErrorMessage(msg);
    }
  });

  const diffCmd = vscode.commands.registerCommand("butter.diffLatestBackup", async () => {
    const folder = vscode.workspace.workspaceFolders?.[0]?.uri.fsPath;
    if (!folder) {
      vscode.window.showWarningMessage("Open a workspace folder first.");
      return;
    }
    try {
      const latest = loadLatestBackup(folder);
      if (!latest) {
        vscode.window.showInformationMessage("No Butter backups found in this workspace.");
        return;
      }
      const { beforePath, afterPath, title } = resolveBackupDiffPaths(folder, latest);
      await vscode.commands.executeCommand(
        "vscode.diff",
        vscode.Uri.file(beforePath),
        vscode.Uri.file(afterPath),
        title
      );
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      vscode.window.showErrorMessage(msg);
    }
  });

  context.subscriptions.push(openCmd, askCmd, diffCmd);
}

export function deactivate(): void {
  // Nothing to clean up.
}
