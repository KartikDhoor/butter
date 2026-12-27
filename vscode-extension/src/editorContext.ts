import * as fs from "node:fs";
import * as path from "node:path";

import { toWorkspaceRelative } from "./butterTerminal";

export const EDITOR_CONTEXT_RELATIVE = path.join(".butter", "editor-context.json");
export const EDITOR_CONTEXT_VERSION = 1;
export const MAX_OPEN_TABS = 20;
export const MAX_DIAGNOSTICS = 50;
export const MAX_MESSAGE_CHARS = 160;

export interface DiagnosticInput {
  file: string;
  line: number;
  message: string;
  severity?: string;
}

export interface EditorContext {
  version: number;
  generated_at: string;
  active_file: string;
  open_tabs: string[];
  diagnostics: DiagnosticInput[];
}

export interface EditorContextInput {
  activeFile?: string | undefined;
  openFiles: readonly string[];
  diagnostics: readonly DiagnosticInput[];
  generatedAt?: string;
}

export interface RawDiagnostic {
  message: string;
  severity: number;
  range: { start: { line: number } };
}

const SEVERITY_NAMES = ["error", "warning", "information", "hint"] as const;

export function severityName(severity: number): string {
  if (!Number.isFinite(severity) || severity < 0 || severity >= SEVERITY_NAMES.length) {
    return "error";
  }
  return SEVERITY_NAMES[Math.floor(severity)] ?? "error";
}

export function cleanMessage(message: string): string {
  const collapsed = String(message).replace(/\s+/g, " ").trim();
  if (collapsed.length > MAX_MESSAGE_CHARS) {
    return `${collapsed.slice(0, MAX_MESSAGE_CHARS)}...`;
  }
  return collapsed || "(no message)";
}

function relativeOrEmpty(workspaceRoot: string, filePath: string): string {
  try {
    return toWorkspaceRelative(workspaceRoot, filePath);
  } catch {
    return "";
  }
}

export function buildEditorContext(
  workspaceRoot: string,
  input: EditorContextInput
): EditorContext {
  const activeFile = input.activeFile ? relativeOrEmpty(workspaceRoot, input.activeFile) : "";
  const tabs: string[] = [];
  for (const file of input.openFiles) {
    const rel = relativeOrEmpty(workspaceRoot, file);
    if (rel && rel !== activeFile && !tabs.includes(rel)) {
      tabs.push(rel);
    }
    if (tabs.length >= MAX_OPEN_TABS) {
      break;
    }
  }
  if (activeFile) {
    tabs.unshift(activeFile);
  }

  const diagnostics: DiagnosticInput[] = [];
  for (const diag of input.diagnostics) {
    if (diagnostics.length >= MAX_DIAGNOSTICS) {
      break;
    }
    const rel = relativeOrEmpty(workspaceRoot, diag.file);
    if (!rel) {
      continue;
    }
    const line = Number.isFinite(diag.line) ? Math.max(1, Math.floor(diag.line)) : 1;
    diagnostics.push({
      file: rel,
      line,
      message: cleanMessage(diag.message),
      severity: diag.severity ?? "error",
    });
  }

  return {
    version: EDITOR_CONTEXT_VERSION,
    generated_at: input.generatedAt ?? new Date().toISOString(),
    active_file: activeFile,
    open_tabs: tabs.slice(0, MAX_OPEN_TABS),
    diagnostics,
  };
}

export function collectDiagnostics(
  workspaceRoot: string,
  entries: ReadonlyArray<readonly [string, ReadonlyArray<RawDiagnostic>]>
): DiagnosticInput[] {
  const out: DiagnosticInput[] = [];
  for (const [file, list] of entries) {
    const rel = relativeOrEmpty(workspaceRoot, file);
    if (!rel) {
      continue;
    }
    for (const diag of list) {
      if (out.length >= MAX_DIAGNOSTICS) {
        return out;
      }
      out.push({
        file: rel,
        line: (diag.range?.start?.line ?? 0) + 1,
        message: cleanMessage(diag.message),
        severity: severityName(diag.severity),
      });
    }
  }
  return out;
}

export function editorContextPath(workspaceRoot: string): string {
  return path.join(path.resolve(workspaceRoot), EDITOR_CONTEXT_RELATIVE);
}

export function writeEditorContext(workspaceRoot: string, context: EditorContext): string {
  const target = editorContextPath(workspaceRoot);
  fs.mkdirSync(path.dirname(target), { recursive: true });
  const tmp = `${target}.${process.pid}.tmp`;
  fs.writeFileSync(tmp, `${JSON.stringify(context, null, 2)}\n`, "utf-8");
  fs.renameSync(tmp, target);
  return target;
}
