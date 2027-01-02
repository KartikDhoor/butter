import * as cp from "node:child_process";
import * as vscode from "vscode";
import { ButterChatViewProvider } from "./chatView";
import { HunkReviewManager } from "./hunkReview";
import { registerButterModelPicker } from "./modelPicker";
import { ButterServeClient, parseServeHandshake } from "./serveClient";
import {
  buildEditorContext,
  collectDiagnostics,
  writeEditorContext,
} from "./editorContext";
import {
  loadLatestBackup,
  openButterTerminal,
  resolveBackupDiffPaths,
  sendAskSelection,
} from "./butterTerminal";

function workspaceFolderPath(): string | undefined {
  return vscode.workspace.workspaceFolders?.[0]?.uri.fsPath;
}

function openTabPaths(): string[] {
  const paths: string[] = [];
  for (const group of vscode.window.tabGroups.all) {
    for (const tab of group.tabs) {
      const input = tab.input;
      if (input instanceof vscode.TabInputText) {
        paths.push(input.uri.fsPath);
      } else if (input instanceof vscode.TabInputTextDiff) {
        if (input.original.scheme === "file") {
          paths.push(input.original.fsPath);
        }
      }
    }
  }
  return paths;
}

function fileDiagnostics(): Array<readonly [string, ReadonlyArray<vscode.Diagnostic>]> {
  return vscode.languages
    .getDiagnostics()
    .filter(([uri]) => uri.scheme === "file")
    .map(([uri, list]) => [uri.fsPath, list] as const);
}

export function publishEditorContext(): string | undefined {
  const folder = workspaceFolderPath();
  if (!folder) {
    return undefined;
  }
  try {
    const active = vscode.window.activeTextEditor?.document.uri.fsPath;
    const context = buildEditorContext(folder, {
      activeFile: active,
      openFiles: openTabPaths(),
      diagnostics: collectDiagnostics(folder, fileDiagnostics()),
    });
    return writeEditorContext(folder, context);
  } catch {
    // Context publishing must never break the editor.
    return undefined;
  }
}

export function activate(context: vscode.ExtensionContext): void {
  let timer: ReturnType<typeof setTimeout> | undefined;
  const schedulePublish = (): void => {
    if (timer !== undefined) {
      clearTimeout(timer);
    }
    timer = setTimeout(() => {
      timer = undefined;
      publishEditorContext();
    }, 250);
  };

  schedulePublish();

  const chatProvider = new ButterChatViewProvider();
  const chatReg = vscode.window.registerWebviewViewProvider(
    ButterChatViewProvider.viewType,
    chatProvider,
    { webviewOptions: { retainContextWhenHidden: true } }
  );
  if (!context.globalState.get<boolean>("butter.movedToRightSidebar")) {
    void context.globalState.update("butter.movedToRightSidebar", true);
    setTimeout(() => {
      void Promise.resolve(
        vscode.commands.executeCommand("workbench.action.moveViewToSecondarySideBar")
      ).catch(() => {});
    }, 1500);
  }
  const hunkReview = new HunkReviewManager();
  context.subscriptions.push(hunkReview);
  let activeClient: ButterServeClient | undefined;
  let serverProc: cp.ChildProcess | undefined;

  const ensureServerStarted = (): void => {
    const folder = vscode.workspace.workspaceFolders?.[0]?.uri.fsPath;
    if (!folder) {
      chatProvider.postStatus("Open a workspace folder first.", true);
      return;
    }
    if (serverProc && !serverProc.killed) {
      return;
    }
    const candidates = [
      `${folder}\\.venv\\Scripts\\butter.exe`,
      "D:\\butter\\.venv\\Scripts\\butter.exe",
      "butter",
    ];
    const bin = candidates.find((p) => p === "butter" || require("node:fs").existsSync(p)) ?? "butter";
    chatProvider.postStatus("Starting Butter server & checking Ollama...");
    serverProc = cp.spawn(bin, ["serve", "--workspace", folder], { cwd: folder });
    let buf = "";
    serverProc.stdout?.on("data", (chunk: Buffer) => {
      buf += chunk.toString("utf8");
      const lines = buf.split("\n");
      buf = lines.pop() ?? "";
      for (const line of lines) {
        const hs = parseServeHandshake(line);
        if (hs) {
          activeClient = new ButterServeClient(hs);
          hunkReview.setClient(activeClient);
          void chatProvider.setClient(activeClient);
        } else if (line.trim()) {
          chatProvider.postStatus(line.trim());
        }
      }
    });
    serverProc.stderr?.on("data", (chunk: Buffer) => {
      const clean = chunk.toString("utf8").replace(/\x1b\[[0-9;]*m/g, "").trim();
      if (!clean) {
        return;
      }
      const firstLine = clean.split("\n").find((l) => l.trim().length > 0)?.trim() ?? "";
      if (!firstLine || /^\[?(INFO|DEBUG)\]?/i.test(firstLine)) {
        return;
      }
      chatProvider.postStatus(firstLine, true);
    });
    serverProc.on("error", (err) => {
      chatProvider.postStatus(`Failed to start Butter: ${err.message}`, true);
    });
    serverProc.on("exit", (code) => {
      serverProc = undefined;
      if (!activeClient) {
        chatProvider.postStatus(`Butter server exited (code ${code ?? "?"}).`, true);
      }
    });
  };

  chatProvider.setEnsureServer(ensureServerStarted);

  const startServerCmd = vscode.commands.registerCommand("butter.startServer", () => {
    const folder = vscode.workspace.workspaceFolders?.[0]?.uri.fsPath;
    if (!folder) {
      vscode.window.showWarningMessage("Open a workspace folder first.");
      return;
    }
    ensureServerStarted();
    vscode.window.showInformationMessage("Butter server starting...");
  });

  registerButterModelPicker(context, () => activeClient);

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

  const saveWatcher = vscode.workspace.onDidSaveTextDocument(() => schedulePublish());
  const activeWatcher = vscode.window.onDidChangeActiveTextEditor(() => schedulePublish());
  const focusWatcher = vscode.window.onDidChangeWindowState((state) => {
    if (state.focused) {
      schedulePublish();
    }
  });
  const closeWatcher = vscode.window.tabGroups.onDidChangeTabs(() => schedulePublish());
  const diagWatcher = vscode.languages.onDidChangeDiagnostics(() => schedulePublish());

  context.subscriptions.push(
    chatReg,
    startServerCmd,
    openCmd,
    askCmd,
    diffCmd,
    saveWatcher,
    activeWatcher,
    focusWatcher,
    closeWatcher,
    diagWatcher,
    {
      dispose: () => {
        if (timer !== undefined) {
          clearTimeout(timer);
        }
        serverProc?.kill();
      },
    }
  );
}

export function deactivate(): void {
  // Nothing to clean up.
}
