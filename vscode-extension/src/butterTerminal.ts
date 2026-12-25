import type * as vscode from "vscode";

export const BUTTER_TERMINAL_NAME = "Butter";

export function quoteArg(value: string): string {
  if (/[\s"&|<>^()]/.test(value)) {
    return `"${value.replace(/"/g, '\\"')}"`;
  }
  return value;
}

export function buildButterCommand(workspacePath?: string): string {
  if (workspacePath && workspacePath.trim().length > 0) {
    return `butter --workspace ${quoteArg(workspacePath.trim())}`;
  }
  return "butter";
}

export function openButterTerminal(
  vscodeApi: Pick<typeof vscode, "window">,
  workspacePath?: string
): vscode.Terminal {
  const existing = vscodeApi.window.terminals.find(
    (t) => t.name === BUTTER_TERMINAL_NAME
  );
  const terminal = existing ?? vscodeApi.window.createTerminal(BUTTER_TERMINAL_NAME);
  terminal.show(true);
  if (!existing) {
    terminal.sendText(buildButterCommand(workspacePath), true);
  }
  return terminal;
}
