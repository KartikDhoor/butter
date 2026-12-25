import * as vscode from "vscode";
import { openButterTerminal } from "./butterTerminal";

export function activate(context: vscode.ExtensionContext): void {
  const disposable = vscode.commands.registerCommand("butter.openTerminal", () => {
    const folder = vscode.workspace.workspaceFolders?.[0]?.uri.fsPath;
    openButterTerminal(vscode, folder);
  });
  context.subscriptions.push(disposable);
}

export function deactivate(): void {
  // Nothing to clean up.
}
