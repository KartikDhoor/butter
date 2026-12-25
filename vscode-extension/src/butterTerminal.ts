import * as fs from "node:fs";
import * as path from "node:path";
import type * as vscode from "vscode";

export const BUTTER_TERMINAL_NAME = "Butter";

export interface BackupEntry {
  id: number;
  session_id: string;
  target_path: string;
  backup_path: string | null;
  existed: boolean;
  created_at: string;
  tool_name?: string;
}

export function quoteArg(value: string): string {
  if (/[\s"&|<>^()]/.test(value)) {
    return `"${value.replace(/"/g, '\\"')}"`;
  }
  return value;
}

export function isInsideWorkspace(workspaceRoot: string, candidatePath: string): boolean {
  const rootResolved = path.resolve(workspaceRoot);
  const targetResolved = path.isAbsolute(candidatePath)
    ? path.resolve(candidatePath)
    : path.resolve(rootResolved, candidatePath);
  const rel = path.relative(rootResolved, targetResolved);
  if (rel === "" || rel === ".") {
    return true;
  }
  if (rel.startsWith("..") || path.isAbsolute(rel)) {
    return false;
  }
  return true;
}

export function toWorkspaceRelative(workspaceRoot: string, filePath: string): string {
  if (!isInsideWorkspace(workspaceRoot, filePath)) {
    throw new Error(`Refusing file outside workspace: ${filePath}`);
  }
  const rootResolved = path.resolve(workspaceRoot);
  const targetResolved = path.isAbsolute(filePath)
    ? path.resolve(filePath)
    : path.resolve(rootResolved, filePath);
  return path.relative(rootResolved, targetResolved).replace(/\\/g, "/");
}

export function buildButterCommand(workspacePath?: string): string {
  if (workspacePath && workspacePath.trim().length > 0) {
    return `butter --workspace ${quoteArg(workspacePath.trim())}`;
  }
  return "butter";
}

export function buildAskSelectionCommand(
  workspacePath: string,
  filePath: string,
  startLine: number,
  endLine: number,
  prompt?: string
): string {
  const relFile = toWorkspaceRelative(workspacePath, filePath);
  const s = Math.max(1, Math.floor(startLine));
  const e = Math.max(s, Math.floor(endLine));
  const parts = [
    "butter",
    "--workspace",
    quoteArg(path.resolve(workspacePath)),
    "--file",
    quoteArg(relFile),
    "--selection",
    `${s}-${e}`,
  ];
  if (prompt && prompt.trim().length > 0) {
    parts.push(quoteArg(prompt.trim()));
  }
  return parts.join(" ");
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

export function sendAskSelection(
  vscodeApi: Pick<typeof vscode, "window">,
  workspacePath: string,
  filePath: string,
  startLine: number,
  endLine: number,
  prompt?: string
): vscode.Terminal {
  const cmd = buildAskSelectionCommand(workspacePath, filePath, startLine, endLine, prompt);
  const existing = vscodeApi.window.terminals.find(
    (t) => t.name === BUTTER_TERMINAL_NAME
  );
  const terminal = existing ?? vscodeApi.window.createTerminal(BUTTER_TERMINAL_NAME);
  terminal.show(true);
  terminal.sendText(cmd, true);
  return terminal;
}

export function loadLatestBackup(workspaceRoot: string): BackupEntry | null {
  const indexPath = path.join(path.resolve(workspaceRoot), ".butter", "backups", "index.json");
  if (!fs.existsSync(indexPath)) {
    return null;
  }
  const raw = JSON.parse(fs.readFileSync(indexPath, "utf-8")) as unknown;
  if (!Array.isArray(raw) || raw.length === 0) {
    return null;
  }
  const latest = raw[raw.length - 1] as BackupEntry;
  if (!latest || typeof latest.target_path !== "string") {
    return null;
  }
  if (!isInsideWorkspace(workspaceRoot, latest.target_path)) {
    throw new Error(`Backup target escapes workspace: ${latest.target_path}`);
  }
  if (latest.backup_path && !isInsideWorkspace(workspaceRoot, latest.backup_path)) {
    throw new Error(`Backup file escapes workspace: ${latest.backup_path}`);
  }
  return latest;
}

export function resolveBackupDiffPaths(
  workspaceRoot: string,
  entry: BackupEntry
): { beforePath: string; afterPath: string; title: string } {
  const root = path.resolve(workspaceRoot);
  const afterPath = path.resolve(root, entry.target_path);
  if (!isInsideWorkspace(root, afterPath)) {
    throw new Error(`Refusing diff outside workspace: ${entry.target_path}`);
  }
  if (!entry.existed || !entry.backup_path) {
    throw new Error("Latest backup is for a newly created file (no prior version to diff).");
  }
  const beforePath = path.resolve(root, entry.backup_path);
  if (!isInsideWorkspace(root, beforePath)) {
    throw new Error(`Refusing backup path outside workspace: ${entry.backup_path}`);
  }
  const rel = toWorkspaceRelative(root, afterPath);
  return {
    beforePath,
    afterPath,
    title: `Butter Backup Diff: ${rel} (#${entry.id})`,
  };
}
