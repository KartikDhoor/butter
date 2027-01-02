import * as vscode from "vscode";
import { ButterServeClient, ServeEvent } from "./serveClient";

export class ButterChatViewProvider implements vscode.WebviewViewProvider {
  public static readonly viewType = "butter.chatView";
  private view?: vscode.WebviewView;
  private client?: ButterServeClient;
  private unsubscribe?: () => void;
  private onEnsureServer?: () => void;
  private pendingPrompt?: string;

  setEnsureServer(fn: () => void): void {
    this.onEnsureServer = fn;
  }

  postStatus(statusText: string, isError = false): void {
    this.view?.webview.postMessage({ type: "status", text: statusText, isError });
  }

  async setClient(client: ButterServeClient): Promise<void> {
    this.unsubscribe?.();
    this.client = client;
    this.unsubscribe = client.subscribeEvents((ev: ServeEvent) => {
      this.view?.webview.postMessage({ type: "serveEvent", event: ev.event, data: ev.data });
    });
    this.postStatus("Connected to Butter server");
    try {
      const healthRes = await client.getHealth();
      const caps = Array.isArray(healthRes.capabilities) ? healthRes.capabilities : [];
      if (!caps.includes("attachments_v2")) {
        const warnMsg = "butter serve is older than the extension, please restart it";
        this.postStatus(warnMsg, true);
        this.view?.webview.postMessage({
          type: "serveEvent",
          event: "context_notice",
          data: { message: warnMsg },
        });
      }
    } catch {
      // Ignore startup health check error
    }
    try {
      const modelsRes = await client.getModels();
      this.view?.webview.postMessage({ type: "models", models: modelsRes.models ?? [] });
      const modesRes = await client.getModes();
      this.view?.webview.postMessage({ type: "modes", modes: modesRes.modes ?? [] });
      const settingsRes = await client.requestJson("GET", "/settings");
      if (typeof settingsRes.provider === "string" && typeof settingsRes.model === "string" && settingsRes.model) {
        this.view?.webview.postMessage({
          type: "activeModel",
          provider: settingsRes.provider,
          model: settingsRes.model,
        });
      }
      if (Array.isArray(settingsRes.keys)) {
        this.view?.webview.postMessage({ type: "keysStatus", keys: settingsRes.keys });
      }
      const baseRes = await client.getBaselines();
      this.view?.webview.postMessage({ type: "baselines", entries: baseRes.entries ?? [] });
    } catch {
      // Ignore initial model/mode fetch errors
    }
    if (this.pendingPrompt) {
      const p = this.pendingPrompt;
      this.pendingPrompt = undefined;
      await client.sendTask(p);
    }
  }

  resolveWebviewView(webviewView: vscode.WebviewView): void {
    this.view = webviewView;
    webviewView.webview.options = { enableScripts: true };
    webviewView.webview.html = this.getHtml();

    if (this.client) {
      void this.client.getModels().then((modelsRes) => {
        this.view?.webview.postMessage({ type: "models", models: modelsRes.models ?? [] });
      });
    } else if (this.onEnsureServer) {
      this.onEnsureServer();
    }

    webviewView.webview.onDidReceiveMessage(async (msg: Record<string, unknown>) => {
      if (!this.client) {
        if (msg.type === "sendTask" && typeof msg.prompt === "string") {
          this.pendingPrompt = msg.prompt;
        }
        this.onEnsureServer?.();
        this.postStatus("Starting Butter server & checking Ollama...");
        return;
      }
      if (msg.type === "webviewReady") {
        this.client?.requestJson("POST", "/extras/ensure", {}).catch(() => {});
        try {
          const settingsRes = await this.client.requestJson("GET", "/settings");
          if (typeof settingsRes.provider === "string" && typeof settingsRes.model === "string" && settingsRes.model) {
            webviewView.webview.postMessage({
              type: "activeModel",
              provider: settingsRes.provider,
              model: settingsRes.model,
            });
          }
          if (Array.isArray(settingsRes.keys)) {
            webviewView.webview.postMessage({ type: "keysStatus", keys: settingsRes.keys });
          }
          const modelsRes = await this.client.getModels();
          webviewView.webview.postMessage({ type: "models", models: modelsRes.models ?? [] });
        } catch {
          // Ignore startup sync errors
        }
      } else if (msg.type === "sendTask" && typeof msg.prompt === "string") {
        const atts = Array.isArray(msg.attachments)
          ? (msg.attachments as Array<{ path?: string; id?: string }>)
          : undefined;
        await this.client.sendTask(msg.prompt, atts);
      } else if (msg.type === "pickAttachment") {
        const picked = await vscode.window.showOpenDialog({
          canSelectMany: true,
          openLabel: "Attach to Butter",
          filters: {
            "Documents, Code & Images": [
              "txt", "md", "py", "ts", "js", "json", "csv",
              "pdf", "docx", "xlsx", "png", "jpg", "jpeg", "webp",
            ],
            "All Files": ["*"],
          },
        });
        if (picked && picked.length > 0 && this.client) {
          const fsMod = await import("fs");
          const pathMod = await import("path");
          const mimeMap: Record<string, string> = {
            ".png": "image/png",
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
            ".webp": "image/webp",
          };
          for (const uri of picked) {
            const fname = pathMod.basename(uri.fsPath);
            const tempId = `tmp-${Date.now()}-${Math.random().toString(36).slice(2, 7)}`;
            try {
              const rawBytes = fsMod.readFileSync(uri.fsPath);
              const b64 = rawBytes.toString("base64");
              const mime = mimeMap[pathMod.extname(fname).toLowerCase()];
              const previewDataUrl =
                mime && rawBytes.length <= 2 * 1024 * 1024
                  ? `data:${mime};base64,${b64}`
                  : undefined;
              webviewView.webview.postMessage({
                type: "attachmentAttaching",
                tempId,
                name: fname,
                previewDataUrl,
              });
              const res = await this.client.uploadAttachment(fname, b64, "picker");
              if (!res || !res.attachment || typeof res.error === "string" || res.ok === false) {
                const reason =
                  res && typeof res.error === "string" && res.error
                    ? res.error
                    : "no attachment returned";
                webviewView.webview.postMessage({
                  type: "attachmentFailed",
                  tempId,
                  name: fname,
                  error: `Could not attach ${fname}: ${reason}. If this says 404, restart butter serve.`,
                });
              } else {
                webviewView.webview.postMessage({
                  type: "attachmentUploaded",
                  tempId,
                  attachment: res.attachment,
                });
              }
            } catch (err) {
              const reason = err instanceof Error ? err.message : String(err);
              webviewView.webview.postMessage({
                type: "attachmentFailed",
                tempId,
                name: fname,
                error: `Could not attach ${fname}: ${reason}. If this says 404, restart butter serve.`,
              });
            }
          }
        }
      } else if (
        msg.type === "uploadAttachmentBytes" &&
        typeof msg.name === "string" &&
        typeof msg.contentBase64 === "string"
      ) {
        const tempId = typeof msg.tempId === "string" ? msg.tempId : undefined;
        if (this.client) {
          try {
            const res = await this.client.uploadAttachment(
              msg.name,
              msg.contentBase64,
              typeof msg.source === "string" ? msg.source : "drop"
            );
            if (!res || !res.attachment || typeof res.error === "string" || res.ok === false) {
              const reason =
                res && typeof res.error === "string" && res.error
                  ? res.error
                  : "no attachment returned";
              webviewView.webview.postMessage({
                type: "attachmentFailed",
                tempId,
                name: msg.name,
                error: `Could not attach ${msg.name}: ${reason}. If this says 404, restart butter serve.`,
              });
            } else {
              webviewView.webview.postMessage({
                type: "attachmentUploaded",
                tempId,
                attachment: res.attachment,
              });
            }
          } catch (err) {
            const reason = err instanceof Error ? err.message : String(err);
            webviewView.webview.postMessage({
              type: "attachmentFailed",
              tempId,
              name: msg.name,
              error: `Could not attach ${msg.name}: ${reason}. If this says 404, restart butter serve.`,
            });
          }
        } else {
          webviewView.webview.postMessage({
            type: "attachmentFailed",
            tempId,
            name: msg.name,
            error: `Could not attach ${msg.name}: Butter server is not connected. If this says 404, restart butter serve.`,
          });
        }
      } else if (msg.type === "listFiles" && typeof msg.query === "string") {
        try {
          const res = await this.client.getFiles(msg.query, 8);
          let recentAtts: Array<Record<string, unknown>> = [];
          try {
            const attRes = await this.client.listAttachments();
            recentAtts = Array.isArray(attRes.attachments) ? attRes.attachments.slice(0, 4) : [];
          } catch {
            // Optional when server is older
          }
          webviewView.webview.postMessage({
            type: "files",
            files: res.files ?? [],
            recentAttachments: recentAtts,
          });
        } catch (err) {
          webviewView.webview.postMessage({ type: "files", files: [], error: String(err) });
        }
      } else if (msg.type === "stopTask") {
        await this.client.stopTask();
      } else if (msg.type === "startServer") {
        this.onEnsureServer?.();
      } else if (msg.type === "viewLogs") {
        await vscode.commands.executeCommand("workbench.action.output.show");
      } else if (msg.type === "retryTask") {
        await this.client.retryTask();
      } else if (msg.type === "openDiff") {
        const folder = vscode.workspace.workspaceFolders?.[0]?.uri.fsPath;
        const relPath = typeof msg.path === "string" ? msg.path : "";
        if (folder && relPath) {
          const pathMod = await import("path");
          const fsMod = await import("fs");
          const full = pathMod.resolve(folder, relPath);
          if (full.startsWith(pathMod.resolve(folder))) {
            // Check if a baseline .orig snapshot exists for side-by-side vscode.diff
            const baseRoot = pathMod.join(folder, ".butter", "baselines");
            if (fsMod.existsSync(baseRoot)) {
              for (const sid of fsMod.readdirSync(baseRoot)) {
                const mPath = pathMod.join(baseRoot, sid, "manifest.json");
                if (!fsMod.existsSync(mPath)) continue;
                try {
                  const man = JSON.parse(fsMod.readFileSync(mPath, "utf8"));
                  const ent = man?.entries?.[relPath];
                  if (ent && ent.status === "pending" && ent.existed && ent.orig_blob) {
                    const origPath = pathMod.join(baseRoot, sid, ent.orig_blob);
                    if (fsMod.existsSync(origPath) && fsMod.existsSync(full)) {
                      await vscode.commands.executeCommand(
                        "vscode.diff",
                        vscode.Uri.file(origPath),
                        vscode.Uri.file(full),
                        `${pathMod.basename(relPath)} (Baseline ↔ Working)`
                      );
                      return;
                    }
                  }
                } catch {
                  // Ignore malformed manifest
                }
              }
            }
            if (fsMod.existsSync(full)) {
              await vscode.window.showTextDocument(vscode.Uri.file(full), { preview: true });
              return;
            }
          }
        }
        await vscode.commands.executeCommand("butter.diffLatestBackup");
      } else if (msg.type === "acceptBaseline") {
        try {
          const payload = msg.all
            ? { all: true }
            : { path: String(msg.path ?? "") };
          await this.client.acceptBaseline(payload);
        } catch {
          // Ignore
        }
      } else if (msg.type === "rejectBaseline") {
        try {
          const payload = msg.all
            ? { all: true, force: Boolean(msg.force) }
            : msg.message_id
              ? { message_id: String(msg.message_id), force: Boolean(msg.force) }
              : { path: String(msg.path ?? ""), force: Boolean(msg.force) };
          const res = await this.client.rejectBaseline(payload);
          if (res.conflict) {
            const pick = await vscode.window.showWarningMessage(
              String(res.error || "File was edited manually."),
              "Force Reject",
              "Keep My Edits"
            );
            if (pick === "Force Reject") {
              await this.client.rejectBaseline({ ...payload, force: true });
            }
          }
        } catch {
          // Ignore
        }
      } else if (msg.type === "listRuns") {
        try {
          const res = await this.client.getRuns();
          webviewView.webview.postMessage({ type: "runs", runs: res.runs ?? [] });
        } catch {
          webviewView.webview.postMessage({ type: "runs", runs: [] });
        }
      } else if (msg.type === "loadRunReport" && typeof msg.id === "string") {
        try {
          const res = await this.client.getRunReport(msg.id);
          webviewView.webview.postMessage({ type: "runReport", id: res.id, report: res.report });
        } catch (err) {
          webviewView.webview.postMessage({ type: "notice", message: `Report unavailable: ${String(err)}` });
        }
      } else if (msg.type === "newSession") {
        let prevId = "";
        try {
          const sList = await this.client.getSessions();
          const first = Array.isArray(sList.sessions) ? sList.sessions[0] : undefined;
          if (first && typeof first.id === "string") {
            prevId = first.id;
          }
        } catch {
          // Ignore
        }
        await this.client.newSession();
        if (msg.showToast) {
          webviewView.webview.postMessage({ type: "sessionSavedToast", previousSessionId: prevId });
        }
      } else if (
        msg.type === "permission" &&
        typeof msg.id === "string" &&
        (msg.choice === "y" || msg.choice === "n" || msg.choice === "a" || msg.choice === "x")
      ) {
        await this.client.sendPermission(msg.id, msg.choice);
      } else if (msg.type === "setMode" && typeof msg.mode === "string") {
        await this.client.updateSettings({ mode: msg.mode });
      } else if (msg.type === "setContextWindow" && typeof msg.tokens === "number") {
        const res = await this.client.updateSettings({ context_window_tokens: msg.tokens });
        webviewView.webview.postMessage({
          type: "notice",
          message: `Context window set to ${String(res.context_window_tokens ?? msg.tokens)} tokens.`,
        });
      } else if (msg.type === "setPermission" && typeof msg.permission === "string") {
        await this.client.updateSettings({ permission: msg.permission });
      } else if (
        msg.type === "setModel" &&
        typeof msg.provider === "string" &&
        typeof msg.model === "string"
      ) {
        const res = await this.client.updateSettings({
          provider: msg.provider,
          model: msg.model,
        });
        const realProv = String(res.provider ?? msg.provider);
        const realMod = String(res.model ?? msg.model);
        webviewView.webview.postMessage({
          type: "activeModel",
          provider: realProv,
          model: realMod,
        });
        webviewView.webview.postMessage({
          type: "notice",
          message: `Switched to ${realProv}:${realMod}`,
        });
      } else if (msg.type === "saveKey" && typeof msg.provider === "string" && typeof msg.secret === "string") {
        const res = await this.client.saveKey(msg.provider, msg.secret);
        webviewView.webview.postMessage({ type: "notice", message: String(res.message ?? "Key saved.") });
        if (Array.isArray(res.keys)) {
          webviewView.webview.postMessage({ type: "keysStatus", keys: res.keys });
        }
        try {
          const modRes = await this.client.getModels();
          webviewView.webview.postMessage({ type: "models", models: modRes.models ?? [] });
        } catch {
          // Ignore refresh errors
        }
      } else if (msg.type === "getSettings") {
        try {
          const settingsRes = await this.client.requestJson("GET", "/settings");
          let integrations: Record<string, unknown> = {};
          let attachmentsCount = 0;
          try {
            integrations = await this.client.requestJson("GET", "/integrations");
          } catch {
            // Optional
          }
          try {
            const attRes = await this.client.listAttachments();
            attachmentsCount = Array.isArray(attRes.attachments) ? attRes.attachments.length : 0;
          } catch {
            // Optional
          }
          if (typeof settingsRes.provider === "string" && typeof settingsRes.model === "string" && settingsRes.model) {
            webviewView.webview.postMessage({
              type: "activeModel",
              provider: settingsRes.provider,
              model: settingsRes.model,
            });
          }
          if (Array.isArray(settingsRes.keys)) {
            webviewView.webview.postMessage({ type: "keysStatus", keys: settingsRes.keys });
          }
          webviewView.webview.postMessage({
            type: "settingsState",
            settings: settingsRes,
            integrations,
            attachmentsCount,
          });
        } catch {
          // Ignore
        }
      } else if (msg.type === "searchControl" && typeof msg.action === "string") {
        try {
          const res = await this.client.requestJson("POST", "/integrations/search", { action: msg.action });
          webviewView.webview.postMessage({
            type: "searchControlResult",
            message: String(res.message ?? ""),
            searxng: res.searxng ?? {},
          });
        } catch (err) {
          webviewView.webview.postMessage({ type: "notice", message: String(err) });
        }
      } else if (msg.type === "mcpControl" && typeof msg.action === "string" && typeof msg.name === "string") {
        try {
          if (msg.action === "add") {
            const presetCmds: Record<string, string> = {
              fetch: "uvx mcp-server-fetch",
              searxng: "npx -y mcp-searxng",
              filesystem: "npx -y @modelcontextprotocol/server-filesystem .",
            };
            const cmdLine = presetCmds[msg.name.toLowerCase()] ?? msg.name;
            const picked = await vscode.window.showWarningMessage(
              `Add MCP preset '${msg.name}' to .butter/mcp.toml? Command: ${cmdLine}`,
              { modal: true },
              "Add"
            );
            if (picked !== "Add") {
              return;
            }
          }
          const res = await this.client.requestJson("POST", "/integrations/mcp", {
            action: msg.action,
            name: msg.name,
          });
          webviewView.webview.postMessage({
            type: "mcpControlResult",
            mcp_servers: res.mcp_servers ?? [],
          });
        } catch (err) {
          webviewView.webview.postMessage({ type: "notice", message: String(err) });
        }
      } else if (msg.type === "installExtra" && typeof msg.group === "string") {
        if (this.client) {
          try {
            await this.client.requestJson("POST", "/extras/install", {
              group: msg.group,
              always: Boolean(msg.always),
              attachment_id: typeof msg.attachmentId === "string" ? msg.attachmentId : "",
            });
          } catch (err) {
            webviewView.webview.postMessage({
              event: "extras_install_result",
              data: { ok: false, group: msg.group, message: String(err) },
            });
          }
        }
      } else if (msg.type === "retryAttachment" && typeof msg.id === "string") {
        if (this.client) {
          try {
            await this.client.requestJson("POST", "/attachments/retry", { id: msg.id });
          } catch (err) {
            webviewView.webview.postMessage({ type: "notice", message: String(err) });
          }
        }
      } else if (msg.type === "clearAttachments") {
        try {
          let count = 0;
          try {
            const listed = await this.client.listAttachments();
            count = Array.isArray(listed.attachments) ? listed.attachments.length : 0;
          } catch {
            // Fall back to 0 if list fails
          }
          const choice = await vscode.window.showWarningMessage(
            `Delete ${count} attachments? This cannot be undone.`,
            { modal: true },
            "Delete"
          );
          if (choice !== "Delete") {
            return;
          }
          const res = await this.client.requestJson("POST", "/attachments/clear", {});
          webviewView.webview.postMessage({
            type: "attachmentsCleared",
            cleared: Number(res.cleared ?? 0),
          });
        } catch (err) {
          webviewView.webview.postMessage({ type: "notice", message: String(err) });
        }
      } else if (msg.type === "refreshModels") {
        const res = await this.client.getModels();
        webviewView.webview.postMessage({ type: "models", models: res.models ?? [] });
      } else if (msg.type === "listSkills") {
        try {
          const res = await this.client.getSkills();
          webviewView.webview.postMessage({ type: "skills", skills: res.skills ?? [] });
        } catch (err) {
          webviewView.webview.postMessage({ type: "skills", skills: [], error: String(err) });
        }
      } else if (msg.type === "saveSkill" && typeof msg.name === "string") {
        try {
          const res = await this.client.saveSkill({
            name: msg.name,
            description: String(msg.description ?? ""),
            instructions: String(msg.instructions ?? ""),
            overwrite: Boolean(msg.overwrite),
          });
          webviewView.webview.postMessage({ type: "skills", skills: res.skills ?? [] });
        } catch (err) {
          const errStr = String(err);
          const isConflict = errStr.includes("409") || errStr.toLowerCase().includes("already exists");
          webviewView.webview.postMessage({
            type: "skillsError",
            error: errStr,
            conflict: isConflict,
          });
        }
      } else if (msg.type === "toggleSkill" && typeof msg.name === "string") {
        try {
          const res = await this.client.toggleSkill(msg.name, Boolean(msg.enabled));
          webviewView.webview.postMessage({ type: "skills", skills: res.skills ?? [] });
        } catch (err) {
          webviewView.webview.postMessage({ type: "skillsError", error: String(err) });
        }
      } else if (msg.type === "deleteSkill" && typeof msg.name === "string") {
        try {
          const res = await this.client.deleteSkill(msg.name);
          webviewView.webview.postMessage({ type: "skills", skills: res.skills ?? [] });
        } catch (err) {
          webviewView.webview.postMessage({ type: "skillsError", error: String(err) });
        }
      } else if (msg.type === "listSessions") {
        try {
          const res = await this.client.getSessions();
          webviewView.webview.postMessage({ type: "sessions", sessions: res.sessions ?? [] });
        } catch (err) {
          webviewView.webview.postMessage({
            type: "sessions",
            sessions: [],
            error: String(err),
          });
        }
      } else if (msg.type === "loadSession" && typeof msg.id === "string") {
        try {
          const res = await this.client.loadSession(msg.id);
          webviewView.webview.postMessage({
            type: "sessionLoaded",
            id: res.id,
            messages: res.messages ?? [],
          });
        } catch (err) {
          webviewView.webview.postMessage({ type: "notice", message: `Failed to load session: ${String(err)}` });
        }
      } else if (msg.type === "listModes") {
        try {
          const res = await this.client.getModes();
          webviewView.webview.postMessage({ type: "modes", modes: res.modes ?? [] });
        } catch {
          // Ignore
        }
      } else if (msg.type === "listTools") {
        try {
          const res = await this.client.getTools();
          let integrations: Record<string, unknown> = {};
          try {
            integrations = await this.client.requestJson("GET", "/integrations");
          } catch {
            // Optional on older servers
          }
          webviewView.webview.postMessage({
            type: "tools",
            tools: res.tools ?? [],
            mcp_hint: res.mcp_hint ?? "",
            integrations,
          });
        } catch {
          webviewView.webview.postMessage({ type: "tools", tools: [], mcp_hint: "", integrations: {} });
        }
      } else if (msg.type === "listMemory") {
        try {
          const res = await this.client.getMemory();
          webviewView.webview.postMessage({
            type: "memory",
            entries: res.facts ?? [],
          });
        } catch {
          webviewView.webview.postMessage({ type: "memory", entries: [] });
        }
      } else if (msg.type === "deleteMemory" && typeof msg.id === "string") {
        try {
          await this.client.deleteMemory(msg.id);
          const res = await this.client.getMemory();
          webviewView.webview.postMessage({
            type: "memory",
            entries: res.facts ?? [],
          });
        } catch {
          // Ignore
        }
      } else if (msg.type === "saveMode" && typeof msg.mode === "object" && msg.mode !== null) {
        try {
          const m = msg.mode as Record<string, unknown>;
          const res = msg.isNew
            ? await this.client.createMode(m)
            : await this.client.updateMode(String(m.id ?? ""), m);
          if (res.error) {
            webviewView.webview.postMessage({ type: "notice", message: `Mode error: ${String(res.error)}` });
          } else {
            const list = await this.client.getModes();
            webviewView.webview.postMessage({ type: "modes", modes: list.modes ?? [] });
          }
        } catch (err) {
          webviewView.webview.postMessage({ type: "notice", message: `Mode save failed: ${String(err)}` });
        }
      } else if (msg.type === "deleteMode" && typeof msg.id === "string") {
        try {
          await this.client.deleteMode(msg.id);
          const list = await this.client.getModes();
          webviewView.webview.postMessage({ type: "modes", modes: list.modes ?? [] });
        } catch {
          // Ignore
        }
      } else if (msg.type === "runCmd" && typeof msg.command === "string") {
        try {
          await this.client.runCommand(msg.command);
        } catch (err) {
          webviewView.webview.postMessage({ type: "notice", message: `Command failed: ${String(err)}` });
        }
      } else if (msg.type === "listRules") {
        try {
          const res = await this.client.getRules();
          webviewView.webview.postMessage({ type: "rules", data: res });
        } catch (err) {
          webviewView.webview.postMessage({ type: "rulesError", error: String(err) });
        }
      } else if (msg.type === "getRule" && typeof msg.name === "string") {
        try {
          const res = await this.client.getRule(msg.name);
          webviewView.webview.postMessage({ type: "ruleLoaded", rule: res.rule });
        } catch (err) {
          webviewView.webview.postMessage({ type: "rulesError", error: String(err) });
        }
      } else if (
        msg.type === "saveRule" &&
        typeof msg.name === "string" &&
        typeof msg.text === "string"
      ) {
        try {
          const isNew = Boolean(msg.isNew);
          const priority = typeof msg.priority === "number" ? msg.priority : 50;
          const enabled = typeof msg.enabled === "boolean" ? msg.enabled : true;
          const res = isNew
            ? await this.client.createRule({ name: msg.name, text: msg.text, enabled, priority })
            : await this.client.updateRule(msg.name, { text: msg.text, enabled, priority });
          if (res.error) {
            webviewView.webview.postMessage({ type: "rulesError", error: String(res.error) });
          } else {
            const list = await this.client.getRules();
            webviewView.webview.postMessage({ type: "rules", data: list });
          }
        } catch (err) {
          webviewView.webview.postMessage({ type: "rulesError", error: String(err) });
        }
      } else if (msg.type === "toggleRule" && typeof msg.name === "string") {
        try {
          await this.client.toggleRule(msg.name, Boolean(msg.enabled));
          const list = await this.client.getRules();
          webviewView.webview.postMessage({ type: "rules", data: list });
        } catch (err) {
          webviewView.webview.postMessage({ type: "rulesError", error: String(err) });
        }
      } else if (msg.type === "deleteRule" && typeof msg.name === "string") {
        try {
          await this.client.deleteRule(msg.name);
          const list = await this.client.getRules();
          webviewView.webview.postMessage({ type: "rules", data: list });
        } catch (err) {
          webviewView.webview.postMessage({ type: "rulesError", error: String(err) });
        }
      }
    });
  }

  private getHtml(): string {
    return `<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8" />
<style>
  * { box-sizing: border-box; }
  ::-webkit-scrollbar { width: 6px; height: 6px; }
  ::-webkit-scrollbar-track { background: transparent; }
  ::-webkit-scrollbar-thumb { background: var(--vscode-scrollbarSlider-background); border-radius: 3px; }
  ::-webkit-scrollbar-thumb:hover { background: var(--vscode-scrollbarSlider-hoverBackground); }
  html {
    height: 100%;
    margin: 0;
    padding: 0;
    overflow: hidden;
  }
  body {
    font-family: var(--vscode-font-family);
    font-size: 13px;
    padding: 0;
    margin: 0;
    height: 100%;
    display: flex;
    flex-direction: column;
    overflow: hidden;
    color: var(--vscode-foreground);
    background: var(--vscode-sideBar-background);
  }
  .topbar {
    flex-shrink: 0;
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: 8px 10px;
    border-bottom: 1px solid var(--vscode-panel-border);
  }
  .topbar-title { font-weight: 600; display: flex; align-items: center; gap: 6px; }
  .badge { background: #fbbf24; color: #111; font-weight: 700; border-radius: 4px; padding: 1px 6px; font-size: 11px; }
  .icon-btn {
    background: transparent;
    color: var(--vscode-foreground);
    border: 1px solid transparent;
    border-radius: 4px;
    padding: 4px 6px;
    cursor: pointer;
    display: inline-flex;
    align-items: center;
    justify-content: center;
  }
  .icon-btn svg { width: 14px; height: 14px; display: block; }
  .icon-btn:hover { background: var(--vscode-toolbar-hoverBackground); }
  #settingsPanel, #historyPanel, #cmdPanel, #rulesPanel, #skillsPanel, #modesPanel {
    display: none;
    padding: 12px;
    background: var(--vscode-sideBar-background);
    gap: 8px;
    flex-direction: column;
    flex: 1;
    min-height: 0;
    overflow-y: auto;
    overflow-x: hidden;
  }
  #settingsPanel.open, #historyPanel.open, #cmdPanel.open, #rulesPanel.open, #skillsPanel.open, #modesPanel.open { display: flex; }
  .page-hdr {
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding-bottom: 8px;
    border-bottom: 1px solid var(--vscode-panel-border);
    gap: 6px;
  }
  .back-btn {
    background: var(--vscode-button-secondaryBackground);
    color: var(--vscode-button-secondaryForeground);
    border: none;
    border-radius: 4px;
    padding: 3px 8px;
    font-size: 11px;
    cursor: pointer;
  }
  .back-btn:hover { opacity: 0.9; }
  .icon-btn.active {
    background: var(--vscode-toolbar-hoverBackground);
    border-color: var(--vscode-focusBorder, var(--vscode-panel-border));
  }
  .rule-row {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 6px;
    padding: 5px 6px;
    border: 1px solid var(--vscode-panel-border);
    border-radius: 5px;
    background: var(--vscode-editor-background);
    font-size: 12px;
  }
  .rule-meta { font-size: 10px; color: var(--vscode-descriptionForeground); }
  .rule-editor { display: none; flex-direction: column; gap: 5px; padding-top: 4px; border-top: 1px solid var(--vscode-panel-border); }
  .rule-editor.open { display: flex; }
  .rule-editor input, .rule-editor textarea {
    background: var(--vscode-input-background);
    color: var(--vscode-input-foreground);
    border: 1px solid var(--vscode-input-border, var(--vscode-panel-border));
    border-radius: 4px;
    padding: 4px 6px;
    font-size: 12px;
  }
  .hist-item {
    display: flex;
    flex-direction: column;
    gap: 2px;
    width: 100%;
    text-align: left;
    background: var(--vscode-editor-background);
    color: var(--vscode-foreground);
    border: 1px solid var(--vscode-panel-border);
    border-radius: 5px;
    padding: 6px 8px;
    cursor: pointer;
    font-size: 12px;
  }
  .hist-item:hover { background: var(--vscode-list-hoverBackground); }
  .hist-meta { font-size: 10px; color: var(--vscode-descriptionForeground); }
  .diff-card {
    flex-shrink: 0;
    border: 1px solid var(--vscode-panel-border);
    border-left: 3px solid #34d399;
    border-radius: 6px;
    padding: 6px 8px;
    background: var(--vscode-editor-background);
    font-size: 12px;
  }
  .diff-counts { font-size: 11px; margin-left: 6px; }
  .diff-add { color: #34d399; }
  .diff-del { color: #f87171; }
  .diff-line-add { background: rgba(52, 211, 153, 0.14); color: #34d399; display: block; padding: 0 4px; }
  .diff-line-del { background: rgba(248, 113, 113, 0.14); color: #f87171; display: block; padding: 0 4px; }
  .thinking-box { border-left: 2px solid #60a5fa; opacity: 0.9; }
  .thinking-box summary { color: #60a5fa; font-size: 11px; }
  .spinner {
    width: 11px;
    height: 11px;
    border: 2px solid rgba(96, 165, 250, 0.3);
    border-top-color: #60a5fa;
    border-radius: 50%;
    animation: spin 0.8s linear infinite;
    flex-shrink: 0;
  }
  @keyframes spin { to { transform: rotate(360deg); } }
  .send-btn:disabled { opacity: 0.45; cursor: not-allowed; }
  .icon-act-btn {
    background: transparent;
    color: var(--vscode-descriptionForeground);
    border: 1px solid var(--vscode-panel-border);
    border-radius: 4px;
    padding: 3px 6px;
    cursor: pointer;
    display: inline-flex;
    align-items: center;
    justify-content: center;
  }
  .icon-act-btn:hover { color: var(--vscode-foreground); background: var(--vscode-toolbar-hoverBackground); }
  .icon-act-btn svg { width: 13px; height: 13px; display: block; }
  .ctx-pill {
    font-size: 10px;
    color: var(--vscode-descriptionForeground);
    cursor: pointer;
    padding: 2px 6px;
    border-radius: 4px;
    border: 1px solid var(--vscode-panel-border);
    background: transparent;
  }
  .ctx-pill.warn { border-color: #fbbf24; color: #fbbf24; }
  .ctx-popover {
    display: none;
    position: absolute;
    bottom: calc(100% + 4px);
    right: 0;
    width: 240px;
    padding: 8px;
    background: var(--vscode-editorWidget-background);
    border: 1px solid var(--vscode-panel-border);
    border-radius: 6px;
    font-size: 11px;
    z-index: 65;
    box-shadow: 0 4px 12px rgba(0,0,0,0.4);
  }
  .ctx-popover.open { display: block; }
  .pending-bar {
    display: none;
    flex-shrink: 0;
    flex-direction: column;
    gap: 4px;
    padding: 6px 10px;
    border-top: 1px solid var(--vscode-panel-border);
    background: var(--vscode-editorWidget-background);
    font-size: 12px;
  }
  .pending-bar.open { display: flex; }
  .pending-list {
    display: none;
    flex-direction: column;
    gap: 4px;
    max-height: 150px;
    overflow-y: auto;
    padding-top: 4px;
    border-top: 1px solid var(--vscode-panel-border);
  }
  .pending-bar.expanded .pending-list { display: flex; }
  .pending-row {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    padding: 2px 4px;
    border-radius: 4px;
  }
  .pending-row.file-row { cursor: pointer; }
  .pending-row.file-row:hover { background: var(--vscode-list-hoverBackground); }
  .pending-dir { color: var(--vscode-descriptionForeground); font-size: 11px; margin-left: 4px; }
  .stage-bar {
    display: none;
    flex-shrink: 0;
    padding: 4px 12px;
    font-size: 11px;
    color: var(--vscode-descriptionForeground);
    align-items: flex-start;
    gap: 6px;
  }
  .stage-bar.open { display: flex; }
  .stage-bar .spinner { margin-top: 2px; }
  .stage-warn { color: var(--vscode-editorWarning-foreground); font-weight: 500; }
  .conn-dot {
    width: 8px;
    height: 8px;
    border-radius: 50%;
    background: var(--vscode-editorWarning-foreground);
    display: inline-block;
    flex-shrink: 0;
  }
  .conn-dot.ok { background: var(--vscode-testing-iconPassed); }
  .conn-dot.err { background: var(--vscode-errorForeground); }
  .plan-box {
    flex-shrink: 0;
    max-width: 100%;
    overflow: hidden;
    border: 1px solid var(--vscode-panel-border);
    border-radius: 6px;
    background: var(--vscode-editorWidget-background);
    padding: 8px 10px;
    font-size: 12px;
  }
  .plan-box > summary {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    cursor: pointer;
    color: var(--vscode-foreground);
    font-weight: 600;
    list-style: none;
  }
  .plan-progress-track {
    height: 3px;
    background: var(--vscode-panel-border);
    border-radius: 2px;
    margin: 6px 0;
    overflow: hidden;
  }
  .plan-progress-fill {
    height: 100%;
    background: var(--vscode-testing-iconPassed);
    transition: width 0.2s ease;
  }
  .plan-step { display: flex; flex-direction: column; gap: 2px; padding: 2px 0; line-height: 1.35; overflow-wrap: anywhere; min-width: 0; max-width: 100%; }
  .plan-step-row { display: flex; gap: 6px; align-items: center; min-width: 0; max-width: 100%; }
  .plan-step.pending { color: var(--vscode-descriptionForeground); }
  .plan-step.active { color: var(--vscode-foreground); font-weight: 600; }
  .plan-step.done { color: var(--vscode-testing-iconPassed); }
  .plan-step.failed { color: var(--vscode-errorForeground); }
  .step-tools { width: auto; max-width: 100%; overflow: hidden; margin-left: 18px; border: none; padding: 2px 0; background: transparent; font-size: 11px; }
  .step-tools > summary { color: var(--vscode-descriptionForeground); font-weight: 400; font-size: 11px; }
  .tool-row {
    flex-shrink: 0;
    width: 100%;
    max-width: 100%;
    overflow: hidden;
    border: 1px solid var(--vscode-panel-border);
    border-radius: 6px;
    padding: 4px 8px;
    font-size: 12px;
    background: var(--vscode-editor-background);
  }
  .tool-row > summary {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    cursor: pointer;
    color: var(--vscode-foreground);
    font-weight: 400;
  }
  .tool-dur { color: var(--vscode-descriptionForeground); font-size: 11px; flex-shrink: 0; }
  .tool-err-msg { color: var(--vscode-errorForeground); font-size: 11px; margin-left: 6px; }
  .row { display: flex; gap: 6px; align-items: center; }
  #log {
    flex: 1;
    min-height: 0;
    overflow-y: auto;
    overflow-x: hidden;
    overscroll-behavior: contain;
    overflow-anchor: auto;
    padding: 10px;
    display: flex;
    flex-direction: column;
    gap: 8px;
  }
  .splash-box, .empty-box {
    flex-shrink: 0;
    margin: auto 0;
    padding: 12px;
    border: 1px solid var(--vscode-panel-border);
    border-radius: 6px;
    background: var(--vscode-editorWidget-background);
    display: flex;
    flex-direction: column;
    gap: 8px;
  }
  .skel-line {
    height: 10px;
    border-radius: 4px;
    background: var(--vscode-panel-border);
    opacity: 0.5;
  }
  .ex-prompt {
    text-align: left;
    background: var(--vscode-editor-background);
    color: var(--vscode-foreground);
    border: 1px solid var(--vscode-panel-border);
    border-radius: 6px;
    padding: 6px 8px;
    font-size: 12px;
    cursor: pointer;
  }
  .ex-prompt:hover { background: var(--vscode-list-hoverBackground); }
  .scroll-bottom-btn {
    display: none;
    align-self: flex-end;
    flex-shrink: 0;
    margin: 2px 12px 4px 0;
    padding: 4px 10px;
    border-radius: 12px;
    border: 1px solid var(--vscode-panel-border);
    background: var(--vscode-editorWidget-background);
    color: var(--vscode-foreground);
    font-size: 11px;
    cursor: pointer;
    box-shadow: 0 2px 8px rgba(0,0,0,0.25);
  }
  .scroll-bottom-btn.open { display: inline-flex; align-items: center; gap: 4px; }
  .user-msg {
    flex-shrink: 0;
    background: var(--vscode-editor-background);
    border-left: 3px solid #60a5fa;
    padding: 6px 8px;
    border-radius: 4px;
    overflow-wrap: anywhere;
    word-break: break-word;
  }
  .ai-msg {
    flex-shrink: 0;
    padding: 4px 2px;
    line-height: 1.5;
    overflow-wrap: anywhere;
    word-break: break-word;
  }
  .ai-msg p { margin: 4px 0; }
  .ai-msg h1, .ai-msg h2, .ai-msg h3, .ai-msg h4, .ai-msg h5, .ai-msg h6 { margin: 8px 0 4px; font-weight: 600; color: var(--vscode-foreground); }
  .ai-msg h1 { font-size: 15px; }
  .ai-msg h2 { font-size: 14px; }
  .ai-msg h3 { font-size: 13px; }
  .ai-msg h4, .ai-msg h5, .ai-msg h6 { font-size: 12px; opacity: 0.92; }
  .ai-msg ul, .ai-msg ol { margin: 4px 0; padding-left: 18px; }
  .ai-msg li > ul, .ai-msg li > ol { margin: 2px 0; }
  .ai-msg table { border-collapse: collapse; margin: 6px 0; font-size: 11.5px; width: 100%; }
  .ai-msg th, .ai-msg td { border: 1px solid var(--vscode-panel-border); padding: 3px 6px; text-align: left; }
  .ai-msg th { background: var(--vscode-editorWidget-background); font-weight: 600; }
  .ai-msg li { margin: 2px 0; }
  .ai-msg code {
    font-family: var(--vscode-editor-font-family, monospace);
    font-size: 11.5px;
    background: var(--vscode-textCodeBlock-background, rgba(128,128,128,0.18));
    padding: 1px 4px;
    border-radius: 3px;
  }
  .md-code-wrap {
    margin: 6px 0;
    border: 1px solid var(--vscode-panel-border);
    border-radius: 6px;
    background: var(--vscode-editor-background);
    overflow: hidden;
  }
  .md-code-hdr {
    display: flex;
    justify-content: space-between;
    align-items: center;
    padding: 3px 8px;
    font-size: 10px;
    color: var(--vscode-descriptionForeground);
    border-bottom: 1px solid var(--vscode-panel-border);
    background: var(--vscode-editorWidget-background);
  }
  .md-code-wrap pre { margin: 0; padding: 8px; font-size: 12px; overflow-x: auto; white-space: pre; }
  .notice { flex-shrink: 0; color: #fbbf24; font-size: 12px; overflow-wrap: anywhere; }
  details {
    flex-shrink: 0;
    border: 1px solid var(--vscode-panel-border);
    border-radius: 6px;
    padding: 6px 8px;
    font-size: 12px;
    width: 100%;
    background: var(--vscode-editor-background);
  }
  summary { cursor: pointer; color: #34d399; overflow-wrap: anywhere; font-weight: 500; }
  details[open] summary { margin-bottom: 4px; }
  details pre { max-height: 220px; overflow-y: auto; }
  pre { white-space: pre-wrap; overflow-wrap: anywhere; word-break: break-word; margin: 4px 0; font-size: 12px; }
  .perm {
    flex-shrink: 0;
    border: 1px solid var(--vscode-panel-border);
    border-left: 3px solid var(--vscode-focusBorder, #3b82f6);
    background: var(--vscode-editorWidget-background);
    padding: 8px 10px;
    border-radius: 6px;
  }
  .perm-actions { display: flex; gap: 6px; margin-top: 8px; }
  .btn { border: none; border-radius: 4px; padding: 5px 12px; cursor: pointer; font-size: 12px; font-weight: 500; }
  .btn-yes { background: var(--vscode-button-background, #2563eb); color: var(--vscode-button-foreground, #fff); }
  .btn-always { background: var(--vscode-button-background, #2563eb); color: var(--vscode-button-foreground, #fff); }
  .btn-no { background: var(--vscode-button-secondaryBackground); color: var(--vscode-button-secondaryForeground); }
  .btn-stop { background: #7f1d1d; color: #fca5a5; }
  .btn-copy {
    background: var(--vscode-button-secondaryBackground);
    color: var(--vscode-button-secondaryForeground);
    border: 1px solid var(--vscode-panel-border);
    font-size: 11px;
    margin-top: 4px;
    align-self: flex-start;
  }
  .input-wrap {
    position: relative;
    margin: 8px;
    border: 1px solid var(--vscode-input-border, var(--vscode-panel-border));
    border-radius: 8px;
    background: var(--vscode-input-background);
    padding: 6px 8px;
    display: flex;
    flex-direction: column;
    gap: 6px;
  }
  textarea {
    width: 100%;
    min-height: 22px;
    max-height: 152px;
    line-height: 19px;
    resize: none;
    border: none;
    outline: none;
    background: transparent;
    color: var(--vscode-input-foreground);
    font-family: inherit;
    font-size: 13px;
    overflow-y: hidden;
  }
  .controls { display: flex; align-items: center; gap: 6px; flex-wrap: nowrap; width: 100%; }
  .controls-left { display: flex; align-items: center; gap: 4px; flex: 1; min-width: 0; flex-wrap: wrap; }
  .pill-wrap { position: relative; display: inline-flex; min-width: 0; }
  .pill-btn {
    display: inline-flex;
    align-items: center;
    gap: 4px;
    background: var(--vscode-dropdown-background);
    color: var(--vscode-dropdown-foreground);
    border: 1px solid var(--vscode-dropdown-border, var(--vscode-panel-border));
    border-radius: 6px;
    padding: 3px 8px;
    font-size: 12px;
    cursor: pointer;
    white-space: nowrap;
    max-width: 100%;
  }
  .pill-btn:hover { background: var(--vscode-list-hoverBackground); }
  .perm-dot { width: 7px; height: 7px; border-radius: 50%; flex-shrink: 0; display: inline-block; }
  .perm-dot.locked { background: var(--vscode-descriptionForeground); }
  .perm-dot.ask { background: var(--vscode-textLink-foreground); }
  .perm-dot.auto { background: var(--vscode-editorWarning-foreground); }
  .perm-dot.full { background: var(--vscode-errorForeground); }
  .up-menu {
    display: none;
    position: absolute;
    bottom: calc(100% + 6px);
    left: 0;
    min-width: 220px;
    max-width: 290px;
    max-height: 260px;
    overflow-y: auto;
    background: var(--vscode-dropdown-background);
    border: 1px solid var(--vscode-focusBorder, var(--vscode-panel-border));
    border-radius: 6px;
    padding: 4px;
    z-index: 70;
    box-shadow: 0 -4px 14px rgba(0,0,0,0.35);
    flex-direction: column;
    gap: 2px;
  }
  .up-menu.open { display: flex; }
  .up-item {
    display: flex;
    flex-direction: column;
    gap: 1px;
    width: 100%;
    text-align: left;
    background: transparent;
    color: var(--vscode-dropdown-foreground);
    border: none;
    border-radius: 4px;
    padding: 5px 8px;
    font-size: 12px;
    cursor: pointer;
  }
  .up-item:hover, .up-item.active, .up-item:focus { background: var(--vscode-list-hoverBackground); outline: none; }
  .up-item-desc { font-size: 11px; color: var(--vscode-descriptionForeground); }
  .cloud-badge {
    font-size: 10px;
    padding: 0 5px;
    border-radius: 4px;
    background: var(--vscode-badge-background);
    color: var(--vscode-badge-foreground);
    margin-left: 4px;
  }
  .model-search {
    width: 100%;
    background: var(--vscode-input-background);
    color: var(--vscode-input-foreground);
    border: 1px solid var(--vscode-input-border, var(--vscode-panel-border));
    border-radius: 4px;
    padding: 4px 6px;
    font-size: 12px;
    margin-bottom: 4px;
  }
  .model-wrap { flex: 1; min-width: 0; position: relative; display: flex; justify-content: flex-end; }
  .model-btn {
    max-width: 100%;
    background: var(--vscode-dropdown-background);
    color: var(--vscode-dropdown-foreground);
    border: 1px solid var(--vscode-dropdown-border, var(--vscode-panel-border));
    border-radius: 6px;
    padding: 3px 8px;
    font-size: 12px;
    text-align: left;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    cursor: pointer;
  }
  .model-menu {
    display: none;
    position: absolute;
    bottom: calc(100% + 6px);
    right: 0;
    width: 260px;
    max-width: 90vw;
    max-height: 260px;
    overflow-y: auto;
    background: var(--vscode-dropdown-background);
    border: 1px solid var(--vscode-focusBorder, var(--vscode-panel-border));
    border-radius: 6px;
    padding: 6px;
    z-index: 70;
    box-shadow: 0 -4px 14px rgba(0,0,0,0.35);
    flex-direction: column;
    gap: 2px;
  }
  .model-menu.open { display: flex; }
  .ctx-ring-btn {
    flex-shrink: 0;
    background: transparent;
    border: 1px solid transparent;
    border-radius: 50%;
    padding: 2px;
    cursor: pointer;
    display: inline-flex;
    align-items: center;
    justify-content: center;
  }
  .ctx-ring-btn:hover { background: var(--vscode-toolbar-hoverBackground); }
  .ctx-bar-row { display: flex; align-items: center; gap: 6px; margin: 3px 0; font-size: 11px; }
  .ctx-bar-lbl { width: 52px; color: var(--vscode-descriptionForeground); }
  .ctx-bar-track { flex: 1; height: 5px; background: var(--vscode-panel-border); border-radius: 3px; overflow: hidden; }
  .ctx-bar-fill { height: 100%; background: var(--vscode-textLink-foreground); }
  @media (max-width: 360px) {
    .pill-lbl { display: none; }
    .model-wrap { flex-basis: 100%; justify-content: flex-start; margin-top: 2px; }
    .controls { flex-wrap: wrap; }
  }
  select, input[type="password"] {
    background: var(--vscode-dropdown-background);
    color: var(--vscode-dropdown-foreground);
    border: 1px solid var(--vscode-dropdown-border, transparent);
    border-radius: 4px;
    padding: 3px 5px;
    font-size: 11px;
  }
  #workMode { flex-shrink: 1; min-width: 64px; max-width: 105px; overflow: hidden; text-overflow: ellipsis; }
  #permLevel { flex-shrink: 0; max-width: 68px; }
  .model-wrap { flex: 1; min-width: 0; }
  .model-btn {
    width: 100%;
    background: var(--vscode-dropdown-background);
    color: var(--vscode-dropdown-foreground);
    border: 1px solid var(--vscode-dropdown-border, transparent);
    border-radius: 4px;
    padding: 3px 6px;
    font-size: 11px;
    text-align: left;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    cursor: pointer;
  }
  .model-menu {
    display: none;
    position: absolute;
    bottom: calc(100% + 4px);
    left: 0;
    right: 0;
    max-height: 240px;
    overflow-y: auto;
    background: var(--vscode-dropdown-background);
    border: 1px solid var(--vscode-focusBorder, var(--vscode-panel-border));
    border-radius: 6px;
    padding: 4px;
    z-index: 50;
    box-shadow: 0 4px 12px rgba(0,0,0,0.4);
  }
  .model-menu.open { display: block; }
  .model-opt {
    display: flex;
    flex-direction: column;
    align-items: flex-start;
    gap: 1px;
    width: 100%;
    background: transparent;
    color: var(--vscode-dropdown-foreground);
    border: none;
    border-radius: 4px;
    padding: 5px 7px;
    font-size: 11px;
    text-align: left;
    cursor: pointer;
  }
  .model-opt:hover, .model-opt.active {
    background: var(--vscode-list-hoverBackground);
  }
  .model-opt-name { white-space: normal; word-break: break-word; line-height: 1.3; }
  .model-opt-detail { color: var(--vscode-descriptionForeground); font-size: 10px; }
  .status-line {
    padding: 4px 10px;
    font-size: 11px;
    color: var(--vscode-descriptionForeground);
    border-bottom: 1px solid var(--vscode-panel-border);
  }
  .status-line.err { color: #f87171; }
  .send-btn {
    flex-shrink: 0;
    width: 28px;
    height: 28px;
    border-radius: 50%;
    background: var(--vscode-button-secondaryBackground);
    color: var(--vscode-button-secondaryForeground);
    border: 1px solid var(--vscode-panel-border);
    display: inline-flex;
    align-items: center;
    justify-content: center;
    cursor: pointer;
    padding: 0;
  }
  .send-btn:hover { background: var(--vscode-button-background); color: var(--vscode-button-foreground); }
  .send-btn.running:hover { background: var(--vscode-errorForeground); color: var(--vscode-button-foreground); }
  .send-btn svg { width: 14px; height: 14px; display: block; }
  .composer-chips { display: flex; flex-wrap: wrap; gap: 4px; }
  .chip {
    display: inline-flex;
    align-items: center;
    gap: 4px;
    background: var(--vscode-badge-background);
    color: var(--vscode-badge-foreground);
    border-radius: 4px;
    padding: 2px 6px;
    font-size: 11px;
  }
  .chip button {
    background: transparent;
    color: inherit;
    border: none;
    cursor: pointer;
    padding: 0 2px;
    font-size: 12px;
  }
  .att-thumb {
    width: 48px;
    height: 48px;
    object-fit: cover;
    border-radius: 4px;
    cursor: pointer;
    flex-shrink: 0;
  }
  .at-menu {
    display: none;
    position: absolute;
    bottom: calc(100% + 4px);
    left: 0;
    right: 0;
    max-height: 220px;
    overflow-y: auto;
    background: var(--vscode-dropdown-background);
    border: 1px solid var(--vscode-focusBorder, var(--vscode-panel-border));
    border-radius: 6px;
    padding: 4px;
    z-index: 60;
    box-shadow: 0 4px 12px rgba(0,0,0,0.4);
  }
  .at-menu.open { display: block; }
</style>
</head>
<body>
  <div class="topbar">
    <div class="topbar-title"><span class="badge">B</span> Butter <span id="connDot" class="conn-dot" title="Starting Butter server..."></span></div>
    <div style="display:flex;align-items:center;gap:2px;">
      <button class="icon-btn" id="modesBtn" title="Custom Orchestration Modes">
        <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"><circle cx="4" cy="4" r="1.5"/><circle cx="12" cy="4" r="1.5"/><circle cx="8" cy="12" r="1.5"/><path d="M5.3 4.8l2 5.7M10.7 4.8l-2 5.7M5.5 4h5"/></svg>
      </button>
      <button class="icon-btn" id="rulesBtn" title="Workspace Rules">
        <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"><path d="M4 2.5h8v11H4z"/><path d="M6 5.5h4M6 8h4M6 10.5h2.5"/></svg>
      </button>
      <button class="icon-btn" id="cmdBtn" title="Commands (/undo, /compact, /context, /doctor)">
        <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"><path d="M3 4l4 4-4 4"/><path d="M8.5 12H13"/></svg>
      </button>
      <button class="icon-btn" id="historyBtn" title="Chat History">
        <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"><circle cx="8" cy="8" r="5.5"/><path d="M8 5v3.2l2.2 1.3"/></svg>
      </button>
      <button class="icon-btn" id="newBtn" title="New Session (+)">
        <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"><path d="M8 3v10M3 8h10"/></svg>
      </button>
      <button class="icon-btn" id="settingsBtn" title="Settings &amp; API Keys">
        <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.3" stroke-linecap="round" stroke-linejoin="round"><circle cx="8" cy="8" r="2.2"/><path d="M8 2.2v1.3M8 12.5v1.3M2.2 8h1.3M12.5 8h1.3M3.9 3.9l.9.9M11.2 11.2l.9.9M12.1 3.9l-.9.9M4.8 11.2l-.9.9"/></svg>
      </button>
    </div>
  </div>
  <div id="statusLine" class="status-line" style="display:none;"></div>
  <div id="cmdPanel">
    <div class="page-hdr">
      <button type="button" class="back-btn" data-back="prev" title="Back">&larr;</button>
      <strong style="flex:1;text-align:center;white-space:nowrap;">Commands &amp; Tools</strong>
      <span style="width:24px;"></span>
    </div>
    <button class="hist-item" data-cmd="undo">Undo last edit <span class="hist-meta">/undo</span></button>
    <button class="hist-item" data-cmd="compact">Compact history <span class="hist-meta">/compact</span></button>
    <button class="hist-item" data-cmd="context">Context budget <span class="hist-meta">/context</span></button>
    <button class="hist-item" data-cmd="doctor">Diagnostics <span class="hist-meta">/doctor</span></button>
    <strong style="margin-top:8px;">Active Tools &amp; MCP</strong>
    <div id="toolsList" class="rule-meta">Loading tools...</div>
    <div id="mcpGuide" style="display:none;flex-direction:column;gap:4px;">
      <span class="rule-meta">Attach an MCP server in <code>.butter/config.toml</code>:</span>
      <pre id="mcpSnippet" style="background:var(--vscode-editor-background);padding:6px;border-radius:4px;border:1px solid var(--vscode-panel-border);font-size:11px;"></pre>
      <button type="button" class="btn btn-copy" id="copyMcpBtn" style="align-self:flex-start;">Copy MCP Config</button>
    </div>
    <strong style="margin-top:8px;">Project Memory</strong>
    <div id="memoryList" class="rule-meta">Loading memory...</div>
  </div>
  <div id="historyPanel">
    <div class="page-hdr">
      <button type="button" class="back-btn" data-back="prev" title="Back">&larr;</button>
      <strong style="flex:1;text-align:center;white-space:nowrap;">History</strong>
      <div class="row">
        <button class="btn btn-no" id="tabChats" style="padding:2px 6px;font-size:11px;">Chats</button>
        <button class="btn btn-no" id="tabRuns" style="padding:2px 6px;font-size:11px;">Runs</button>
      </div>
    </div>
    <div id="historyList">Loading...</div>
  </div>
  <div id="modesPanel">
    <div class="page-hdr">
      <button type="button" class="back-btn" data-back="prev" title="Back">&larr;</button>
      <strong style="flex:1;text-align:center;white-space:nowrap;">Modes</strong>
      <button class="btn btn-yes" id="newModeBtn" style="padding:2px 8px;font-size:11px;">+ New</button>
    </div>
    <div id="modesList">Loading...</div>
    <datalist id="knownModelsList"></datalist>
    <div id="modeEditor" class="rule-editor">
      <div class="row">
        <input id="modeLabelInput" type="text" placeholder="Mode label (e.g. DeepSeek Plan + 3b Build)" style="flex:1;" />
        <input id="modeIdInput" type="text" placeholder="mode-id" style="width:110px;" />
      </div>
      <div class="row"><span class="rule-meta" style="width:68px;">Planner</span>
        <select id="modePlanProv"><option value="ollama">ollama</option><option value="llama_cpp">llama_cpp</option><option value="gemini">gemini</option><option value="deepseek">deepseek</option><option value="openai">openai</option></select>
        <select id="modePlanMod" style="flex:1;"></select>
      </div>
      <span class="rule-meta" style="font-size:10px;margin-top:-4px;">Breaks down the request into ordered file steps.</span>
      <div class="row"><span class="rule-meta" style="width:68px;">Researcher</span>
        <select id="modeResProv"><option value="ollama">ollama</option><option value="llama_cpp">llama_cpp</option><option value="gemini">gemini</option><option value="deepseek">deepseek</option><option value="openai">openai</option></select>
        <select id="modeResMod" style="flex:1;"></select>
      </div>
      <span class="rule-meta" style="font-size:10px;margin-top:-4px;">Gathers workspace context and web docs before edits.</span>
      <div class="row"><span class="rule-meta" style="width:68px;">Search</span>
        <select id="modeSearchBackend" style="flex:1;">
          <option value="searxng" selected>SearXNG (default, local)</option>
          <option value="ddgs">ddgs (zero-server, free)</option>
          <option value="tavily">Tavily (paid)</option>
          <option value="exa">Exa (paid)</option>
          <option value="none">None (workspace only)</option>
        </select>
      </div>
      <div class="row"><span class="rule-meta" style="width:68px;">Worker</span>
        <select id="modeWorkProv"><option value="ollama">ollama</option><option value="llama_cpp">llama_cpp</option><option value="gemini">gemini</option><option value="deepseek">deepseek</option><option value="openai">openai</option></select>
        <select id="modeWorkMod" style="flex:1;"></select>
      </div>
      <span class="rule-meta" style="font-size:10px;margin-top:-4px;">Edits files and runs verification commands step by step.</span>
      <div class="row"><span class="rule-meta" style="width:68px;">Reviewer</span>
        <select id="modeRevProv"><option value="ollama">ollama</option><option value="llama_cpp">llama_cpp</option><option value="gemini">gemini</option><option value="deepseek">deepseek</option><option value="openai">openai</option></select>
        <select id="modeRevMod" style="flex:1;"></select>
      </div>
      <span class="rule-meta" style="font-size:10px;margin-top:-4px;">Checks final diffs, test results, and summary accuracy.</span>
      <div id="modeEditorError" class="status-line err" style="display:none;padding:2px 0;border:none;"></div>
      <div style="display:flex;justify-content:flex-end;gap:6px;">
        <button class="btn btn-no" id="cancelModeBtn" style="padding:3px 8px;">Cancel</button>
        <button class="btn btn-yes" id="saveModeBtn" style="padding:3px 8px;">Save</button>
      </div>
    </div>
  </div>
  <div id="rulesPanel">
    <div class="page-hdr">
      <button type="button" class="back-btn" data-back="prev" title="Back">&larr;</button>
      <strong style="flex:1;text-align:center;white-space:nowrap;">Workspace Rules</strong>
      <button class="btn btn-yes" id="newRuleBtn" style="padding:2px 8px;font-size:11px;">+ New</button>
    </div>
    <div id="rulesError" class="status-line err" style="display:none;padding:2px 0;border:none;"></div>
    <div style="height:6px;background:var(--vscode-panel-border);border-radius:3px;overflow:hidden;">
      <div id="rulesBudgetBar" style="height:100%;width:0%;background:var(--vscode-textLink-foreground);"></div>
    </div>
    <div id="rulesLeanWarn" class="rule-meta" style="color:var(--vscode-editorWarning-foreground);display:none;"></div>
    <div id="rulesList">Loading...</div>
    <div id="rulesFooter" class="rule-meta"></div>
    <div id="ruleEditor" class="rule-editor">
      <div class="row" style="flex-wrap:wrap;gap:4px;">
        <span class="rule-meta">Templates:</span>
        <button type="button" class="btn btn-copy" data-rtpl="safety" style="padding:1px 6px;font-size:10px;">Safety</button>
        <button type="button" class="btn btn-copy" data-rtpl="style" style="padding:1px 6px;font-size:10px;">Style</button>
        <button type="button" class="btn btn-copy" data-rtpl="test-first" style="padding:1px 6px;font-size:10px;">Test-first</button>
        <button type="button" class="btn btn-copy" data-rtpl="short" style="padding:1px 6px;font-size:10px;">Keep answers short</button>
      </div>
      <div class="row">
        <input id="ruleNameInput" type="text" placeholder="rule-name (a-z0-9-_)" style="flex:1;" />
        <input id="rulePrioInput" type="number" min="0" max="100" value="50" title="Priority (0-100)" style="width:60px;" />
      </div>
      <textarea id="ruleTextInput" rows="4" placeholder="Rule markdown instructions..."></textarea>
      <div style="display:flex;justify-content:space-between;align-items:center;">
        <span id="ruleTokCount" class="rule-meta">0 est. tokens</span>
        <div class="row">
          <button class="btn btn-no" id="cancelRuleBtn" style="padding:3px 8px;">Cancel</button>
          <button class="btn btn-yes" id="saveRuleBtn" style="padding:3px 8px;">Save</button>
        </div>
      </div>
    </div>
  </div>
  <div id="skillsPanel">
    <div class="page-hdr">
      <button type="button" class="back-btn" data-back="prev" title="Back">&larr;</button>
      <strong style="flex:1;text-align:center;white-space:nowrap;">Skills</strong>
      <button class="btn btn-yes" id="newSkillBtn" style="padding:2px 8px;font-size:11px;">+ New</button>
    </div>
    <div id="lastSkillsNote" class="rule-meta" style="display:none;"></div>
    <div id="skillsError" class="status-line err" style="display:none;padding:2px 0;border:none;"></div>
    <div id="skillsList">Loading...</div>
    <div id="skillEditor" class="rule-editor">
      <input id="skillNameInput" type="text" placeholder="skill-name (a-z0-9-_)" />
      <input id="skillDescInput" type="text" placeholder="Use when... (triggers / short description)" />
      <textarea id="skillTextInput" rows="4" placeholder="Skill instructions markdown..."></textarea>
      <div id="skillWarn" class="rule-meta" style="color:var(--vscode-editorWarning-foreground);display:none;"></div>
      <div style="display:flex;justify-content:space-between;align-items:center;">
        <span id="skillTokCount" class="rule-meta">0 est. tokens</span>
        <div class="row">
          <button class="btn btn-no" id="cancelSkillBtn" style="padding:3px 8px;">Cancel</button>
          <button class="btn btn-yes" id="saveSkillBtn" style="padding:3px 8px;">Save</button>
        </div>
      </div>
    </div>
  </div>
  <div id="settingsPanel">
    <div class="page-hdr">
      <button type="button" class="back-btn" data-back="prev" title="Back">&larr;</button>
      <strong style="flex:1;text-align:center;white-space:nowrap;">Settings &amp; API Keys</strong>
      <span style="width:24px;"></span>
    </div>
    <span class="rule-meta">Saved once locally — no login required.</span>
    <div id="keysStatus" class="row" style="flex-wrap:wrap;gap:4px;"></div>
    <div class="row">
      <select id="keyProvider">
        <option value="gemini">gemini</option>
        <option value="deepseek">deepseek</option>
        <option value="openai">openai</option>
        <option value="tavily">tavily</option>
        <option value="exa">exa</option>
      </select>
      <input id="keySecret" type="password" placeholder="Paste API key..." style="flex:1" />
      <button class="btn btn-always" id="saveKeyBtn">Save</button>
    </div>
    <div class="row">
      <button class="btn btn-copy" id="refreshModelsBtn">Refresh Models</button>
    </div>
    <strong style="margin-top:6px;">Models &amp; Context</strong>
    <div class="row">
      <select id="ctxWinSelect" style="flex:1;">
        <option value="4096">4,096 tokens</option>
        <option value="6144">6,144 tokens (default 3B, lean tier)</option>
        <option value="8192" selected>8,192 tokens (7B)</option>
        <option value="16384">16,384 tokens</option>
        <option value="32768">32,768 tokens</option>
        <option value="65536">65,536 tokens</option>
        <option value="131072">131,072 tokens</option>
      </select>
      <button class="btn btn-always" id="saveCtxBtn">Apply</button>
    </div>
    <strong style="margin-top:6px;">Search (SearXNG &amp; ddgs)</strong>
    <div id="settingsSearchStatus" class="rule-meta">SearXNG: checking... (fallback: ddgs)</div>
    <div class="row" style="flex-wrap:wrap;gap:4px;">
      <button type="button" class="btn btn-yes" id="sxStartBtn" style="padding:2px 8px;">Start</button>
      <button type="button" class="btn btn-no" id="sxStopBtn" style="padding:2px 8px;">Stop</button>
      <button type="button" class="btn btn-copy" id="sxTestBtn" style="padding:2px 8px;">Test</button>
    </div>
    <strong style="margin-top:6px;">MCP Servers</strong>
    <div id="settingsMcpList" class="rule-meta">None configured.</div>
    <div class="row" style="gap:4px;">
      <select id="mcpPresetSel" style="flex:1;">
        <option value="fetch">fetch (web fetch)</option>
        <option value="searxng">searxng (search)</option>
        <option value="filesystem">filesystem (read-only)</option>
      </select>
      <button type="button" class="btn btn-yes" id="mcpAddBtn" style="padding:2px 8px;">Add</button>
    </div>
    <strong style="margin-top:6px;">Attachments</strong>
    <div class="row" style="justify-content:space-between;align-items:center;">
      <span id="settingsAttInfo" class="rule-meta">25 MB/file, 100 MB store</span>
      <button type="button" class="btn btn-no" id="clearAttBtn" style="padding:2px 8px;">Clear Store</button>
    </div>
    <div class="row" style="justify-content:space-between;align-items:center;">
      <span id="settingsOcrInfo" class="rule-meta">OCR support: checking...</span>
      <button type="button" class="btn btn-yes" id="settingsOcrInstallBtn" style="padding:2px 8px;display:none;">Install</button>
    </div>
    <strong style="margin-top:6px;">Permissions</strong>
    <div class="row">
      <select id="settingsPermSelect" style="flex:1;">
        <option value="ask">Ask before edits &amp; commands</option>
        <option value="auto">Auto (review changes after)</option>
        <option value="full">Full (trusted)</option>
        <option value="locked">Locked (read-only)</option>
      </select>
    </div>
    <div id="settingsSummary" class="rule-meta" style="margin-top:8px;white-space:normal;line-height:1.45;"></div>
  </div>
  <div id="log" role="log" aria-live="polite"></div>
  <button type="button" id="scrollBottomBtn" class="scroll-bottom-btn" title="Jump to latest">&darr; Latest</button>
  <div id="pendingBar" class="pending-bar"></div>
  <div id="busyBar" class="stage-bar" aria-live="polite">
    <span class="spinner" aria-hidden="true"></span>
    <span id="stageText" style="min-width:0;flex:1;white-space:normal;overflow-wrap:anywhere;line-height:1.35;">Thinking...</span>
  </div>
  <div id="installCard" style="display:none;margin:0 8px 6px;padding:8px 10px;border:1px solid var(--vscode-panel-border);border-radius:6px;background:var(--vscode-editorWidget-background);font-size:12px;flex-direction:column;gap:6px;">
    <div style="display:flex;align-items:center;gap:6px;">
      <span id="installSpin" class="spinner" style="display:none;" aria-hidden="true"></span>
      <span id="installMsg" style="flex:1;white-space:normal;word-break:break-word;"></span>
    </div>
    <div id="installBtns" class="row" style="flex-wrap:wrap;gap:6px;">
      <button type="button" class="btn btn-yes" id="installNowBtn" style="padding:2px 8px;">Install</button>
      <button type="button" class="btn btn-no" id="installNotNowBtn" style="padding:2px 8px;">Not now</button>
      <button type="button" class="btn btn-always" id="installAlwaysBtn" style="padding:2px 8px;">Always install when needed</button>
      <button type="button" class="btn btn-copy" id="installRetryBtn" style="padding:2px 8px;display:none;">Retry</button>
    </div>
  </div>
  <div id="attPreview" style="display:none;margin:0 8px 6px;padding:8px 10px;border:1px solid var(--vscode-panel-border);border-radius:6px;background:var(--vscode-editor-background);max-height:300px;overflow-y:auto;font-size:11px;">
    <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:4px;">
      <strong id="attPreviewTitle">Attachment preview</strong>
      <button type="button" class="btn btn-no" id="attPreviewClose" style="padding:1px 6px;">×</button>
    </div>
    <img id="attPreviewImg" alt="" style="display:none;max-width:100%;max-height:220px;border-radius:4px;margin-bottom:6px;object-fit:contain;" />
    <pre id="attPreviewBody" style="margin:0;white-space:pre-wrap;word-break:break-word;"></pre>
  </div>
  <div class="input-wrap">
    <div id="ctxPopover" class="ctx-popover"></div>
    <div id="atMenu" class="at-menu" role="listbox" aria-label="Workspace files"></div>
    <div id="chipsBar" class="composer-chips"></div>
    <textarea id="prompt" rows="1" placeholder="Ask Butter... (@ to attach files)"></textarea>
    <div class="controls">
      <div class="controls-left">
        <div class="pill-wrap" id="modeWrap">
          <button type="button" class="pill-btn" id="modeBtn" aria-haspopup="menu" aria-expanded="false" title="Work mode: Chat">
            <span aria-hidden="true">&#9776;</span><span class="pill-lbl" id="modeLbl">Chat</span><span>&#9662;</span>
          </button>
          <div class="up-menu" id="modeMenu" role="menu" aria-label="Work Mode"></div>
        </div>
        <div class="pill-wrap" id="permWrap">
          <button type="button" class="pill-btn" id="permBtn" aria-haspopup="menu" aria-expanded="false" title="Permission: Ask">
            <span class="perm-dot ask" id="permDot"></span><span class="pill-lbl" id="permLbl">Ask</span><span>&#9662;</span>
          </button>
          <div class="up-menu" id="permMenu" role="menu" aria-label="Permission Level"></div>
        </div>
        <div class="model-wrap" id="modelWrap">
          <button type="button" class="model-btn" id="modelPickBtn" aria-haspopup="menu" aria-expanded="false" title="Connecting...">connecting...</button>
          <div class="model-menu" id="modelMenu" role="menu" aria-label="Model"></div>
        </div>
      </div>
      <button type="button" class="ctx-ring-btn" id="attachBtn" title="Attach file, document, or image" aria-label="Attach file">
        <svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12.5 7.5l-5.3 5.3a3 3 0 01-4.2-4.2l5.8-5.8a2 2 0 012.8 2.8L5.8 11.4a1 1 0 01-1.4-1.4l5.1-5.1"/></svg>
      </button>
      <button type="button" class="ctx-ring-btn" id="ctxMeter" title="Context window used — click for breakdown" aria-label="Context usage">
        <svg width="20" height="20" viewBox="0 0 20 20" aria-hidden="true">
          <circle cx="10" cy="10" r="7" fill="none" stroke="var(--vscode-panel-border)" stroke-width="2.5"></circle>
          <circle id="ctxRingFill" cx="10" cy="10" r="7" fill="none" stroke="var(--vscode-textLink-foreground)" stroke-width="2.5" stroke-dasharray="43.98" stroke-dashoffset="43.98" transform="rotate(-90 10 10)" stroke-linecap="round"></circle>
        </svg>
      </button>
      <button type="button" class="send-btn" id="send" title="Send (Enter)" aria-label="Send message"><svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="M8 13V3M3.5 7.5L8 3l4.5 4.5"/></svg></button>
    </div>
  </div>
  <script>
    const vscode = acquireVsCodeApi();
    const log = document.getElementById('log');
    const promptEl = document.getElementById('prompt');
    const scrollBottomBtn = document.getElementById('scrollBottomBtn');
    let autoScroll = true;

    function updateScrollBtn() {
      if (!scrollBottomBtn) return;
      const dist = log.scrollHeight - log.scrollTop - log.clientHeight;
      const nearBottom = dist <= 40;
      autoScroll = nearBottom;
      const showBtn = !nearBottom && log.scrollHeight > log.clientHeight + 60;
      scrollBottomBtn.classList.toggle('open', showBtn && log.style.display !== 'none');
    }

    function scrollToBottomIfPinned(force) {
      if (force) autoScroll = true;
      if (!autoScroll) {
        updateScrollBtn();
        return;
      }
      requestAnimationFrame(() => {
        log.scrollTop = log.scrollHeight;
        updateScrollBtn();
      });
    }

    log.addEventListener('scroll', updateScrollBtn, { passive: true });
    if (scrollBottomBtn) {
      scrollBottomBtn.onclick = () => scrollToBottomIfPinned(true);
    }
    const busyBar = document.getElementById('busyBar');
    const stageText = document.getElementById('stageText');
    const ctxMeter = document.getElementById('ctxMeter');
    const ctxPopover = document.getElementById('ctxPopover');
    let toolStarts = new Map();
    let lastToolReq = null;
    const settingsPanel = document.getElementById('settingsPanel');
    const historyPanel = document.getElementById('historyPanel');
    const historyList = document.getElementById('historyList');
    const cmdPanel = document.getElementById('cmdPanel');
    const rulesPanel = document.getElementById('rulesPanel');
    const modesPanel = document.getElementById('modesPanel');
    const skillsPanel = document.getElementById('skillsPanel');
    const skillsList = document.getElementById('skillsList');
    const skillEditor = document.getElementById('skillEditor');
    const skillsError = document.getElementById('skillsError');
    let lastUsedSkillsText = '';
    let pendingSkillOverwrite = false;
    const modesList = document.getElementById('modesList');
    const modeEditor = document.getElementById('modeEditor');
    let modeIsNew = true;
    let cachedModes = [];
    let cachedModels = [];
    let cachedKeys = [];

    function isKeySet(prov) {
      const p = String(prov || '').toLowerCase();
      if (p === 'ollama' || p === 'llama' || p === 'llama_cpp' || p === 'llama-server') return true;
      const row = cachedKeys.find((k) => String(k.provider || '').toLowerCase() === p);
      const st = row && row.status ? String(row.status).toLowerCase() : '';
      return st === 'configured' || st === 'set';
    }

    function renderSettingsMcp(list) {
      const box = document.getElementById('settingsMcpList');
      if (!box) return;
      box.innerHTML = '';
      if (!Array.isArray(list) || list.length === 0) {
        box.textContent = 'None configured.';
        return;
      }
      for (const srv of list) {
        const row = document.createElement('div');
        row.className = 'rule-row';
        const lbl = document.createElement('span');
        lbl.textContent = srv.name + ' (' + srv.command + ')';
        const rm = document.createElement('button');
        rm.type = 'button';
        rm.className = 'btn btn-no';
        rm.style.padding = '1px 6px';
        rm.textContent = 'Remove';
        rm.onclick = () => vscode.postMessage({ type: 'mcpControl', action: 'remove', name: srv.name });
        row.appendChild(lbl);
        row.appendChild(rm);
        box.appendChild(row);
      }
    }

    function renderKeysStatus() {
      const box = document.getElementById('keysStatus');
      if (!box) return;
      box.innerHTML = '';
      const wanted = ['gemini', 'deepseek', 'openai', 'tavily', 'exa'];
      for (const name of wanted) {
        const row = cachedKeys.find((k) => String(k.provider || '').toLowerCase() === name);
        const st = row && row.status ? String(row.status).toLowerCase() : '';
        const set = st === 'configured' || st === 'set';
        const badge = document.createElement('span');
        badge.className = 'rule-meta';
        badge.style.cssText = 'padding:2px 6px;border-radius:4px;border:1px solid var(--vscode-panel-border);color:' + (set ? '#34d399' : 'var(--vscode-descriptionForeground)');
        badge.textContent = name + ': ' + (set ? '\u2713 set' : 'not set');
        box.appendChild(badge);
      }
    }

    const composerEl = document.querySelector('.input-wrap');
    const pageMap = [
      ['modesPanel', 'modesBtn'],
      ['rulesPanel', 'rulesBtn'],
      ['skillsPanel', 'skillsBtn'],
      ['cmdPanel', 'cmdBtn'],
      ['historyPanel', 'historyBtn'],
      ['settingsPanel', 'settingsBtn']
    ];
    let activePageId = null;
    const navStack = [];
    let openedFromHistory = false;
    let lastSavedChatHtml = '';
    let lastSavedSessionId = '';
    let undoToastTimer = null;

    function showPage(panelId, opts) {
      const pushHistory = !(opts && opts.pushHistory === false);
      if (panelId && activePageId === panelId && !(opts && opts.force)) {
        panelId = null;
      }
      if (pushHistory && activePageId !== panelId) {
        navStack.push(activePageId);
      }
      activePageId = panelId;
      for (const [pid, bid] of pageMap) {
        const pEl = document.getElementById(pid);
        const bEl = document.getElementById(bid);
        const open = pid === panelId;
        if (pEl) pEl.classList.toggle('open', open);
        if (bEl) bEl.classList.toggle('active', open);
      }
      const inChat = panelId === null;
      log.style.display = inChat ? 'flex' : 'none';
      if (composerEl) composerEl.style.display = inChat ? 'flex' : 'none';
      busyBar.style.display = inChat ? '' : 'none';
      if (inChat) { updateScrollBtn(); } else if (scrollBottomBtn) { scrollBottomBtn.classList.remove('open'); }
    }

    function goBack() {
      if (activePageId === null && openedFromHistory) {
        openedFromHistory = false;
        showPage('historyPanel', { pushHistory: false, force: true });
        vscode.postMessage({ type: 'listSessions' });
        return;
      }
      if (navStack.length > 0) {
        const prev = navStack.pop();
        showPage(prev ?? null, { pushHistory: false, force: true });
        return;
      }
      if (activePageId !== null) {
        showPage(null, { pushHistory: false });
      }
    }

    for (const backBtn of document.querySelectorAll('[data-back]')) {
      backBtn.onclick = () => goBack();
    }

    // Unified drawer tab strip across all 5 inner panels + Esc to close
    const drawerTabs = [
      ['modesPanel', 'Modes'],
      ['rulesPanel', 'Rules'],
      ['skillsPanel', 'Skills'],
      ['cmdPanel', 'Tools'],
      ['historyPanel', 'History'],
      ['settingsPanel', 'Settings'],
    ];
    for (const [pid] of pageMap) {
      const pEl = document.getElementById(pid);
      const hdr = pEl && pEl.querySelector('.page-hdr');
      if (pEl && hdr) {
        const bar = document.createElement('div');
        bar.className = 'panel-tabs';
        bar.style.cssText = 'display:flex;flex-wrap:wrap;gap:4px;margin-bottom:6px;';
        for (const [tid, tlbl] of drawerTabs) {
          const tb = document.createElement('button');
          tb.type = 'button';
          tb.className = tid === pid ? 'btn btn-always' : 'btn btn-no';
          tb.style.cssText = 'padding:2px 7px;font-size:11px;';
          tb.textContent = tlbl;
          tb.onclick = () => {
            if (activePageId !== tid) {
              showPage(tid);
              if (tid === 'skillsPanel') vscode.postMessage({ type: 'listSkills' });
              if (tid === 'rulesPanel') vscode.postMessage({ type: 'listRules' });
              if (tid === 'modesPanel') vscode.postMessage({ type: 'listModes' });
              if (tid === 'cmdPanel') vscode.postMessage({ type: 'listTools' });
              if (tid === 'historyPanel') vscode.postMessage({ type: 'listSessions' });
              if (tid === 'settingsPanel') vscode.postMessage({ type: 'getSettings' });
            }
          };
          bar.appendChild(tb);
        }
        hdr.insertAdjacentElement('afterend', bar);
      }
    }
    document.addEventListener('keydown', (e) => {
      if (e.key === 'Escape' && (activePageId !== null || openedFromHistory)) {
        goBack();
      }
    });

    function formatReadableDate(raw) {
      if (!raw) return '';
      const d = new Date(raw);
      if (isNaN(d.getTime())) return String(raw);
      return d.toLocaleString(undefined, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' });
    }

    function matchProv(itemProv, selProv) {
      const a = String(itemProv || '').toLowerCase();
      const b = String(selProv || '').toLowerCase();
      if (b === 'llama_cpp' || b === 'llama' || b === 'llama-server') {
        return a === 'llama' || a === 'llama_cpp' || a === 'llama-server';
      }
      return a === b;
    }

    function populateRoleModels(provSelId, modSelId, preferred) {
      const provEl = document.getElementById(provSelId);
      const modEl = document.getElementById(modSelId);
      if (!provEl || !modEl) return;
      const prov = provEl.value;
      const prev = preferred || modEl.value;
      modEl.innerHTML = '';
      const matches = cachedModels.filter((it) => matchProv(it.provider, prov));
      if (!isKeySet(prov)) {
        const opt = document.createElement('option');
        opt.value = matches[0] ? matches[0].id : '';
        opt.textContent = '(add ' + prov + ' key in Settings first)';
        modEl.appendChild(opt);
        return;
      }
      if (matches.length === 0) {
        const opt = document.createElement('option');
        opt.value = '';
        opt.textContent = '(no models found — click Refresh)';
        modEl.appendChild(opt);
        return;
      }
      for (const it of matches) {
        const opt = document.createElement('option');
        opt.value = it.id;
        opt.textContent = it.id + (it.detail ? ' — ' + it.detail : '');
        modEl.appendChild(opt);
      }
      if (prev && Array.from(modEl.options).some((o) => o.value === prev)) {
        modEl.value = prev;
      }
    }

    function refreshAllRoleDropdowns() {
      populateRoleModels('modePlanProv', 'modePlanMod', 'qwen2.5-coder:7b');
      populateRoleModels('modeResProv', 'modeResMod', 'qwen2.5-coder:3b');
      populateRoleModels('modeWorkProv', 'modeWorkMod', 'qwen2.5-coder:3b');
      populateRoleModels('modeRevProv', 'modeRevMod', 'qwen2.5-coder:7b');
    }
    const rulesList = document.getElementById('rulesList');
    const rulesFooter = document.getElementById('rulesFooter');
    const rulesError = document.getElementById('rulesError');
    const ruleEditor = document.getElementById('ruleEditor');
    const ruleNameInput = document.getElementById('ruleNameInput');
    const rulePrioInput = document.getElementById('rulePrioInput');
    const ruleTextInput = document.getElementById('ruleTextInput');
    const ruleTokCount = document.getElementById('ruleTokCount');
    let ruleIsNew = true;
    let rulesBudgetLimit = 1500;
    let activePlanBox = null;
    let planActive = false;
    let planCopyParts = [];
    let isPlanRun = false;
    let activeStepIdx = -1;
    let stepToolsMap = new Map();
    let lastPlanSteps = [];
    const modelPickBtn = document.getElementById('modelPickBtn');
    const modelMenu = document.getElementById('modelMenu');
    const modelWrap = document.getElementById('modelWrap');
    const modeBtn = document.getElementById('modeBtn');
    const modeMenu = document.getElementById('modeMenu');
    const modeWrap = document.getElementById('modeWrap');
    const modeLbl = document.getElementById('modeLbl');
    const permBtn = document.getElementById('permBtn');
    const permMenu = document.getElementById('permMenu');
    const permWrap = document.getElementById('permWrap');
    const permLbl = document.getElementById('permLbl');
    const permDot = document.getElementById('permDot');
    let currentWorkMode = 'chat';
    let currentPermLevel = 'ask';
    let fullPermConfirmed = false;
    let modelSearchQuery = '';
    const statusLine = document.getElementById('statusLine');
    let connState = 'connecting';
    let connTimeoutTimer = null;
    let splashSteps = { server: 'active', ollama: 'pending', models: 'pending', ready: 'pending' };

    function renderInitialSplash(errText, detailText) {
      if (log.querySelector('.user-msg, .ai-msg, .plan-box')) return;
      log.innerHTML = '';
      if (connState === 'connected') {
        const emp = document.createElement('div');
        emp.className = 'empty-box';
        emp.innerHTML = '<strong>Butter</strong><span class="rule-meta">Ask anything about this workspace, or pick an example:</span>';
        const examples = [
          'Explain the structure of this project and list key files.',
          'Create a helper module with unit tests and run them.',
          'Check for bugs or edge cases in my open file.'
        ];
        for (const ex of examples) {
          const b = document.createElement('button');
          b.type = 'button';
          b.className = 'ex-prompt';
          b.textContent = ex;
          b.onclick = () => { promptEl.value = ex; autoResizePrompt(); sendPrompt(); };
          emp.appendChild(b);
        }
        log.appendChild(emp);
        return;
      }
      const sp = document.createElement('div');
      sp.className = 'splash-box';
      const hdr = document.createElement('div');
      hdr.className = 'row';
      hdr.innerHTML = '<span class="badge">B</span><strong>Butter</strong>';
      sp.appendChild(hdr);
      if (connState === 'disconnected' || connState === 'error') {
        const msg = document.createElement('div');
        msg.style.color = 'var(--vscode-errorForeground)';
        msg.textContent = errText || 'Disconnected from Butter server.';
        sp.appendChild(msg);
        const acts = document.createElement('div');
        acts.className = 'row';
        const rBtn = document.createElement('button');
        rBtn.type = 'button';
        rBtn.className = 'btn btn-yes';
        rBtn.textContent = 'Retry';
        rBtn.onclick = () => {
          connState = 'connecting';
          renderInitialSplash();
          vscode.postMessage({ type: 'startServer' });
        };
        const sBtn = document.createElement('button');
        sBtn.type = 'button';
        sBtn.className = 'btn btn-no';
        sBtn.textContent = 'Start server';
        sBtn.onclick = () => vscode.postMessage({ type: 'startServer' });
        const lBtn = document.createElement('button');
        lBtn.type = 'button';
        lBtn.className = 'btn btn-no';
        lBtn.textContent = 'View logs';
        lBtn.onclick = () => vscode.postMessage({ type: 'viewLogs' });
        acts.appendChild(rBtn);
        acts.appendChild(sBtn);
        acts.appendChild(lBtn);
        sp.appendChild(acts);
        if (detailText) {
          const det = document.createElement('details');
          det.innerHTML = '<summary>Show details</summary><pre></pre>';
          det.querySelector('pre').textContent = detailText;
          sp.appendChild(det);
        }
      } else {
        const items = [
          ['Starting server', splashSteps.server],
          ['Checking Ollama', splashSteps.ollama],
          ['Loading models', splashSteps.models],
          ['Ready', splashSteps.ready]
        ];
        for (const [lbl, st] of items) {
          const r = document.createElement('div');
          r.className = 'plan-step-row';
          const ic = document.createElement('span');
          if (st === 'active') { ic.className = 'spinner'; ic.style.cssText = 'width:9px;height:9px;'; }
          else ic.textContent = st === 'done' ? '\u2713' : '\u25CB';
          const t = document.createElement('span');
          t.className = 'rule-meta';
          t.textContent = lbl;
          r.appendChild(ic);
          r.appendChild(t);
          sp.appendChild(r);
        }
        const sk1 = document.createElement('div'); sk1.className = 'skel-line'; sk1.style.width = '85%';
        const sk2 = document.createElement('div'); sk2.className = 'skel-line'; sk2.style.width = '65%';
        sp.appendChild(sk1);
        sp.appendChild(sk2);
      }
      log.appendChild(sp);
    }

    connTimeoutTimer = setTimeout(() => {
      if (connState === 'connecting') {
        connState = 'disconnected';
        renderInitialSplash('Server startup timed out (15s). Check Python/Ollama and try again.', 'Run butter doctor in terminal or click View logs.');
      }
    }, 15000);
    renderInitialSplash();
    const atMenu = document.getElementById('atMenu');
    const chipsBar = document.getElementById('chipsBar');
    const attachBtn = document.getElementById('attachBtn');
    let attachedFiles = [];
    let attachedIds = [];
    let attElapsedTimer = null;
    let pendingInstallReq = null;
    let atMatches = [];
    let atIndex = 0;
    let atTimer = null;
    let currentModelKey = '';

    function isAttachmentProcessing(a) {
      const s = String((a && a.status) || '').toLowerCase();
      return s === 'processing' || s === 'uploading' || s.indexOf('reading') === 0 || s.indexOf('extracting') === 0 || s.indexOf('first ocr') === 0;
    }

    function showAttachmentProcessingNotice() {
      let warn = document.getElementById('attProcessingNotice');
      if (!warn) {
        warn = document.createElement('div');
        warn.id = 'attProcessingNotice';
        warn.className = 'notice';
        log.appendChild(warn);
      }
      warn.textContent = 'Attachment still processing — please wait until extraction finishes.';
      scrollToBottomIfPinned(true);
    }

    function checkAttachmentTimeouts(nowMs) {
      const now = nowMs || Date.now();
      for (const a of attachedIds) {
        if (isAttachmentProcessing(a)) {
          const last = a._lastProgressAt || a._startedAt || now;
          if (now - last > 120000) {
            a.status = 'failed';
            a.error = 'timed out';
          }
        }
      }
    }

    function ensureAttElapsedTimer() {
      const anyProc = attachedIds.some(isAttachmentProcessing);
      if (anyProc && !attElapsedTimer) {
        attElapsedTimer = setInterval(() => {
          checkAttachmentTimeouts(Date.now());
          if (!attachedIds.some(isAttachmentProcessing)) {
            clearInterval(attElapsedTimer);
            attElapsedTimer = null;
            const n = document.getElementById('attProcessingNotice');
            if (n) n.remove();
            renderChips();
            return;
          }
          renderChips();
        }, 1000);
      } else if (!anyProc && attElapsedTimer) {
        clearInterval(attElapsedTimer);
        attElapsedTimer = null;
      }
    }

    function showInstallCard(req) {
      pendingInstallReq = req;
      const card = document.getElementById('installCard');
      const msgEl = document.getElementById('installMsg');
      const spin = document.getElementById('installSpin');
      const retryBtn = document.getElementById('installRetryBtn');
      const nowBtn = document.getElementById('installNowBtn');
      const notNowBtn = document.getElementById('installNotNowBtn');
      const alwaysBtn = document.getElementById('installAlwaysBtn');
      if (!card || !msgEl) return;
      msgEl.textContent = req.message || 'To read images (OCR), Butter needs: rapidocr, onnxruntime, pillow (about 60 MB). Install now?';
      if (spin) spin.style.display = 'none';
      if (retryBtn) retryBtn.style.display = 'none';
      if (nowBtn) nowBtn.style.display = '';
      if (notNowBtn) notNowBtn.style.display = '';
      if (alwaysBtn) alwaysBtn.style.display = '';
      card.style.display = 'flex';
    }

    function triggerExtraInstall(always) {
      if (!pendingInstallReq) return;
      const msgEl = document.getElementById('installMsg');
      const spin = document.getElementById('installSpin');
      const nowBtn = document.getElementById('installNowBtn');
      const notNowBtn = document.getElementById('installNotNowBtn');
      const alwaysBtn = document.getElementById('installAlwaysBtn');
      const retryBtn = document.getElementById('installRetryBtn');
      if (spin) spin.style.display = 'inline-block';
      if (msgEl) msgEl.textContent = 'Installing... (takes about a minute)';
      if (nowBtn) nowBtn.style.display = 'none';
      if (notNowBtn) notNowBtn.style.display = 'none';
      if (alwaysBtn) alwaysBtn.style.display = 'none';
      if (retryBtn) retryBtn.style.display = 'none';
      vscode.postMessage({
        type: 'installExtra',
        group: pendingInstallReq.group || 'ocr',
        always: Boolean(always),
        attachmentId: pendingInstallReq.id || '',
      });
    }

    if (document.getElementById('installNowBtn')) {
      document.getElementById('installNowBtn').onclick = () => triggerExtraInstall(false);
      document.getElementById('installAlwaysBtn').onclick = () => triggerExtraInstall(true);
      document.getElementById('installRetryBtn').onclick = () => triggerExtraInstall(false);
      document.getElementById('installNotNowBtn').onclick = () => {
        const card = document.getElementById('installCard');
        if (card) card.style.display = 'none';
        if (pendingInstallReq && pendingInstallReq.id) {
          const item = attachedIds.find((x) => x.id === pendingInstallReq.id);
          if (item) {
            item.status = 'needs_install';
            item.needed_group = pendingInstallReq.group || 'ocr';
            renderChips();
          }
        }
      };
    }
    if (document.getElementById('attPreviewClose')) {
      document.getElementById('attPreviewClose').onclick = () => {
        const pv = document.getElementById('attPreview');
        if (pv) pv.style.display = 'none';
      };
    }

    function openAttachmentPreview(a) {
      const pv = document.getElementById('attPreview');
      const pvTitle = document.getElementById('attPreviewTitle');
      const pvImg = document.getElementById('attPreviewImg');
      const pvBody = document.getElementById('attPreviewBody');
      const name = (a && (a.name || a.id)) || 'Attachment';
      if (pv && pvTitle && pvBody) {
        pvTitle.textContent = name + (a && a._thumbUrl ? ' — preview' : ' — extracted preview');
        if (pvImg) {
          if (a && a._thumbUrl) {
            pvImg.src = a._thumbUrl;
            pvImg.style.display = 'block';
          } else {
            pvImg.src = '';
            pvImg.style.display = 'none';
          }
        }
        pvBody.textContent = (a && a.preview) || '(No extracted text available.)';
        pv.style.display = 'block';
      }
    }

    function renderChips() {
      chipsBar.innerHTML = '';
      for (const f of attachedFiles) {
        const chip = document.createElement('span');
        chip.className = 'chip';
        const kb = f.size ? ' (' + (f.size / 1024).toFixed(1) + ' KB)' : '';
        chip.textContent = f.path.split('/').pop() + kb;
        chip.title = f.path;
        const rm = document.createElement('button');
        rm.type = 'button';
        rm.textContent = '×';
        rm.onclick = () => {
          attachedFiles = attachedFiles.filter((x) => x.path !== f.path);
          renderChips();
        };
        chip.appendChild(rm);
        chipsBar.appendChild(chip);
      }
      for (const a of attachedIds) {
        const chip = document.createElement('span');
        chip.className = 'chip';
        const st = String(a.status || 'ready');
        const name = a.name || a.id;
        const isImgName = /\\.(png|jpe?g|webp)$/i.test(String(name || ''));
        if (a._thumbUrl) {
          const thumb = document.createElement('img');
          thumb.className = 'att-thumb';
          thumb.src = a._thumbUrl;
          thumb.alt = String(name);
          thumb.title = 'Click to preview ' + name;
          thumb.onclick = () => openAttachmentPreview(a);
          chip.appendChild(thumb);
        } else if (a.kind === 'image' || isImgName) {
          const ico = document.createElement('span');
          ico.textContent = '🖼️';
          ico.title = String(name);
          chip.appendChild(ico);
        }
        if (isAttachmentProcessing(a)) {
          const sp = document.createElement('span');
          sp.className = 'spinner';
          sp.style.cssText = 'width:10px;height:10px;margin-right:4px;';
          chip.appendChild(sp);
          const elapsed = a._startedAt ? Math.max(0, Math.round((Date.now() - a._startedAt) / 1000)) : 0;
          const stageLbl = a.stageText || 'Uploading...';
          const ocrTag = (a.kind === 'image' || stageLbl.toLowerCase().indexOf('ocr') >= 0) ? ' (OCR ' + elapsed + 's)' : ' (' + elapsed + 's)';
          const txt = document.createElement('span');
          txt.textContent = name + ' · ' + stageLbl + ocrTag;
          chip.appendChild(txt);
          if (a.kind === 'image') {
            chip.title = 'First OCR run loads the model, it can take ~20 s';
          }
        } else if (st === 'needs_install') {
          const grpKey = String(a.needed_group || 'ocr').toLowerCase();
          const isDocs = grpKey === 'docs';
          const txt = document.createElement('span');
          txt.textContent = name + (isDocs ? ' — needs PDF/Office support ' : ' — needs OCR support ');
          chip.appendChild(txt);
          const instB = document.createElement('button');
          instB.type = 'button';
          instB.textContent = isDocs ? 'Install' : 'Install OCR';
          instB.style.marginRight = '4px';
          instB.onclick = () => {
            showInstallCard({
              id: a.id,
              name,
              group: grpKey,
              message: isDocs
                ? 'To read PDF/Office files, Butter needs: pypdf, python-docx, openpyxl, pypdfium2 (about 10 MB). Install now?'
                : 'To read images (OCR), Butter needs: rapidocr, onnxruntime, pillow (about 60 MB). Install now?',
            });
          };
          chip.appendChild(instB);
        } else if (st === 'pending') {
          const txt = document.createElement('span');
          txt.textContent = name + ' (ready to send)';
          chip.appendChild(txt);
        } else if (st === 'failed') {
          chip.style.borderColor = 'var(--vscode-errorForeground)';
          const txt = document.createElement('span');
          txt.textContent = name + ' — ' + (a.error || 'failed') + ' ';
          chip.appendChild(txt);
          const retryB = document.createElement('button');
          retryB.type = 'button';
          retryB.textContent = 'Retry';
          retryB.style.marginRight = '4px';
          retryB.onclick = () => {
            a.status = 'processing';
            a.stageText = 'Retrying...';
            a._startedAt = Date.now();
            renderChips();
            vscode.postMessage({ type: 'retryAttachment', id: a.id });
          };
          chip.appendChild(retryB);
        } else {
          const txt = document.createElement('span');
          txt.style.cursor = 'pointer';
          if (a.no_text_image || (a.kind === 'image' && a.word_count === 0)) {
            txt.textContent = '✓ ' + name + ' - no text found (image only)';
          } else if (typeof a.word_count === 'number') {
            const prefix = a.kind === 'image' ? 'OCR found ' : 'found ';
            txt.textContent = '✓ ' + name + ' - ' + prefix + a.word_count + ' words (~' + (a.tokens_estimate || 0) + ' tok)';
          } else {
            txt.textContent = '✓ ' + name + (a.tokens_estimate ? ' (~' + a.tokens_estimate + ' tok)' : '');
          }
          txt.title = 'Click to preview extracted text';
          txt.onclick = () => openAttachmentPreview(a);
          chip.appendChild(txt);
        }
        const rm = document.createElement('button');
        rm.type = 'button';
        rm.textContent = '×';
        rm.onclick = () => {
          attachedIds = attachedIds.filter((x) => x.id !== a.id);
          renderChips();
        };
        chip.appendChild(rm);
        chipsBar.appendChild(chip);
      }
      ensureAttElapsedTimer();
    }

    function uploadBrowserFile(file, source, customName) {
      if (!file) return;
      const fname = customName || file.name || ('screenshot-' + Date.now() + '.png');
      const tempId = 'tmp-' + Date.now() + '-' + Math.random().toString(36).slice(2, 7);
      const isThumbImg = /^image\\/(png|jpeg|jpg|webp)$/i.test(file.type || '') || /\\.(png|jpe?g|webp)$/i.test(fname);
      attachedIds.push({
        id: tempId,
        _tempId: tempId,
        name: fname,
        kind: isThumbImg ? 'image' : undefined,
        status: 'processing',
        stageText: 'Attaching ' + fname + '...',
        _startedAt: Date.now(),
      });
      renderChips();
      const reader = new FileReader();
      reader.onerror = () => {
        attachedIds = attachedIds.filter((x) => x._tempId !== tempId && x.id !== tempId);
        renderChips();
        const div = document.createElement('div');
        div.className = 'notice';
        div.textContent = 'Could not attach ' + fname + ': failed to read file.';
        log.appendChild(div);
      };
      reader.onload = () => {
        const dataUrl = String(reader.result || '');
        const comma = dataUrl.indexOf(',');
        const b64 = comma >= 0 ? dataUrl.slice(comma + 1) : '';
        if (!b64) {
          attachedIds = attachedIds.filter((x) => x._tempId !== tempId && x.id !== tempId);
          renderChips();
          const div = document.createElement('div');
          div.className = 'notice';
          div.textContent = 'Could not attach ' + fname + ': file is empty.';
          log.appendChild(div);
          return;
        }
        if (isThumbImg && (!file.size || file.size <= 2 * 1024 * 1024)) {
          const item = attachedIds.find((x) => x._tempId === tempId || x.id === tempId);
          if (item) {
            item._thumbUrl = dataUrl;
            renderChips();
          }
        }
        vscode.postMessage({
          type: 'uploadAttachmentBytes',
          tempId,
          name: fname,
          contentBase64: b64,
          source: source || 'drop'
        });
      };
      reader.readAsDataURL(file);
    }

    if (attachBtn) {
      attachBtn.onclick = () => vscode.postMessage({ type: 'pickAttachment' });
    }
    promptEl.addEventListener('dragover', (e) => {
      e.preventDefault();
    });
    promptEl.addEventListener('drop', (e) => {
      const files = e.dataTransfer && e.dataTransfer.files;
      if (files && files.length > 0) {
        e.preventDefault();
        for (const f of files) uploadBrowserFile(f, 'drop');
      }
    });
    promptEl.addEventListener('paste', (e) => {
      const cd = e.clipboardData;
      if (!cd) return;
      const files = cd.files;
      const items = cd.items;
      let handled = false;
      if (files && files.length > 0) {
        for (const f of files) {
          const isImg = (f.type && f.type.indexOf('image/') === 0) || !f.name;
          const pname = isImg ? ('screenshot-' + Date.now() + '.png') : f.name;
          uploadBrowserFile(f, 'paste', pname);
          handled = true;
        }
      } else if (items && items.length > 0) {
        let unreadableImage = false;
        for (const it of items) {
          if (it.kind === 'file' || (it.type && it.type.indexOf('image/') === 0)) {
            const f = it.getAsFile();
            if (f) {
              const isImg = (f.type && f.type.indexOf('image/') === 0) || (it.type && it.type.indexOf('image/') === 0) || !f.name;
              const pname = isImg ? ('screenshot-' + Date.now() + '.png') : f.name;
              uploadBrowserFile(f, 'paste', pname);
              handled = true;
            } else {
              unreadableImage = true;
            }
          }
        }
        if (unreadableImage && !handled) {
          const div = document.createElement('div');
          div.className = 'notice';
          div.textContent = 'An image is on the clipboard but could not be read.';
          log.appendChild(div);
          handled = true;
        }
      }
      if (handled) {
        e.preventDefault();
      }
    });

    function appendInlineMd(parent, raw) {
      const bt = String.fromCharCode(96);
      const bs = String.fromCharCode(92);
      const tokenRe = new RegExp(
        '(' + bt + '[^' + bt + ']+' + bt
        + '|' + bs + '*' + bs + '*[^*]+' + bs + '*' + bs + '*'
        + '|' + bs + '[[^' + bs + ']]+' + bs + ']' + bs + '(https?://[^)]+' + bs + '))',
        'g'
      );
      let last = 0;
      let m;
      while ((m = tokenRe.exec(raw)) !== null) {
        if (m.index > last) {
          parent.appendChild(document.createTextNode(raw.slice(last, m.index)));
        }
        const tok = m[0];
        if (tok.startsWith(bt) && tok.endsWith(bt)) {
          const c = document.createElement('code');
          c.textContent = tok.slice(1, -1);
          parent.appendChild(c);
        } else if (tok.startsWith('**') && tok.endsWith('**')) {
          const b = document.createElement('strong');
          b.textContent = tok.slice(2, -2);
          parent.appendChild(b);
        } else if (tok.startsWith('[')) {
          const mid = tok.indexOf('](');
          const a = document.createElement('a');
          a.textContent = tok.slice(1, mid);
          a.href = tok.slice(mid + 2, -1);
          a.target = '_blank';
          a.rel = 'noopener';
          a.style.color = '#60a5fa';
          parent.appendChild(a);
        }
        last = m.index + tok.length;
      }
      if (last < raw.length) {
        parent.appendChild(document.createTextNode(raw.slice(last)));
      }
    }

    function renderMarkdownTo(container, text) {
      container.innerHTML = '';
      const fence = String.fromCharCode(96).repeat(3);
      const parts = String(text || '').split(fence);
      for (let idx = 0; idx < parts.length; idx++) {
        if (idx % 2 === 1) {
          const nl = parts[idx].indexOf('\\n');
          const lang = nl >= 0 ? parts[idx].slice(0, nl).trim() : '';
          const code = nl >= 0 ? parts[idx].slice(nl + 1) : parts[idx];
          const box = document.createElement('div');
          box.className = 'md-code-wrap';
          const hdr = document.createElement('div');
          hdr.className = 'md-code-hdr';
          const lbl = document.createElement('span');
          lbl.textContent = lang || 'code';
          const cp = document.createElement('button');
          cp.className = 'btn btn-copy';
          cp.style.padding = '1px 6px';
          cp.style.fontSize = '10px';
          cp.textContent = 'Copy';
          cp.onclick = () => {
            navigator.clipboard.writeText(code);
            cp.textContent = 'Copied!';
            setTimeout(() => { cp.textContent = 'Copy'; }, 1500);
          };
          hdr.appendChild(lbl);
          hdr.appendChild(cp);
          const pre = document.createElement('pre');
          pre.textContent = code.replace(/\\n$/, '');
          box.appendChild(hdr);
          box.appendChild(pre);
          container.appendChild(box);
          continue;
        }
        const lines = parts[idx].split('\\n');
        const listStack = [];
        const resetLists = () => { listStack.length = 0; };
        const splitRow = (rowStr) => rowStr.trim().replace(/^\\|/, '').replace(/\\|$/, '').split('|').map((c) => c.trim());
        const isSepRow = (rowStr) => /^\\|?\\s*:?-{2,}:?\\s*(\\|\\s*:?-{2,}:?\\s*)+\\|?$/.test(rowStr.trim());
        for (let liIdx = 0; liIdx < lines.length; liIdx++) {
          const line = lines[liIdx];
          const hMatch = line.match(/^(#{1,6})\\s+(.+)$/);
          const liMatch = line.match(/^(\\s*)(?:([-*])|(\\d+)\\.)\\s+(.+)$/);
          if (hMatch) {
            resetLists();
            const h = document.createElement('h' + hMatch[1].length);
            appendInlineMd(h, hMatch[2]);
            container.appendChild(h);
          } else if (line.includes('|') && liIdx + 1 < lines.length && isSepRow(lines[liIdx + 1])) {
            resetLists();
            const tbl = document.createElement('table');
            const thead = document.createElement('thead');
            const hr = document.createElement('tr');
            for (const cell of splitRow(line)) {
              const th = document.createElement('th');
              appendInlineMd(th, cell);
              hr.appendChild(th);
            }
            thead.appendChild(hr);
            tbl.appendChild(thead);
            const tbody = document.createElement('tbody');
            liIdx += 2;
            while (liIdx < lines.length && lines[liIdx].includes('|') && lines[liIdx].trim()) {
              const tr = document.createElement('tr');
              for (const cell of splitRow(lines[liIdx])) {
                const td = document.createElement('td');
                appendInlineMd(td, cell);
                tr.appendChild(td);
              }
              tbody.appendChild(tr);
              liIdx++;
            }
            liIdx--;
            tbl.appendChild(tbody);
            container.appendChild(tbl);
          } else if (liMatch) {
            const indent = liMatch[1].length;
            const tag = liMatch[3] ? 'ol' : 'ul';
            while (listStack.length > 0 && indent < listStack[listStack.length - 1].indent) {
              listStack.pop();
            }
            if (listStack.length === 0 || indent > listStack[listStack.length - 1].indent || listStack[listStack.length - 1].tag !== tag) {
              const newList = document.createElement(tag);
              if (listStack.length > 0 && listStack[listStack.length - 1].lastLi) {
                listStack[listStack.length - 1].lastLi.appendChild(newList);
              } else {
                container.appendChild(newList);
              }
              listStack.push({ indent, tag, el: newList, lastLi: null });
            }
            const cur = listStack[listStack.length - 1];
            const li = document.createElement('li');
            appendInlineMd(li, liMatch[4]);
            cur.el.appendChild(li);
            cur.lastLi = li;
          } else if (!line.trim()) {
            resetLists();
          } else {
            resetLists();
            const p = document.createElement('p');
            appendInlineMd(p, line);
            container.appendChild(p);
          }
        }
      }
    }

    const sendBtn = document.getElementById('send');
    let taskRunning = false;
    let activeThinkingPre = null;
    let busyTimer = null;
    let busyStartedAt = 0;
    let lastEventAt = 0;
    let baseStageLabel = 'Thinking';

    function updateBusyLabel() {
      if (!taskRunning) return;
      const elapsed = Math.floor((Date.now() - busyStartedAt) / 1000);
      const idle = Math.floor((Date.now() - lastEventAt) / 1000);
      stageText.textContent = '';
      const main = document.createElement('span');
      main.textContent = baseStageLabel + ' (' + elapsed + 's)';
      stageText.appendChild(main);
      if (idle >= 30) {
        const warn = document.createElement('span');
        warn.className = 'stage-warn';
        warn.textContent = ' · No activity for ' + idle + 's (may be stuck — click Stop to cancel)';
        stageText.appendChild(warn);
      }
    }

    const sendSvg = '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="M8 13V3M3.5 7.5L8 3l4.5 4.5"/></svg>';
    const stopSquareSvg = '<svg viewBox="0 0 16 16" fill="currentColor"><rect x="4" y="4" width="8" height="8" rx="1.2"/></svg>';

    function setTaskRunning(running) {
      taskRunning = running;
      if (sendBtn) {
        sendBtn.disabled = false;
        sendBtn.classList.toggle('running', running);
        sendBtn.innerHTML = running ? stopSquareSvg : sendSvg;
        sendBtn.title = running ? 'Stop current task' : 'Send (Enter)';
        sendBtn.setAttribute('aria-label', running ? 'Stop current task' : 'Send message');
      }
      if (running) {
        lastEventAt = Date.now();
        if (!busyStartedAt) busyStartedAt = Date.now();
        busyBar.classList.add('open');
        if (!busyTimer) {
          busyTimer = setInterval(updateBusyLabel, 1000);
        }
        updateBusyLabel();
      } else {
        busyBar.classList.remove('open');
        activeThinkingPre = null;
        busyStartedAt = 0;
        if (busyTimer) {
          clearInterval(busyTimer);
          busyTimer = null;
        }
      }
    }

    function renderPendingBar(entries) {
      const bar = document.getElementById('pendingBar');
      if (!bar) return;
      if (!Array.isArray(entries) || entries.length === 0) {
        bar.classList.remove('open', 'expanded');
        bar.innerHTML = '';
        return;
      }
      const wasExpanded = bar.classList.contains('expanded');
      bar.classList.add('open');
      if (wasExpanded) bar.classList.add('expanded');
      bar.innerHTML = '';
      const hdr = document.createElement('div');
      hdr.className = 'pending-row';
      const totalAdd = entries.reduce((s, e) => s + (e.added || 0), 0);
      const totalDel = entries.reduce((s, e) => s + (e.removed || 0), 0);
      const toggleBtn = document.createElement('button');
      toggleBtn.type = 'button';
      toggleBtn.className = 'icon-act-btn';
      toggleBtn.style.cssText = 'border:none;padding:2px 4px;gap:6px;color:var(--vscode-foreground);font-weight:600;font-size:12px;';
      const noun = entries.length === 1 ? '1 file changed' : entries.length + ' files changed';
      toggleBtn.setAttribute('aria-expanded', String(wasExpanded));
      toggleBtn.textContent = (wasExpanded ? '\u25BE ' : '\u25B8 ') + noun + ' +' + totalAdd + ' -' + totalDel;
      toggleBtn.onclick = () => {
        const exp = bar.classList.toggle('expanded');
        toggleBtn.setAttribute('aria-expanded', String(exp));
        toggleBtn.textContent = (exp ? '\u25BE ' : '\u25B8 ') + noun + ' +' + totalAdd + ' -' + totalDel;
      };
      const acts = document.createElement('div');
      acts.className = 'row';
      const accAll = document.createElement('button');
      accAll.type = 'button';
      accAll.className = 'btn btn-yes';
      accAll.style.padding = '2px 8px';
      accAll.textContent = 'Accept all';
      accAll.onclick = () => vscode.postMessage({ type: 'acceptBaseline', all: true });
      const rejAll = document.createElement('button');
      rejAll.type = 'button';
      rejAll.className = 'btn btn-no';
      rejAll.style.padding = '2px 8px';
      rejAll.textContent = 'Reject all';
      rejAll.onclick = () => vscode.postMessage({ type: 'rejectBaseline', all: true });
      acts.appendChild(accAll);
      acts.appendChild(rejAll);
      hdr.appendChild(toggleBtn);
      hdr.appendChild(acts);
      bar.appendChild(hdr);

      const list = document.createElement('div');
      list.className = 'pending-list';
      for (const e of entries) {
        const row = document.createElement('div');
        row.className = 'pending-row file-row';
        row.title = e.path;
        row.setAttribute('role', 'button');
        row.tabIndex = 0;
        const openIt = () => vscode.postMessage({ type: 'openDiff', path: e.path });
        row.onclick = openIt;
        row.onkeydown = (ev) => {
          if (ev.key === 'Enter' || ev.key === ' ') {
            ev.preventDefault();
            openIt();
          }
        };
        const left = document.createElement('div');
        left.style.cssText = 'flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;';
        const slash = e.path.lastIndexOf('/');
        const fname = slash >= 0 ? e.path.slice(slash + 1) : e.path;
        const fdir = slash >= 0 ? e.path.slice(0, slash) : '';
        const nameEl = document.createElement('strong');
        nameEl.textContent = fname;
        left.appendChild(nameEl);
        if (fdir) {
          const dirEl = document.createElement('span');
          dirEl.className = 'pending-dir';
          dirEl.textContent = fdir;
          left.appendChild(dirEl);
        }
        const counts = document.createElement('span');
        counts.className = 'diff-counts';
        counts.innerHTML = '<span class="diff-add">+' + (e.added || 0) + '</span> <span class="diff-del">-' + (e.removed || 0) + '</span>';
        const rActs = document.createElement('div');
        rActs.className = 'row';
        const df = document.createElement('button');
        df.type = 'button';
        df.className = 'icon-act-btn';
        df.title = 'Open diff (' + e.path + ')';
        df.textContent = 'Diff';
        df.onclick = (ev) => { ev.stopPropagation(); openIt(); };
        const ac = document.createElement('button');
        ac.type = 'button';
        ac.className = 'icon-act-btn';
        ac.title = 'Accept ' + fname;
        ac.textContent = '\u2713';
        ac.onclick = (ev) => { ev.stopPropagation(); vscode.postMessage({ type: 'acceptBaseline', path: e.path }); };
        const rj = document.createElement('button');
        rj.type = 'button';
        rj.className = 'icon-act-btn';
        rj.title = 'Reject ' + fname;
        rj.textContent = '\u2715';
        rj.onclick = (ev) => { ev.stopPropagation(); vscode.postMessage({ type: 'rejectBaseline', path: e.path }); };
        rActs.appendChild(counts);
        rActs.appendChild(df);
        rActs.appendChild(ac);
        rActs.appendChild(rj);
        row.appendChild(left);
        row.appendChild(rActs);
        list.appendChild(row);
      }
      bar.appendChild(list);
    }

    function formatToolTitle(name, args, ok, outText, meta) {
      const p = args && args.path ? String(args.path).split('/').pop().split('\\\\').pop() : '';
      if (!ok) {
        if (name === 'edit_file') return 'Edit failed: ' + (p || 'file');
        if (name === 'write_file') return 'Write failed: ' + (p || 'file');
        if (name === 'run_command') {
          const cmd = args && args.command ? String(args.command).slice(0, 32) : 'command';
          return 'Command failed: ' + cmd;
        }
        return name + ' failed' + (p ? ': ' + p : '');
      }
      if ((name === 'write_file' || name === 'edit_file') && String(outText || '').startsWith('No changes:')) {
        return 'No changes: ' + (p || 'file');
      }
      const hasStats = meta && (typeof meta.added === 'number' || typeof meta.removed === 'number');
      const statsPart = hasStats
        ? (typeof meta.lines === 'number' && name === 'write_file' ? ' · ' + meta.lines + ' lines' : '') +
          ' · +' + (meta.added || 0) + ' -' + (meta.removed || 0)
        : '';
      if (name === 'write_file') return 'Wrote ' + (p || 'file') + statsPart;
      if (name === 'edit_file') return 'Edited ' + (p || 'file') + statsPart;
      if (name === 'read_file') return 'Read ' + (p || 'file');
      if (name === 'list_files') return 'Listed ' + (p || '.');
      if (name === 'search_files') return 'Searched ' + (args && args.pattern ? String(args.pattern).slice(0, 28) : 'files');
      if (name === 'file_outline') return 'Outlined ' + (p || 'file');
      if (name === 'run_command') {
        const cmd = args && args.command ? String(args.command).slice(0, 36) : 'command';
        const ecMatch = String(outText || '').match(/Exit code:\s*(-?\d+)/);
        const ecSuffix = ecMatch && ecMatch[1] !== '0' ? ' · exit ' + ecMatch[1] : '';
        return 'Ran ' + cmd + ecSuffix;
      }
      if (name === 'web_search') return 'Searched web';
      if (name === 'fetch_url') return 'Fetched URL';
      if (name === 'memory') return 'Memory';
      return name + (p ? ' ' + p : '');
    }

    function formatReadableArgs(name, args) {
      if (!args || typeof args !== 'object' || Object.keys(args).length === 0) return '';
      if (name === 'run_command' && args.command) return '$ ' + String(args.command) + '\\n\\n';
      if ((name === 'write_file' || name === 'edit_file' || name === 'read_file' || name === 'list_files') && args.path) {
        return 'File: ' + String(args.path) + '\\n\\n';
      }
      const lines = [];
      for (const [k, v] of Object.entries(args)) {
        if (k === 'content' || k === 'new_text' || k === 'old_text') continue;
        lines.push(k + ': ' + String(v));
      }
      return lines.length ? lines.join('\\n') + '\\n\\n' : '';
    }

    function friendlyErrorLine(outText) {
      const raw = String(outText || '').split('\\n').find((l) => l.trim() && !l.startsWith('[')) || 'Failed';
      return raw.length > 70 ? raw.slice(0, 70) + '...' : raw;
    }

    function buildToolRowEl(name, args, ok, outText, dur, meta) {
      const det = document.createElement('details');
      det.className = 'tool-row';
      det.open = false;
      const isNoChange = ok && (name === 'write_file' || name === 'edit_file') && String(outText || '').startsWith('No changes:');
      const sum = document.createElement('summary');
      const left = document.createElement('span');
      left.style.cssText = 'display:inline-flex;align-items:center;gap:6px;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;';
      if (!isNoChange) {
        const icon = document.createElement('span');
        icon.textContent = ok ? '\u2713' : '\u2717';
        icon.style.color = ok ? 'var(--vscode-testing-iconPassed)' : 'var(--vscode-errorForeground)';
        left.appendChild(icon);
      } else {
        left.style.color = 'var(--vscode-descriptionForeground)';
      }
      const lbl = document.createElement('span');
      lbl.textContent = formatToolTitle(name, args, ok, outText, meta);
      left.appendChild(lbl);
      if (!ok) {
        const errSpan = document.createElement('span');
        errSpan.className = 'tool-err-msg';
        errSpan.textContent = friendlyErrorLine(outText) + ' · Details';
        left.appendChild(errSpan);
      }
      const right = document.createElement('span');
      right.className = 'tool-dur';
      right.textContent = dur || '';
      sum.appendChild(left);
      sum.appendChild(right);
      det.appendChild(sum);

      const preEl = document.createElement('pre');
      const argsTxt = formatReadableArgs(name, args);
      const fullTxt = argsTxt + (outText || '(no output)');
      preEl.textContent = fullTxt.length > 1200 ? fullTxt.slice(0, 1200) + '\\n... (truncated)' : fullTxt;
      det.appendChild(preEl);
      if (fullTxt.length > 1200) {
        const moreBtn = document.createElement('button');
        moreBtn.type = 'button';
        moreBtn.className = 'btn btn-copy';
        moreBtn.textContent = 'Show more';
        moreBtn.onclick = () => { preEl.textContent = fullTxt; moreBtn.remove(); };
        det.appendChild(moreBtn);
      }
      return det;
    }

    function renderPlanCard() {
      if (!activePlanBox) {
        activePlanBox = document.createElement('details');
        activePlanBox.className = 'plan-box';
        activePlanBox.open = true;
        log.appendChild(activePlanBox);
      }
      const steps = lastPlanSteps || [];
      const doneCount = steps.filter((s) => s.status === 'done').length;
      const stoppedCount = steps.filter((s) => s.status === 'stopped').length;
      const total = steps.length;
      const allDone = total > 0 && doneCount === total;
      let hasRemaining = false;
      activeStepIdx = -1;
      for (let i = 0; i < steps.length; i++) {
        if (steps[i].status === 'active') activeStepIdx = i;
        if (steps[i].status === 'active' || steps[i].status === 'pending') hasRemaining = true;
      }
      planActive = stoppedCount === 0 && hasRemaining;
      if (stoppedCount > 0) setTaskRunning(false);
      if (allDone) activePlanBox.open = false;

      activePlanBox.innerHTML = '';
      const sum = document.createElement('summary');
      const titleSpan = document.createElement('span');
      titleSpan.textContent = (stoppedCount > 0 ? 'Stopped - ' : 'Plan - ') + doneCount + ' of ' + total + ' done';
      const chev = document.createElement('span');
      chev.className = 'rule-meta';
      chev.textContent = activePlanBox.open ? '\u25BE' : '\u25B8';
      sum.appendChild(titleSpan);
      sum.appendChild(chev);
      activePlanBox.appendChild(sum);

      const track = document.createElement('div');
      track.className = 'plan-progress-track';
      const fill = document.createElement('div');
      fill.className = 'plan-progress-fill';
      fill.style.width = (total > 0 ? Math.round((doneCount / total) * 100) : 0) + '%';
      track.appendChild(fill);
      activePlanBox.appendChild(track);

      for (let i = 0; i < steps.length; i++) {
        const st = steps[i];
        const wrap = document.createElement('div');
        wrap.className = 'plan-step ' + (st.status || 'pending');
        const row = document.createElement('div');
        row.className = 'plan-step-row';
        const stIcon = document.createElement('span');
        if (st.status === 'active') {
          stIcon.className = 'spinner';
          stIcon.style.cssText = 'width:9px;height:9px;';
        } else {
          stIcon.textContent = st.status === 'done'
            ? '\u2713'
            : (st.status === 'failed'
              ? '\u2717'
              : (st.status === 'stopped' ? '\u25A0' : (st.status === 'skipped' ? '\u2014' : '\u25CB')));
        }
        const stTxt = document.createElement('span');
        stTxt.textContent = (st.text || '') + (st.status === 'stopped' ? ' (Stopped)' : '');
        row.appendChild(stIcon);
        row.appendChild(stTxt);
        wrap.appendChild(row);
        const toolsForStep = stepToolsMap.get(i) || [];
        if (toolsForStep.length > 0) {
          const td = document.createElement('details');
          td.className = 'step-tools';
          const ts = document.createElement('summary');
          ts.textContent = toolsForStep.length + (toolsForStep.length === 1 ? ' tool call' : ' tool calls');
          td.appendChild(ts);
          for (const tel of toolsForStep) td.appendChild(tel);
          wrap.appendChild(td);
        }
        activePlanBox.appendChild(wrap);
      }
    }

    function sendPrompt() {
      const p = promptEl.value.trim();
      if (!p) return;
      if (taskRunning) {
        const warn = document.createElement('div');
        warn.className = 'notice';
        warn.textContent = 'A task is currently running. Click Stop before sending another message.';
        log.appendChild(warn);
        scrollToBottomIfPinned(true);
        return;
      }
      const curCustom = cachedModes.find((m) => m.id === currentWorkMode);
      if (curCustom) {
        const ci = customModeCloudInfo(curCustom);
        if (ci.missingKey) {
          const warn = document.createElement('div');
          warn.className = 'notice';
          warn.textContent = 'Cannot run ' + curCustom.label + ': needs ' + ci.missingKey + ' API key (add it in Settings).';
          log.appendChild(warn);
          scrollToBottomIfPinned(true);
          return;
        }
      }
      atMenu.classList.remove('open');
      planCopyParts = [];
      isPlanRun = false;
      activePlanBox = null;
      activeStepIdx = -1;
      stepToolsMap = new Map();
      lastPlanSteps = [];
      activeThinkingPre = null;
      const empOrSplash = log.querySelector('.empty-box, .splash-box');
      if (empOrSplash) empOrSplash.remove();
      const div = document.createElement('div');
      div.className = 'user-msg';
      const txtEl = document.createElement('div');
      txtEl.textContent = p;
      div.appendChild(txtEl);
      if (attachedFiles.length > 0 || attachedIds.length > 0) {
        const attRow = document.createElement('div');
        attRow.className = 'user-msg-atts';
        attRow.style.cssText = 'display:flex;flex-wrap:wrap;gap:6px;margin-top:6px;';
        for (const f of attachedFiles) {
          const badge = document.createElement('span');
          badge.className = 'chip';
          badge.textContent = '📎 ' + (f.path.split('/').pop() || f.path);
          attRow.appendChild(badge);
        }
        for (const a of attachedIds) {
          const badge = document.createElement('span');
          badge.className = 'chip';
          if (a._thumbUrl) {
            const im = document.createElement('img');
            im.className = 'att-thumb';
            im.src = a._thumbUrl;
            im.alt = String(a.name || 'image');
            im.style.width = '32px';
            im.style.height = '32px';
            badge.appendChild(im);
          }
          const lbl = document.createElement('span');
          const aname = a.name || a.id;
          if (isAttachmentProcessing(a) || a.status === 'pending') {
            lbl.textContent = aname + ' (extracting for AI...)';
          } else if (a.no_text_image || (a.kind === 'image' && a.word_count === 0)) {
            lbl.textContent = aname + ' (sent, no text read)';
          } else if (typeof a.word_count === 'number') {
            lbl.textContent = aname + ' (sent, ' + a.word_count + ' words)';
          } else {
            lbl.textContent = aname + ' (sent)';
          }
          badge.appendChild(lbl);
          attRow.appendChild(badge);
        }
        div.appendChild(attRow);
      }
      log.appendChild(div);
      if (currentWorkMode === 'chat') {
        const lowerP = p.toLowerCase();
        const words = new Set(lowerP.split(/[^a-z]+/));
        const verbs = ['create', 'write', 'add', 'edit', 'update', 'fix', 'test', 'run', 'pytest', 'unittest', 'build', 'install'];
        let hits = 0;
        for (const v of verbs) {
          if (words.has(v)) hits++;
        }
        if (hits >= 2 || (lowerP.indexOf(' and ') >= 0 && hits >= 1 && (lowerP.indexOf('.py') >= 0 || lowerP.indexOf('.ts') >= 0 || lowerP.indexOf('.js') >= 0))) {
          const tip = document.createElement('div');
          tip.className = 'notice';
          tip.textContent = 'Tip: This looks like a multi-step task. Use Plan mode?';
          log.appendChild(tip);
        }
      }
      scrollToBottomIfPinned(true);
      baseStageLabel = currentWorkMode + ' · ' + (modelPickBtn.title || 'model') + ' · Starting...';
      setTaskRunning(true);
      const atts = [
        ...attachedFiles.map((f) => ({ path: f.path })),
        ...attachedIds.map((a) => ({ id: a.id })),
      ];
      vscode.postMessage({ type: 'sendTask', prompt: p, attachments: atts });
      promptEl.value = '';
      promptEl.style.height = 'auto';
      promptEl.style.overflowY = 'hidden';
      attachedFiles = [];
      attachedIds = [];
      renderChips();
    }

    function insertAtSelection(item) {
      const val = promptEl.value;
      const pos = promptEl.selectionStart || val.length;
      const before = val.slice(0, pos);
      const after = val.slice(pos);
      const m = before.match(/(^|\s)@([^\s@]*)$/);
      if (m) {
        const start = pos - m[2].length - 1;
        promptEl.value = val.slice(0, start) + '@' + item.path + ' ' + after;
      }
      if (item.attachable !== false && !attachedFiles.some((x) => x.path === item.path)) {
        attachedFiles.push(item);
        renderChips();
      }
      atMenu.classList.remove('open');
      promptEl.focus();
    }

    function autoResizePrompt() {
      promptEl.style.height = 'auto';
      const h = Math.min(promptEl.scrollHeight, 152);
      promptEl.style.height = h + 'px';
      promptEl.style.overflowY = promptEl.scrollHeight > 152 ? 'auto' : 'hidden';
    }

    promptEl.addEventListener('input', () => {
      autoResizePrompt();
      const pos = promptEl.selectionStart || 0;
      const before = promptEl.value.slice(0, pos);
      const m = before.match(/(^|\s)@([^\s@]*)$/);
      if (!m) {
        atMenu.classList.remove('open');
        return;
      }
      const q = m[2];
      clearTimeout(atTimer);
      atTimer = setTimeout(() => {
        vscode.postMessage({ type: 'listFiles', query: q });
      }, 120);
    });

    document.getElementById('send').onclick = () => {
      if (taskRunning) {
        baseStageLabel = 'Stopping...';
        updateBusyLabel();
        vscode.postMessage({ type: 'stopTask' });
        setTimeout(() => {
          if (taskRunning && baseStageLabel === 'Stopping...') {
            planActive = false;
            setTaskRunning(false);
          }
        }, 2000);
        return;
      }
      sendPrompt();
    };
    promptEl.addEventListener('keydown', (e) => {
      if (atMenu.classList.contains('open') && atMatches.length > 0) {
        if (e.key === 'ArrowDown') {
          e.preventDefault();
          atIndex = (atIndex + 1) % atMatches.length;
          renderAtMenu();
          return;
        }
        if (e.key === 'ArrowUp') {
          e.preventDefault();
          atIndex = (atIndex - 1 + atMatches.length) % atMatches.length;
          renderAtMenu();
          return;
        }
        if (e.key === 'Enter' || e.key === 'Tab') {
          e.preventDefault();
          insertAtSelection(atMatches[atIndex]);
          return;
        }
        if (e.key === 'Escape') {
          e.preventDefault();
          atMenu.classList.remove('open');
          return;
        }
      }
      if (e.key === 'Enter' && !e.shiftKey) {
        e.preventDefault();
        sendPrompt();
      }
    });

    function renderAtMenu() {
      atMenu.innerHTML = '';
      if (atMatches.length === 0) {
        const empty = document.createElement('div');
        empty.className = 'rule-meta';
        empty.style.padding = '4px 6px';
        empty.textContent = 'No matching files';
        atMenu.appendChild(empty);
        return;
      }
      atMatches.forEach((item, i) => {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'model-opt' + (i === atIndex ? ' active' : '');
        btn.setAttribute('role', 'option');
        const nm = document.createElement('span');
        nm.className = 'model-opt-name';
        nm.textContent = item.path;
        btn.appendChild(nm);
        if (!item.attachable) {
          const dt = document.createElement('span');
          dt.className = 'model-opt-detail';
          dt.textContent = 'too large/binary';
          btn.appendChild(dt);
        }
        btn.onclick = () => insertAtSelection(item);
        atMenu.appendChild(btn);
      });
    }
    const stopBtnEl = document.getElementById('stopBtn');
    if (stopBtnEl) {
      stopBtnEl.onclick = () => {
        vscode.postMessage({ type: 'stopTask' });
        setTaskRunning(false);
      };
    }
    ctxMeter.onclick = (e) => {
      e.stopPropagation();
      ctxPopover.classList.toggle('open');
    };
    document.addEventListener('click', (e) => {
      if (!ctxPopover.contains(e.target) && e.target !== ctxMeter) {
        ctxPopover.classList.remove('open');
      }
    });
    document.getElementById('tabChats').onclick = () => {
      historyList.textContent = 'Loading...';
      vscode.postMessage({ type: 'listSessions' });
    };
    document.getElementById('tabRuns').onclick = () => {
      historyList.textContent = 'Loading...';
      vscode.postMessage({ type: 'listRuns' });
    };
    function performNewChat() {
      const hasContent = Boolean(log.querySelector('.user-msg, .ai-msg')) || attachedFiles.length > 0 || attachedIds.length > 0;
      showPage(null, { pushHistory: false });
      openedFromHistory = false;
      if (!hasContent) {
        if (promptEl) promptEl.focus();
        return;
      }
      lastSavedChatHtml = log.innerHTML;
      log.innerHTML = '';
      activePlanBox = null;
      planActive = false;
      planCopyParts = [];
      isPlanRun = false;
      attachedFiles = [];
      attachedIds = [];
      renderChips();
      renderInitialSplash();
      vscode.postMessage({ type: 'newSession', showToast: true });
    }

    function showNewChatConfirm() {
      let box = document.getElementById('newChatConfirm');
      if (box) box.remove();
      box = document.createElement('div');
      box.id = 'newChatConfirm';
      box.className = 'notice';
      box.style.cssText = 'display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;';
      const lbl = document.createElement('span');
      lbl.textContent = 'A task is still running. Stop it and start a new chat?';
      const acts = document.createElement('div');
      acts.className = 'row';
      const stopBtn = document.createElement('button');
      stopBtn.type = 'button';
      stopBtn.className = 'btn btn-no';
      stopBtn.textContent = 'Stop & New';
      stopBtn.onclick = () => {
        box.remove();
        vscode.postMessage({ type: 'stopTask' });
        performNewChat();
      };
      const cancelBtn = document.createElement('button');
      cancelBtn.type = 'button';
      cancelBtn.className = 'btn btn-copy';
      cancelBtn.textContent = 'Cancel';
      cancelBtn.onclick = () => box.remove();
      acts.appendChild(stopBtn);
      acts.appendChild(cancelBtn);
      box.appendChild(lbl);
      box.appendChild(acts);
      log.appendChild(box);
      scrollToBottomIfPinned(true);
    }

    function showSavedChatToast(prevId) {
      lastSavedSessionId = prevId || '';
      const old = document.getElementById('newChatToast');
      if (old) old.remove();
      if (undoToastTimer) clearTimeout(undoToastTimer);
      const toast = document.createElement('div');
      toast.id = 'newChatToast';
      toast.className = 'notice';
      toast.style.cssText = 'display:flex;align-items:center;justify-content:space-between;gap:8px;';
      const txt = document.createElement('span');
      txt.textContent = 'Chat saved to History. Started a new chat.';
      const undo = document.createElement('button');
      undo.type = 'button';
      undo.className = 'btn btn-copy';
      undo.textContent = 'Undo';
      undo.onclick = () => {
        toast.remove();
        if (lastSavedSessionId) {
          vscode.postMessage({ type: 'loadSession', id: lastSavedSessionId });
        } else if (lastSavedChatHtml) {
          log.innerHTML = lastSavedChatHtml;
        }
      };
      toast.appendChild(txt);
      toast.appendChild(undo);
      log.appendChild(toast);
      undoToastTimer = setTimeout(() => {
        if (toast.parentNode) toast.remove();
      }, 10000);
    }

    document.getElementById('newBtn').onclick = () => {
      if (typeof taskRunning !== 'undefined' && taskRunning) {
        showNewChatConfirm();
        return;
      }
      performNewChat();
    };
    document.getElementById('settingsBtn').onclick = () => {
      showPage('settingsPanel');
      if (settingsPanel.classList.contains('open')) {
        renderKeysStatus();
        vscode.postMessage({ type: 'getSettings' });
      }
    };
    document.getElementById('modesBtn').onclick = () => {
      showPage('modesPanel');
      if (modesPanel.classList.contains('open')) {
        vscode.postMessage({ type: 'listModes' });
      }
    };
    if (document.getElementById('newSkillBtn')) {
      document.getElementById('newSkillBtn').onclick = () => {
        pendingSkillOverwrite = false;
        if (skillsError) skillsError.style.display = 'none';
        document.getElementById('skillNameInput').value = '';
        document.getElementById('skillNameInput').disabled = false;
        document.getElementById('skillDescInput').value = '';
        document.getElementById('skillTextInput').value = '';
        document.getElementById('skillTokCount').textContent = '0 est. tokens';
        document.getElementById('skillWarn').style.display = 'none';
        if (skillEditor) skillEditor.classList.add('open');
      };
      document.getElementById('cancelSkillBtn').onclick = () => {
        pendingSkillOverwrite = false;
        if (skillEditor) skillEditor.classList.remove('open');
      };
      document.getElementById('skillTextInput').oninput = () => {
        const txt = document.getElementById('skillTextInput').value || '';
        const est = Math.ceil(txt.length / 3.5);
        document.getElementById('skillTokCount').textContent = est + ' est. tokens';
        const ctxSel = document.getElementById('ctxWinSelect');
        const win = parseInt((ctxSel && ctxSel.value) || '8192', 10);
        const warnEl = document.getElementById('skillWarn');
        if (warnEl) {
          if (est > Math.floor(win * 0.1)) {
            warnEl.textContent = 'Warning: large skill for ' + win + ' token window (keep <= ' + Math.floor(win * 0.1) + ' tok).';
            warnEl.style.display = 'block';
          } else {
            warnEl.style.display = 'none';
          }
        }
      };
      document.getElementById('saveSkillBtn').onclick = () => {
        const name = (document.getElementById('skillNameInput').value || '').trim();
        const desc = (document.getElementById('skillDescInput').value || '').trim();
        const instr = (document.getElementById('skillTextInput').value || '').trim();
        if (skillsError) skillsError.style.display = 'none';
        vscode.postMessage({
          type: 'saveSkill',
          name,
          description: desc,
          instructions: instr,
          overwrite: pendingSkillOverwrite,
        });
      };
    }
    document.getElementById('newModeBtn').onclick = () => {
      modeIsNew = true;
      document.getElementById('modeIdInput').value = '';
      document.getElementById('modeIdInput').disabled = false;
      document.getElementById('modeLabelInput').value = '';
      refreshAllRoleDropdowns();
      modeEditor.classList.add('open');
    };
    for (const [pId, mId] of [
      ['modePlanProv', 'modePlanMod'],
      ['modeResProv', 'modeResMod'],
      ['modeWorkProv', 'modeWorkMod'],
      ['modeRevProv', 'modeRevMod']
    ]) {
      const pEl = document.getElementById(pId);
      if (pEl) {
        pEl.onchange = () => {
          populateRoleModels(pId, mId);
          if (pEl.value === 'gemini' || pEl.value === 'deepseek') {
            vscode.postMessage({ type: 'refreshModels' });
          }
        };
      }
    }
    document.getElementById('cancelModeBtn').onclick = () => {
      modeEditor.classList.remove('open');
    };
    document.getElementById('saveModeBtn').onclick = () => {
      const errEl = document.getElementById('modeEditorError');
      if (errEl) { errEl.style.display = 'none'; errEl.innerHTML = ''; }
      const label = document.getElementById('modeLabelInput').value.trim();
      const rawId = document.getElementById('modeIdInput').value.trim() || label.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '');
      if (!rawId || !/^[a-z0-9][a-z0-9_-]{0,63}$/.test(rawId)) {
        if (errEl) { errEl.textContent = 'Invalid mode id (use a-z, 0-9, -, _).'; errEl.style.display = 'block'; }
        return;
      }
      const roles = [
        ['Planner', document.getElementById('modePlanProv').value, document.getElementById('modePlanMod').value.trim()],
        ['Researcher', document.getElementById('modeResProv').value, document.getElementById('modeResMod').value.trim()],
        ['Worker', document.getElementById('modeWorkProv').value, document.getElementById('modeWorkMod').value.trim()],
        ['Reviewer', document.getElementById('modeRevProv').value, document.getElementById('modeRevMod').value.trim()],
      ];
      for (const [rName, rProv, rMod] of roles) {
        if (!rMod) {
          if (errEl) { errEl.textContent = rName + ': select a valid model for ' + rProv + '.'; errEl.style.display = 'block'; }
          return;
        }
        if ((rProv === 'gemini' || rProv === 'deepseek' || rProv === 'openai') && !hasApiKey(rProv)) {
          if (errEl) {
            errEl.textContent = rName + ' (' + rProv + ') needs API key. ';
            const link = document.createElement('button');
            link.type = 'button';
            link.className = 'btn btn-copy';
            link.textContent = 'Open Settings';
            link.onclick = () => showPage('settingsPanel');
            errEl.appendChild(link);
            errEl.style.display = 'block';
          }
          return;
        }
      }
      const modeObj = {
        id: rawId,
        label: label || rawId,
        planner: { provider: roles[0][1], model: roles[0][2] },
        researcher: { provider: roles[1][1], model: roles[1][2] },
        search_backend: document.getElementById('modeSearchBackend').value,
        worker: { provider: roles[2][1], model: roles[2][2] },
        reviewer: { provider: roles[3][1], model: roles[3][2] }
      };
      vscode.postMessage({ type: 'saveMode', isNew: modeIsNew, mode: modeObj });
      modeEditor.classList.remove('open');
    };
    document.getElementById('rulesBtn').onclick = () => {
      showPage('rulesPanel');
      if (rulesPanel.classList.contains('open')) {
        rulesError.style.display = 'none';
        rulesList.textContent = 'Loading...';
        vscode.postMessage({ type: 'listRules' });
      }
    };
    const ruleTemplates = {
      safety: { name: 'safety-checks', text: 'Never run destructive shell commands or expose secrets from .env or key files.' },
      style: { name: 'code-style', text: 'Keep functions small, typed, and consistent with existing project formatting.' },
      'test-first': { name: 'test-first', text: 'Write or update unit tests before marking any code change complete.' },
      short: { name: 'concise-answers', text: 'Keep answers concise; cite exact file paths and line numbers.' },
    };
    for (const tplBtn of document.querySelectorAll('[data-rtpl]')) {
      tplBtn.onclick = () => {
        const key = tplBtn.getAttribute('data-rtpl');
        const tpl = key && ruleTemplates[key];
        if (!tpl) return;
        if (!ruleNameInput.disabled && !ruleNameInput.value.trim()) ruleNameInput.value = tpl.name;
        ruleTextInput.value = tpl.text;
        ruleTokCount.textContent = Math.ceil(tpl.text.length / 3.5) + ' est. tokens';
      };
    }
    if (document.getElementById('sxStartBtn')) {
      document.getElementById('sxStartBtn').onclick = () => vscode.postMessage({ type: 'searchControl', action: 'start' });
      document.getElementById('sxStopBtn').onclick = () => vscode.postMessage({ type: 'searchControl', action: 'stop' });
      document.getElementById('sxTestBtn').onclick = () => vscode.postMessage({ type: 'searchControl', action: 'test' });
    }
    if (document.getElementById('mcpAddBtn')) {
      document.getElementById('mcpAddBtn').onclick = () => {
        const sel = document.getElementById('mcpPresetSel');
        if (sel) vscode.postMessage({ type: 'mcpControl', action: 'add', name: sel.value });
      };
    }
    if (document.getElementById('settingsOcrInstallBtn')) {
      document.getElementById('settingsOcrInstallBtn').onclick = () => {
        showInstallCard({
          group: 'ocr',
          message: 'To read images (OCR), Butter needs: rapidocr, onnxruntime, pillow (about 60 MB). Install now?',
        });
        showPage(null);
      };
    }
    if (document.getElementById('clearAttBtn')) {
      document.getElementById('clearAttBtn').onclick = () => vscode.postMessage({ type: 'clearAttachments' });
    }
    if (document.getElementById('settingsPermSelect')) {
      document.getElementById('settingsPermSelect').onchange = (e) => {
        const v = e.target.value;
        vscode.postMessage({ type: 'setPermission', permission: v });
      };
    }
    document.getElementById('newRuleBtn').onclick = () => {
      ruleIsNew = true;
      ruleNameInput.value = '';
      ruleNameInput.disabled = false;
      rulePrioInput.value = '50';
      ruleTextInput.value = '';
      ruleTokCount.textContent = '0 est. tokens';
      ruleEditor.classList.add('open');
    };
    document.getElementById('cancelRuleBtn').onclick = () => {
      ruleEditor.classList.remove('open');
    };
    ruleTextInput.oninput = () => {
      const est = Math.ceil((ruleTextInput.value || '').length / 3.5);
      const warn = est > rulesBudgetLimit ? ' (over budget!)' : '';
      ruleTokCount.textContent = est + ' est. tokens' + warn;
    };
    document.getElementById('saveRuleBtn').onclick = () => {
      const name = ruleNameInput.value.trim();
      const text = ruleTextInput.value;
      const priority = parseInt(rulePrioInput.value || '50', 10) || 50;
      if (!name) return;
      rulesError.style.display = 'none';
      vscode.postMessage({ type: 'saveRule', isNew: ruleIsNew, name, text, priority, enabled: true });
      ruleEditor.classList.remove('open');
    };
    document.getElementById('cmdBtn').onclick = () => {
      showPage('cmdPanel');
      if (cmdPanel.classList.contains('open')) {
        vscode.postMessage({ type: 'listTools' });
        vscode.postMessage({ type: 'listMemory' });
      }
    };
    for (const btn of cmdPanel.querySelectorAll('[data-cmd]')) {
      btn.onclick = () => {
        showPage(null);
        vscode.postMessage({ type: 'runCmd', command: btn.dataset.cmd });
      };
    }
    document.getElementById('historyBtn').onclick = () => {
      showPage('historyPanel');
      if (historyPanel.classList.contains('open')) {
        historyList.textContent = 'Loading...';
        vscode.postMessage({ type: 'listSessions' });
      }
    };
    document.getElementById('saveKeyBtn').onclick = () => {
      const provider = document.getElementById('keyProvider').value;
      const secret = document.getElementById('keySecret').value.trim();
      if (!secret) return;
      vscode.postMessage({ type: 'saveKey', provider, secret });
      document.getElementById('keySecret').value = '';
    };
    document.getElementById('refreshModelsBtn').onclick = () => {
      vscode.postMessage({ type: 'refreshModels' });
    };
    document.getElementById('saveCtxBtn').onclick = () => {
      const val = parseInt(document.getElementById('ctxWinSelect').value || '8192', 10);
      vscode.postMessage({ type: 'setContextWindow', tokens: val });
    };
    function closeAllComposerMenus() {
      modeMenu.classList.remove('open');
      permMenu.classList.remove('open');
      modelMenu.classList.remove('open');
      modeBtn.setAttribute('aria-expanded', 'false');
      permBtn.setAttribute('aria-expanded', 'false');
      modelPickBtn.setAttribute('aria-expanded', 'false');
    }

    function wireMenuKeyboard(menuEl, btnEl) {
      menuEl.addEventListener('keydown', (e) => {
        const items = Array.from(menuEl.querySelectorAll('[role="menuitem"]'));
        if (items.length === 0) return;
        const curIdx = items.indexOf(document.activeElement);
        if (e.key === 'Escape') {
          e.preventDefault();
          closeAllComposerMenus();
          btnEl.focus();
        } else if (e.key === 'ArrowDown') {
          e.preventDefault();
          items[(curIdx + 1) % items.length].focus();
        } else if (e.key === 'ArrowUp') {
          e.preventDefault();
          items[(curIdx - 1 + items.length) % items.length].focus();
        }
      });
    }
    wireMenuKeyboard(modeMenu, modeBtn);
    wireMenuKeyboard(permMenu, permBtn);
    wireMenuKeyboard(modelMenu, modelPickBtn);

    function selectWorkMode(val, lbl) {
      currentWorkMode = val;
      modeLbl.textContent = lbl || val;
      modeBtn.title = 'Work mode: ' + (lbl || val);
      closeAllComposerMenus();
      vscode.postMessage({ type: 'setMode', mode: val });
    }

    function selectPermLevel(val) {
      if (val === 'full' && !fullPermConfirmed) {
        fullPermConfirmed = true;
      }
      currentPermLevel = val;
      const cap = val.charAt(0).toUpperCase() + val.slice(1);
      permLbl.textContent = cap;
      permBtn.title = 'Permission: ' + cap;
      permDot.className = 'perm-dot ' + val;
      closeAllComposerMenus();
      vscode.postMessage({ type: 'setPermission', permission: val });
    }

    function renderModeMenu() {
      modeMenu.innerHTML = '';
      const builtIns = [
        ['chat', 'Chat', 'Direct Q&A and single-turn edits'],
        ['plan', 'Plan', 'Creates a step-by-step to-do checklist'],
        ['research', 'Research', 'Searches web & workspace before answering']
      ];
      for (const [val, lbl, desc] of builtIns) {
        const b = document.createElement('button');
        b.type = 'button';
        b.className = 'up-item' + (currentWorkMode === val ? ' active' : '');
        b.setAttribute('role', 'menuitem');
        b.innerHTML = '<strong></strong><span class="up-item-desc"></span>';
        b.querySelector('strong').textContent = lbl;
        b.querySelector('.up-item-desc').textContent = desc;
        b.onclick = () => selectWorkMode(val, lbl);
        modeMenu.appendChild(b);
      }
      for (const cm of cachedModes) {
        const ci = customModeCloudInfo(cm);
        const b = document.createElement('button');
        b.type = 'button';
        b.className = 'up-item' + (currentWorkMode === cm.id ? ' active' : '');
        b.setAttribute('role', 'menuitem');
        const topRow = document.createElement('div');
        topRow.className = 'row';
        topRow.style.justifyContent = 'space-between';
        const st = document.createElement('strong');
        st.textContent = cm.label;
        topRow.appendChild(st);
        if (ci.isCloud) {
          const badge = document.createElement('span');
          badge.className = 'cloud-badge';
          badge.textContent = ci.missingKey ? 'cloud · needs API key' : 'cloud';
          if (ci.missingKey) badge.style.color = 'var(--vscode-editorWarning-foreground)';
          topRow.appendChild(badge);
        }
        const ds = document.createElement('span');
        ds.className = 'up-item-desc';
        ds.textContent = (cm.planner && cm.planner.model) + ' -> ' + (cm.worker && cm.worker.model);
        b.appendChild(topRow);
        b.appendChild(ds);
        b.onclick = () => {
          if (ci.missingKey) {
            closeAllComposerMenus();
            const warn = document.createElement('div');
            warn.className = 'notice';
            warn.textContent = cm.label + ' needs ' + ci.missingKey + ' API key. Add it in Settings before running.';
            log.appendChild(warn);
            scrollToBottomIfPinned(true);
            return;
          }
          selectWorkMode(cm.id, cm.label);
        };
        modeMenu.appendChild(b);
      }
    }

    function customModeCloudInfo(cm) {
      const localProvs = new Set(['', 'ollama', 'llama', 'llama_cpp', 'llama-server']);
      const roles = [cm && cm.planner, cm && cm.worker, cm && cm.reviewer, cm && cm.researcher];
      const cloudProvs = [];
      for (const r of roles) {
        const p = String((r && r.provider) || '').toLowerCase();
        if (p && !localProvs.has(p) && !cloudProvs.includes(p)) cloudProvs.push(p);
      }
      const missingKey = cloudProvs.find((p) => !isKeySet(p)) || '';
      return { isCloud: cloudProvs.length > 0, missingKey };
    }

    function renderPermMenu() {
      permMenu.innerHTML = '';
      const opts = [
        ['locked', 'Locked', 'Read-only: blocks all file writes and commands'],
        ['ask', 'Ask', 'Prompts before every write, command, or web call'],
        ['auto', 'Auto', 'Applies edits; review them in Pending Changes bar'],
        ['full', 'Full', 'Runs all edits & commands automatically (use with care)']
      ];
      for (const [val, lbl, desc] of opts) {
        const b = document.createElement('button');
        b.type = 'button';
        b.className = 'up-item' + (currentPermLevel === val ? ' active' : '');
        b.setAttribute('role', 'menuitem');
        const row = document.createElement('div');
        row.className = 'row';
        const dot = document.createElement('span');
        dot.className = 'perm-dot ' + val;
        const st = document.createElement('strong');
        st.textContent = lbl;
        row.appendChild(dot);
        row.appendChild(st);
        const ds = document.createElement('span');
        ds.className = 'up-item-desc';
        ds.textContent = desc;
        b.appendChild(row);
        b.appendChild(ds);
        b.onclick = () => {
          if (val === 'full' && !fullPermConfirmed) {
            ds.textContent = 'Click again to confirm Full permission';
            fullPermConfirmed = true;
            return;
          }
          selectPermLevel(val);
        };
        permMenu.appendChild(b);
      }
    }

    modeBtn.onclick = (e) => {
      e.stopPropagation();
      const willOpen = !modeMenu.classList.contains('open');
      closeAllComposerMenus();
      if (willOpen) {
        renderModeMenu();
        modeMenu.classList.add('open');
        modeBtn.setAttribute('aria-expanded', 'true');
      }
    };
    permBtn.onclick = (e) => {
      e.stopPropagation();
      const willOpen = !permMenu.classList.contains('open');
      closeAllComposerMenus();
      if (willOpen) {
        renderPermMenu();
        permMenu.classList.add('open');
        permBtn.setAttribute('aria-expanded', 'true');
      }
    };
    modelPickBtn.onclick = (e) => {
      e.stopPropagation();
      const willOpen = !modelMenu.classList.contains('open');
      closeAllComposerMenus();
      if (willOpen) {
        renderModelMenu();
        modelMenu.classList.add('open');
        modelPickBtn.setAttribute('aria-expanded', 'true');
        const si = modelMenu.querySelector('.model-search');
        if (si) si.focus();
      }
    };
    document.addEventListener('click', (e) => {
      if (!modeWrap.contains(e.target) && !permWrap.contains(e.target) && !modelWrap.contains(e.target)) {
        closeAllComposerMenus();
      }
    });

    function selectModel(provider, id) {
      currentModelKey = provider + ':' + id;
      modelPickBtn.textContent = id;
      modelPickBtn.title = currentModelKey;
      closeAllComposerMenus();
      vscode.postMessage({ type: 'setModel', provider, model: id });
    }

    function renderModelMenu() {
      modelMenu.innerHTML = '';
      const searchIn = document.createElement('input');
      searchIn.type = 'text';
      searchIn.className = 'model-search';
      searchIn.placeholder = 'Search models...';
      searchIn.value = modelSearchQuery;
      searchIn.onclick = (e) => e.stopPropagation();
      searchIn.oninput = () => {
        modelSearchQuery = searchIn.value.trim().toLowerCase();
        renderModelListOnly(listBox);
      };
      modelMenu.appendChild(searchIn);
      const listBox = document.createElement('div');
      listBox.style.cssText = 'display:flex;flex-direction:column;gap:2px;';
      modelMenu.appendChild(listBox);
      renderModelListOnly(listBox);
    }

    function renderModelListOnly(listBox) {
      listBox.innerHTML = '';
      const q = modelSearchQuery;
      const filtered = (cachedModels || []).filter((it) => !q || (it.id + ' ' + it.provider).toLowerCase().indexOf(q) >= 0);
      const groups = [
        ['Local', (it) => it.source === 'ollama' || it.source === 'llama.cpp' || it.provider === 'ollama' || it.provider === 'llama'],
        ['Cloud', (it) => it.provider === 'gemini' || it.provider === 'deepseek' || it.provider === 'openai']
      ];
      for (const [gTitle, pred] of groups) {
        const items = filtered.filter(pred);
        if (items.length === 0) continue;
        const hdr = document.createElement('div');
        hdr.className = 'rule-meta';
        hdr.style.cssText = 'padding:4px 6px 2px;font-weight:600;';
        hdr.textContent = gTitle;
        listBox.appendChild(hdr);
        for (const item of items) {
          const key = item.provider + ':' + item.id;
          const btn = document.createElement('button');
          btn.type = 'button';
          btn.setAttribute('role', 'menuitem');
          btn.className = 'model-opt' + (key === currentModelKey ? ' active' : '');
          btn.dataset.key = key;
          const top = document.createElement('div');
          top.className = 'model-opt-name';
          top.textContent = item.id;
          if (gTitle === 'Cloud') {
            const cb = document.createElement('span');
            cb.className = 'cloud-badge';
            cb.textContent = 'cloud';
            top.appendChild(cb);
          }
          btn.appendChild(top);
          const detSpan = document.createElement('span');
          detSpan.className = 'model-opt-detail';
          detSpan.textContent = item.provider + (item.detail ? ' · ' + item.detail : '');
          btn.appendChild(detSpan);
          btn.onclick = () => selectModel(item.provider, item.id);
          listBox.appendChild(btn);
        }
      }
      if (filtered.length === 0) {
        const emp = document.createElement('div');
        emp.className = 'rule-meta';
        emp.style.padding = '6px';
        emp.textContent = 'No matching models';
        listBox.appendChild(emp);
      }
    }

    window.addEventListener('message', (ev) => {
      const m = ev.data;
      if (m.type === 'status') {
        const connDot = document.getElementById('connDot');
        const txt = String(m.text || '');
        const ok = txt.indexOf('Connected') === 0;
        if (connDot) {
          connDot.title = txt;
          connDot.className = 'conn-dot' + (m.isError ? ' err' : (ok ? ' ok' : ''));
        }
        if (ok) {
          connState = 'connected';
          if (connTimeoutTimer) { clearTimeout(connTimeoutTimer); connTimeoutTimer = null; }
          splashSteps = { server: 'done', ollama: 'done', models: 'done', ready: 'done' };
          renderInitialSplash();
        } else if (m.isError) {
          connState = 'error';
          if (connTimeoutTimer) { clearTimeout(connTimeoutTimer); connTimeoutTimer = null; }
          renderInitialSplash('Connection error', txt);
        } else if (txt.indexOf('Ollama') >= 0) {
          splashSteps.server = 'done';
          splashSteps.ollama = 'active';
          renderInitialSplash();
        }
        statusLine.textContent = txt;
        statusLine.className = m.isError ? 'status-line err' : 'status-line';
        if (m.isError) setTaskRunning(false);
        if (ok) {
          vscode.postMessage({ type: 'setMode', mode: currentWorkMode });
          vscode.postMessage({ type: 'setPermission', permission: currentPermLevel });
        }
        return;
      }
      if (m.type === 'notice') {
        const empOrSplash = log.querySelector('.empty-box, .splash-box');
      if (empOrSplash) empOrSplash.remove();
      const div = document.createElement('div');
        div.className = 'notice';
        div.textContent = m.message;
        log.appendChild(div);
        return;
      }
      if (m.type === 'settingsState' && m.settings) {
        const s = m.settings;
        const ctxSel = document.getElementById('ctxWinSelect');
        if (ctxSel && s.context_window_tokens) ctxSel.value = String(s.context_window_tokens);
        const pSel = document.getElementById('settingsPermSelect');
        if (pSel && s.permission) pSel.value = String(s.permission);
        const integ = m.integrations || {};
        const sx = integ.searxng || {};
        const sxEl = document.getElementById('settingsSearchStatus');
        if (sxEl) {
          sxEl.textContent = 'SearXNG: ' + (sx.status || 'stopped') + ' (docker=' + Boolean(sx.docker_available) + ') · fallback: ddgs';
        }
        renderSettingsMcp(integ.mcp_servers || []);
        const attEl = document.getElementById('settingsAttInfo');
        const ocrEl = document.getElementById('settingsOcrInfo');
        const ocrBtn = document.getElementById('settingsOcrInstallBtn');
        const miss = integ.missing_extras || {};
        const ocrReady = !Array.isArray(miss.ocr) || miss.ocr.length === 0;
        if (attEl) {
          attEl.textContent = (m.attachmentsCount || 0) + ' stored (25 MB/file, 100 MB store)';
        }
        if (ocrEl) {
          ocrEl.textContent = 'OCR support: ' + (ocrReady ? 'installed' : 'not installed');
        }
        if (ocrBtn) {
          ocrBtn.style.display = ocrReady ? 'none' : '';
        }
        return;
      }
      if (m.type === 'searchControlResult') {
        const sxEl = document.getElementById('settingsSearchStatus');
        const sx = m.searxng || {};
        if (sxEl) {
          sxEl.textContent = 'SearXNG: ' + (sx.status || 'stopped') + (m.message ? ' — ' + m.message : '') + ' · fallback: ddgs';
        }
        return;
      }
      if (m.type === 'mcpControlResult') {
        renderSettingsMcp(m.mcp_servers || []);
        return;
      }
      if (m.type === 'attachmentsCleared') {
        const attEl = document.getElementById('settingsAttInfo');
        if (attEl) attEl.textContent = '0 stored (cleared ' + (m.cleared || 0) + ')';
        return;
      }
      if (m.type === 'keysStatus' && Array.isArray(m.keys)) {
        cachedKeys = m.keys;
        renderKeysStatus();
        refreshAllRoleDropdowns();
        return;
      }
      if (m.type === 'baselines' && Array.isArray(m.entries)) {
        renderPendingBar(m.entries);
        return;
      }
      if (m.type === 'activeModel' && m.provider && m.model) {
        currentModelKey = m.provider + ':' + m.model;
        modelPickBtn.textContent = m.model;
        modelPickBtn.title = currentModelKey;
        return;
      }
      if (m.type === 'models' && Array.isArray(m.models)) {
        cachedModels = m.models;
        refreshAllRoleDropdowns();
        const dl = document.getElementById('knownModelsList');
        if (dl) {
          dl.innerHTML = '';
          for (const mod of m.models) {
            const opt = document.createElement('option');
            opt.value = mod.id;
            dl.appendChild(opt);
          }
        }
      }
      if (m.type === 'tools' && Array.isArray(m.tools)) {
        const tl = document.getElementById('toolsList');
        const mg = document.getElementById('mcpGuide');
        const ms = document.getElementById('mcpSnippet');
        const cp = document.getElementById('copyMcpBtn');
        if (tl) {
          tl.innerHTML = '';
          for (const t of m.tools) {
            const row = document.createElement('div');
            row.className = 'rule-row';
            row.style.cssText = 'align-items:flex-start;gap:8px;';
            const left = document.createElement('strong');
            left.textContent = t.name + ' [' + (t.risk || 'read') + ']';
            const right = document.createElement('span');
            right.className = 'rule-meta';
            right.style.cssText = 'flex:1;text-align:right;white-space:normal;word-break:break-word;';
            right.textContent = t.description || '';
            row.appendChild(left);
            row.appendChild(right);
            tl.appendChild(row);
          }
          const integ = m.integrations || {};
          const sx = integ.searxng || {};
          const mcpList = Array.isArray(integ.mcp_servers) ? integ.mcp_servers : [];
          const searchRow = document.createElement('div');
          searchRow.className = 'rule-row';
          searchRow.style.cssText = 'white-space:normal;word-break:break-word;';
          searchRow.textContent = 'Search: SearXNG (' + (sx.status || 'stopped') + ', docker=' + Boolean(sx.docker_available) + ') · fallback: ddgs';
          tl.appendChild(searchRow);
          const mcpRow = document.createElement('div');
          mcpRow.className = 'rule-row';
          mcpRow.style.cssText = 'white-space:normal;word-break:break-word;';
          mcpRow.textContent = 'MCP Servers: ' + (mcpList.length ? mcpList.map((s) => s.name + ' (' + s.command + ')').join(', ') : 'None configured');
          tl.appendChild(mcpRow);
          const sumEl = document.getElementById('settingsSummary');
          if (sumEl) {
            const ctxSel = document.getElementById('ctxWinSelect');
            const ctxVal = ctxSel ? ctxSel.value : '8192';
            sumEl.textContent = 'Context: ' + ctxVal + ' tok · Search: ' + (sx.status === 'running' ? 'searxng' : 'ddgs') + ' · Attachments: enabled (25 MB) · MCP: ' + mcpList.length + ' server(s)';
          }
        }
        if (mg && ms && m.mcp_hint) {
          ms.textContent = m.mcp_hint;
          mg.style.display = 'flex';
          if (cp) {
            cp.onclick = () => {
              navigator.clipboard.writeText(m.mcp_hint);
              cp.textContent = 'Copied!';
              setTimeout(() => { cp.textContent = 'Copy MCP Config'; }, 1500);
            };
          }
        }
        return;
      }
      if (m.type === 'memory' && Array.isArray(m.entries)) {
        const ml = document.getElementById('memoryList');
        if (ml) {
          ml.innerHTML = '';
          if (m.entries.length === 0) {
            ml.textContent = 'No project memory facts saved.';
          } else {
            for (const entry of m.entries) {
              const row = document.createElement('div');
              row.className = 'rule-row';
              const txt = document.createElement('span');
              txt.className = 'rule-meta';
              txt.style.cssText = 'flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;';
              const tagsStr = Array.isArray(entry.tags) && entry.tags.length ? ' [' + entry.tags.join(', ') + ']' : '';
              const fileNote = entry.mentions_file ? ' (mentions file · may be stale)' : '';
              txt.textContent = (entry.text || '') + tagsStr + fileNote;
              txt.title = (entry.text || '') + fileNote;
              const del = document.createElement('button');
              del.type = 'button';
              del.className = 'btn btn-copy';
              del.textContent = 'Delete';
              del.onclick = () => {
                vscode.postMessage({ type: 'deleteMemory', id: entry.id });
              };
              row.appendChild(txt);
              row.appendChild(del);
              ml.appendChild(row);
            }
          }
        }
        return;
      }
      if (m.type === 'modes' && Array.isArray(m.modes)) {
        cachedModes = m.modes;
        if (modesList) {
          modesList.innerHTML = '';
          for (const cm of m.modes) {
            const row = document.createElement('div');
            row.className = 'rule-row';
            row.style.cssText = 'align-items:flex-start;gap:8px;cursor:pointer;';
            const info = document.createElement('div');
            info.style.cssText = 'flex:1;min-width:0;white-space:normal;word-break:break-word;';
            const isAct = cm.id === currentWorkMode;
            const costBadge = cm.has_cloud ? 'cloud (paid)' : 'local (free)';
            const planM = (cm.planner && cm.planner.model) || '';
            const workM = (cm.worker && cm.worker.model) || '';
            const searchB = cm.search_backend || 'none';
            info.textContent = cm.label + ' [' + costBadge + ']' + (isAct ? ' — Active' : '') + '\\nPlan: ' + planM + ', Build: ' + workM + ', Search: ' + searchB;
            info.style.whiteSpace = 'pre-line';
            row.onclick = (e) => {
              if (e.target && e.target.tagName === 'BUTTON') return;
              selectWorkMode(cm.id, cm.label);
              showPage(null);
            };
            const acts = document.createElement('div');
            acts.className = 'row';
            const useB = document.createElement('button');
            useB.className = isAct ? 'btn btn-always' : 'btn btn-yes';
            useB.style.padding = '2px 6px';
            useB.textContent = isAct ? 'Active' : 'Use';
            useB.onclick = () => {
              selectWorkMode(cm.id, cm.label);
              showPage(null);
            };
            acts.appendChild(useB);
            if (!cm.preset) {
              const delB = document.createElement('button');
              delB.className = 'btn btn-no';
              delB.style.padding = '2px 6px';
              delB.textContent = 'Del';
              delB.onclick = () => vscode.postMessage({ type: 'deleteMode', id: cm.id });
              acts.appendChild(delB);
            }
            row.appendChild(info);
            row.appendChild(acts);
            modesList.appendChild(row);
          }
        }
        renderModeMenu();
        return;
      }
      if (m.type === 'files') {
        if (m.error) {
          atMenu.classList.remove('open');
          return;
        }
        atMatches = Array.isArray(m.files) ? m.files : [];
        atIndex = 0;
        renderAtMenu();
        atMenu.classList.add('open');
        return;
      }
      if (m.type === 'rulesError') {
        rulesError.textContent = m.error || 'Rules error';
        rulesError.style.display = 'block';
        return;
      }
      if (m.type === 'ruleLoaded' && m.rule) {
        ruleIsNew = false;
        ruleNameInput.value = m.rule.name || '';
        ruleNameInput.disabled = true;
        rulePrioInput.value = String(m.rule.priority ?? 50);
        ruleTextInput.value = m.rule.text || '';
        const est = Math.ceil((ruleTextInput.value || '').length / 3.5);
        ruleTokCount.textContent = est + ' est. tokens';
        ruleEditor.classList.add('open');
        return;
      }
      if (m.type === 'skills' && Array.isArray(m.skills)) {
        if (skillsError) skillsError.style.display = 'none';
        pendingSkillOverwrite = false;
        if (skillEditor) skillEditor.classList.remove('open');
        const lastNote = document.getElementById('lastSkillsNote');
        if (lastNote) {
          if (lastUsedSkillsText) {
            lastNote.textContent = 'Used in last prompt: ' + lastUsedSkillsText;
            lastNote.style.display = 'block';
          } else {
            lastNote.style.display = 'none';
          }
        }
        if (skillsList) {
          skillsList.innerHTML = '';
          for (const sk of m.skills) {
            const row = document.createElement('div');
            row.className = 'rule-row';
            row.style.cssText = 'align-items:flex-start;gap:6px;';
            const left = document.createElement('label');
            left.style.cssText = 'display:flex;align-items:flex-start;gap:6px;flex:1;min-width:0;cursor:pointer;';
            const cb = document.createElement('input');
            cb.type = 'checkbox';
            cb.checked = sk.enabled !== false;
            cb.onchange = () => vscode.postMessage({ type: 'toggleSkill', name: sk.name, enabled: cb.checked });
            const info = document.createElement('div');
            info.style.cssText = 'white-space:normal;word-break:break-word;';
            const tok = sk.tier === 'full' ? (sk.full_tokens || 0) : (sk.compact_tokens || 0);
            info.textContent = sk.name + ' [' + sk.source + '] (' + tok + ' tok)' + (sk.description ? ' — ' + sk.description : '');
            left.appendChild(cb);
            left.appendChild(info);
            row.appendChild(left);
            if (sk.source === 'workspace') {
              const acts = document.createElement('div');
              acts.className = 'row';
              const ed = document.createElement('button');
              ed.className = 'btn btn-no';
              ed.style.padding = '2px 6px';
              ed.textContent = 'Edit';
              ed.onclick = () => {
                pendingSkillOverwrite = true;
                document.getElementById('skillNameInput').value = sk.name;
                document.getElementById('skillNameInput').disabled = true;
                document.getElementById('skillDescInput').value = sk.description || '';
                document.getElementById('skillTextInput').value = sk.instructions || '';
                document.getElementById('skillTokCount').textContent = (sk.full_tokens || 0) + ' est. tokens';
                if (skillEditor) skillEditor.classList.add('open');
              };
              const rm = document.createElement('button');
              rm.className = 'btn btn-no';
              rm.style.padding = '2px 6px';
              rm.textContent = 'Del';
              let armed = false;
              rm.onclick = () => {
                if (!armed) {
                  armed = true;
                  rm.textContent = 'Confirm?';
                  setTimeout(() => { armed = false; rm.textContent = 'Del'; }, 4000);
                  return;
                }
                vscode.postMessage({ type: 'deleteSkill', name: sk.name });
              };
              acts.appendChild(ed);
              acts.appendChild(rm);
              row.appendChild(acts);
            }
            skillsList.appendChild(row);
          }
        }
        return;
      }
      if (m.type === 'skillsError') {
        if (skillsError) {
          skillsError.textContent = m.error || 'Skill error';
          skillsError.style.display = 'block';
        }
        if (m.conflict) {
          pendingSkillOverwrite = true;
          const saveBtn = document.getElementById('saveSkillBtn');
          if (saveBtn) saveBtn.textContent = 'Overwrite';
        }
        return;
      }
      if (m.type === 'rules' && m.data) {
        const rows = Array.isArray(m.data.rules) ? m.data.rules : [];
        const appliedList = Array.isArray(m.data.rules_applied) ? m.data.rules_applied : [];
        rulesBudgetLimit = m.data.budget_tokens || 1500;
        rulesList.innerHTML = '';
        if (rows.length === 0 && appliedList.length === 0) {
          rulesList.textContent = 'No workspace rules yet.';
        } else {
          const seenNames = new Set();
          for (const r of rows) {
            seenNames.add(r.name);
            const row = document.createElement('div');
            row.className = 'rule-row';
            const left = document.createElement('label');
            left.style.cssText = 'display:flex;align-items:center;gap:6px;flex:1;min-width:0;cursor:pointer;';
            const cb = document.createElement('input');
            cb.type = 'checkbox';
            cb.checked = Boolean(r.enabled);
            cb.onchange = () => vscode.postMessage({ type: 'toggleRule', name: r.name, enabled: cb.checked });
            const info = document.createElement('span');
            info.style.cssText = 'white-space:normal;word-break:break-word;';
            info.textContent = r.name + ' (' + (r.tokens || 0) + ' tok, p' + (r.priority ?? 50) + ')';
            left.appendChild(cb);
            left.appendChild(info);
            const acts = document.createElement('div');
            acts.className = 'row';
            const ed = document.createElement('button');
            ed.className = 'btn btn-no';
            ed.style.padding = '2px 6px';
            ed.textContent = 'Edit';
            ed.onclick = () => vscode.postMessage({ type: 'getRule', name: r.name });
            const rm = document.createElement('button');
            rm.className = 'btn btn-no';
            rm.style.padding = '2px 6px';
            rm.textContent = 'Del';
            rm.onclick = () => vscode.postMessage({ type: 'deleteRule', name: r.name });
            acts.appendChild(ed);
            acts.appendChild(rm);
            row.appendChild(left);
            row.appendChild(acts);
            rulesList.appendChild(row);
          }
          for (const bName of appliedList) {
            if (!seenNames.has(bName)) {
              const brow = document.createElement('div');
              brow.className = 'rule-row';
              brow.textContent = bName + ' [built-in]';
              rulesList.appendChild(brow);
            }
          }
        }
        const appliedCount = appliedList.length;
        const totTok = m.data.total_tokens || 0;
        const barEl = document.getElementById('rulesBudgetBar');
        if (barEl) {
          const pctR = rulesBudgetLimit > 0 ? Math.min(100, Math.round((totTok / rulesBudgetLimit) * 100)) : 0;
          barEl.style.width = pctR + '%';
          barEl.style.background = pctR > 95 ? 'var(--vscode-errorForeground)' : 'var(--vscode-textLink-foreground)';
        }
        const leanWarn = document.getElementById('rulesLeanWarn');
        if (leanWarn) {
          const ctxSel = document.getElementById('ctxWinSelect');
          const win = parseInt((ctxSel && ctxSel.value) || '8192', 10);
          if (win <= 6144 && totTok > 614) {
            leanWarn.textContent = 'Warning: rules (' + totTok + ' tok) exceed lean-tier 6,144 budget (614 tok).';
            leanWarn.style.display = 'block';
          } else {
            leanWarn.style.display = 'none';
          }
        }
        rulesFooter.textContent = 'Applied: ' + appliedCount + ' · Workspace: ' + rows.length + ' (' + totTok + ' / ' + rulesBudgetLimit + ' tok)';
        return;
      }
      if (m.type === 'runs' && Array.isArray(m.runs)) {
        historyList.innerHTML = '';
        if (m.runs.length === 0) {
          historyList.textContent = 'No saved runs yet.';
          return;
        }
        for (const r of m.runs) {
          const btn = document.createElement('button');
          btn.type = 'button';
          btn.className = 'hist-item';
          const title = document.createElement('div');
          title.textContent = r.goal || r.id;
          const meta = document.createElement('div');
          meta.className = 'hist-meta';
          meta.textContent = r.id + ' · ' + (r.status || 'done');
          btn.appendChild(title);
          btn.appendChild(meta);
          btn.onclick = () => {
            showPage(null);
            if (r.has_report) vscode.postMessage({ type: 'loadRunReport', id: r.id });
          };
          historyList.appendChild(btn);
        }
        return;
      }
      if (m.type === 'runReport') {
        const wrap = document.createElement('div');
        wrap.className = 'ai-msg';
        renderMarkdownTo(wrap, m.report || '');
        log.appendChild(wrap);
        scrollToBottomIfPinned(true);
        return;
      }
      if (m.type === 'sessions' && Array.isArray(m.sessions)) {
        historyList.innerHTML = '';
        if (m.error) {
          historyList.textContent = 'History error: ' + m.error;
          return;
        }
        if (m.sessions.length === 0) {
          historyList.textContent = 'No saved sessions yet.';
          return;
        }
        for (const s of m.sessions) {
          const btn = document.createElement('button');
          btn.type = 'button';
          btn.className = 'hist-item';
          const title = document.createElement('div');
          title.style.cssText = 'white-space:normal;word-break:break-word;text-align:left;';
          title.textContent = s.preview || s.id;
          const meta = document.createElement('div');
          meta.className = 'hist-meta';
          meta.textContent = formatReadableDate(s.updated_at || s.id) + ' · ' + (s.message_count || 0) + ' msgs';
          btn.appendChild(title);
          btn.appendChild(meta);
          btn.onclick = () => {
            openedFromHistory = true;
            navStack.length = 0;
            showPage(null, { pushHistory: false });
            vscode.postMessage({ type: 'loadSession', id: s.id });
          };
          historyList.appendChild(btn);
        }
        return;
      }
      if (m.type === 'sessionSavedToast') {
        showSavedChatToast(m.previousSessionId || '');
        return;
      }
      if (m.type === 'sessionLoaded') {
        log.innerHTML = '';
        if (openedFromHistory) {
          const backBar = document.createElement('div');
          backBar.className = 'notice';
          backBar.style.cssText = 'display:flex;align-items:center;justify-content:space-between;';
          const bBtn = document.createElement('button');
          bBtn.type = 'button';
          bBtn.className = 'btn btn-copy';
          bBtn.textContent = '← Back to History';
          bBtn.onclick = () => goBack();
          backBar.appendChild(bBtn);
          log.appendChild(backBar);
        }
        if (Array.isArray(m.messages)) {
          for (const msg of m.messages) {
            const empOrSplash = log.querySelector('.empty-box, .splash-box');
      if (empOrSplash) empOrSplash.remove();
      const div = document.createElement('div');
            div.className = msg.role === 'user' ? 'user-msg' : 'ai-msg';
            div.textContent = msg.text || '';
            log.appendChild(div);
          }
        }
        log.scrollTop = log.scrollHeight;
        updateScrollBtn();
        return;
      }
      if (m.type === 'baselines' && Array.isArray(m.entries)) {
        renderPendingBar(m.entries);
        return;
      }
      if (m.type === 'activeModel' && m.provider && m.model) {
        currentModelKey = m.provider + ':' + m.model;
        modelPickBtn.textContent = m.model;
        modelPickBtn.title = currentModelKey;
        return;
      }
      if (m.type === 'models' && Array.isArray(m.models)) {
        if (m.models.length > 0 && currentModelKey) {
          const match = m.models.find((it) => (it.provider + ':' + it.id) === currentModelKey);
          if (match) {
            currentModelKey = match.provider + ':' + match.id;
            modelPickBtn.textContent = match.id;
            modelPickBtn.title = currentModelKey;
          }
        }
        return;
      }
      if (m.type === 'attachmentAttaching') {
        const tid = m.tempId || ('tmp-' + Date.now());
        if (!attachedIds.some((x) => x._tempId === tid || x.id === tid)) {
          attachedIds.push({
            id: tid,
            _tempId: tid,
            name: m.name || 'file',
            status: 'processing',
            stageText: 'Attaching ' + (m.name || 'file') + '...',
            _startedAt: Date.now(),
            _thumbUrl: m.previewDataUrl || '',
          });
          renderChips();
        }
        return;
      }
      if (m.type === 'attachmentUploaded' && m.attachment) {
        const a = m.attachment;
        a._startedAt = a._startedAt || Date.now();
        a.stageText = a.status === 'processing' ? (a.kind === 'image' ? 'Reading image (OCR)...' : 'Extracting text...') : '';
        const idx = attachedIds.findIndex((x) => (m.tempId && (x._tempId === m.tempId || x.id === m.tempId)) || x.id === a.id);
        if (idx >= 0) {
          const prev = attachedIds[idx];
          attachedIds[idx] = { ...prev, ...a, _thumbUrl: prev._thumbUrl || a._thumbUrl || '' };
        } else {
          attachedIds.push(a);
        }
        renderChips();
        return;
      }
      if (m.type === 'attachmentFailed') {
        if (m.tempId) {
          attachedIds = attachedIds.filter((x) => x._tempId !== m.tempId && x.id !== m.tempId);
          renderChips();
        }
        const div = document.createElement('div');
        div.className = 'notice';
        div.textContent = m.error || ('Attachment failed (' + (m.name || 'file') + ')');
        log.appendChild(div);
        return;
      }
      if (m.type !== 'serveEvent') return;
      if (taskRunning) {
        lastEventAt = Date.now();
      }
      if (m.event === 'baselines_updated' && m.data && Array.isArray(m.data.entries)) {
        renderPendingBar(m.data.entries);
        return;
      }
      if (m.event === 'plan_updated' && Array.isArray(m.data.steps)) {
        isPlanRun = true;
        lastPlanSteps = m.data.steps;
        renderPlanCard();
        if (activeStepIdx >= 0 && lastPlanSteps[activeStepIdx]) {
          const st = lastPlanSteps[activeStepIdx];
          if (st.is_overview || (st.text || '').toLowerCase().indexOf('final overview') === 0) {
            baseStageLabel = 'Final overview';
          } else {
            const actionCount = lastPlanSteps.filter((s) => !s.is_overview).length || lastPlanSteps.length;
            const stepNum = Math.min(activeStepIdx + 1, actionCount);
            baseStageLabel = 'Step ' + stepNum + '/' + actionCount + ' · ' + (st.text || 'Working');
          }
          updateBusyLabel();
        }
        scrollToBottomIfPinned(false);
        return;
      }
      if (m.event === 'context_notice' && m.data.message) {
        const msgStr = String(m.data.message);
        if (msgStr.indexOf('[skills] ') === 0) {
          lastUsedSkillsText = msgStr.slice('[skills] '.length);
        }
        if ((msgStr.indexOf('[plan] ') === 0 || msgStr.indexOf('[research] ') === 0) && (msgStr.indexOf('steps queued') >= 0 || msgStr.indexOf('Step ') >= 0)) {
          return;
        }
        const empOrSplash = log.querySelector('.empty-box, .splash-box');
      if (empOrSplash) empOrSplash.remove();
      const div = document.createElement('div');
        div.className = 'notice';
        div.textContent = m.data.message;
        log.appendChild(div);
      }
      if (m.event === 'attachment_needs_install' && m.data) {
        showInstallCard(m.data);
      }
      if (m.event === 'extras_install_result' && m.data) {
        const msgEl = document.getElementById('installMsg');
        const spin = document.getElementById('installSpin');
        const retryBtn = document.getElementById('installRetryBtn');
        const card = document.getElementById('installCard');
        if (spin) spin.style.display = 'none';
        if (m.data.ok) {
          if (msgEl) msgEl.textContent = 'Installed. Reading your image now...';
          if (m.data.attachment_id) {
            const item = attachedIds.find((x) => x.id === m.data.attachment_id);
            if (item) {
              item.status = 'processing';
              item.stageText = 'Reading image (OCR)...';
              item._startedAt = Date.now();
              renderChips();
            }
          }
          setTimeout(() => { if (card) card.style.display = 'none'; }, 2500);
        } else {
          if (msgEl) msgEl.textContent = m.data.message || 'Install failed.';
          if (retryBtn) retryBtn.style.display = '';
        }
      }
      if (m.event === 'attachment_progress' && m.data) {
        const a = attachedIds.find((x) => x.id === m.data.id);
        if (a) {
          a.status = 'processing';
          a._lastProgressAt = Date.now();
          a.stageText = m.data.stage || ('Processing ' + m.data.done + '/' + m.data.total);
          renderChips();
        }
      }
      if (m.event === 'attachment_ready' && m.data && m.data.attachment) {
        const a = m.data.attachment;
        const idx = attachedIds.findIndex((x) => x.id === a.id);
        if (idx >= 0) {
          const prev = attachedIds[idx];
          attachedIds[idx] = { ...prev, ...a, _thumbUrl: prev._thumbUrl || a._thumbUrl || '' };
          renderChips();
        }
        if (!attachedIds.some(isAttachmentProcessing)) {
          const n = document.getElementById('attProcessingNotice');
          if (n) n.remove();
        }
        if (a.no_text_image) {
          const div = document.createElement('div');
          div.className = 'notice';
          div.textContent = (a.name || 'Image') + ': no text found (image only). A vision model is not available, so the model will not see the picture itself.';
          log.appendChild(div);
        }
      }
      if (m.event === 'attachment_failed' && m.data) {
        const a = attachedIds.find((x) => x.id === m.data.id);
        if (a) {
          a.status = 'failed';
          a.error = m.data.error || 'Extraction failed.';
          renderChips();
        }
        const div = document.createElement('div');
        div.className = 'notice';
        div.textContent = 'Attachment failed (' + (m.data.name || 'file') + '): ' + (m.data.error || 'Extraction failed.');
        log.appendChild(div);
      }
      if (m.event === 'context_budget' && m.data) {
        const used = m.data.used_tokens || 0;
        const win = m.data.window_tokens || 8192;
        const pct = win > 0 ? Math.min(100, Math.round((used / win) * 100)) : 0;
        const ringColor = pct > 90
          ? 'var(--vscode-errorForeground)'
          : pct >= 70
          ? 'var(--vscode-editorWarning-foreground)'
          : 'var(--vscode-textLink-foreground)';
        const ringEl = document.getElementById('ctxRingFill');
        if (ringEl) {
          const circ = 43.98;
          ringEl.setAttribute('stroke-dashoffset', String(circ * (1 - pct / 100)));
          ringEl.setAttribute('stroke', ringColor);
        }
        const trimmed = Array.isArray(m.data.trimmed) ? m.data.trimmed : [];
        ctxMeter.title = pct + '% - ' + used.toLocaleString() + ' of ' + win.toLocaleString() + ' tokens';
        const bd = m.data.breakdown || {};
        const freeTok = Math.max(0, win - used - (bd.reserve || 0));
        const rows = [
          ['System', bd.system || 0],
          ['Rules', bd.rules || 0],
          ['Tools', bd.tools || 0],
          ['Memory', bd.memory || 0],
          ['Pinned', bd.pinned || 0],
          ['Skills', bd.skills || 0],
          ['Files', bd.files || 0],
          ['History', bd.history || 0],
          ['Reserve', bd.reserve || 0],
          ['Free', freeTok]
        ];
        ctxPopover.innerHTML = '<strong>Context (' + pct + '%)</strong>';
        for (const [lbl, val] of rows) {
          const r = document.createElement('div');
          r.className = 'ctx-bar-row';
          const wPct = win > 0 ? Math.min(100, Math.round((val / win) * 100)) : 0;
          r.innerHTML = '<span class="ctx-bar-lbl"></span><div class="ctx-bar-track"><div class="ctx-bar-fill"></div></div><span></span>';
          r.querySelector('.ctx-bar-lbl').textContent = lbl;
          r.querySelector('.ctx-bar-fill').style.width = wPct + '%';
          r.querySelectorAll('span')[1].textContent = String(val);
          ctxPopover.appendChild(r);
        }
        if (trimmed.length) {
          const tw = document.createElement('div');
          tw.className = 'rule-meta';
          tw.style.color = 'var(--vscode-editorWarning-foreground)';
          tw.textContent = 'Trimmed: ' + trimmed.map((t) => t.detail).join(', ');
          ctxPopover.appendChild(tw);
        }
        const cmpBtn = document.createElement('button');
        cmpBtn.type = 'button';
        cmpBtn.className = 'btn btn-no';
        cmpBtn.style.cssText = 'margin-top:6px;width:100%;padding:4px 8px;font-size:11px;';
        cmpBtn.textContent = 'Compact history';
        cmpBtn.onclick = () => {
          ctxPopover.classList.remove('open');
          vscode.postMessage({ type: 'runCmd', command: 'compact' });
        };
        ctxPopover.appendChild(cmpBtn);
        return;
      }
      if (m.event === 'file_changed' && m.data) {
        const card = document.createElement('div');
        card.className = 'diff-card';
        const hdr = document.createElement('div');
        hdr.innerHTML = '<strong></strong><span class="diff-counts"><span class="diff-add">+' + (m.data.added || 0) + '</span> <span class="diff-del">-' + (m.data.removed || 0) + '</span> (net)</span>';
        hdr.querySelector('strong').textContent = m.data.path || 'file';
        const pre = document.createElement('pre');
        const diffLines = String(m.data.diff_preview || '').slice(0, 800).split(/\\r?\\n/);
        for (const rawDl of diffLines) {
          const dl = rawDl.replace(/\\r$/, '');
          const sp = document.createElement('span');
          sp.textContent = dl;
          if (dl.startsWith('+') && !dl.startsWith('+++')) sp.className = 'diff-line-add';
          else if (dl.startsWith('-') && !dl.startsWith('---')) sp.className = 'diff-line-del';
          else sp.style.display = 'block';
          pre.appendChild(sp);
        }
        const acts = document.createElement('div');
        acts.className = 'perm-actions';
        const openBtn = document.createElement('button');
        openBtn.className = 'btn btn-no';
        openBtn.style.cssText = 'padding:2px 7px;font-size:11px;';
        openBtn.textContent = 'Open in editor';
        openBtn.onclick = () => vscode.postMessage({ type: 'openDiff', path: m.data.path || '' });
        acts.appendChild(openBtn);
        card.appendChild(hdr);
        card.appendChild(pre);
        card.appendChild(acts);
        log.appendChild(card);
        scrollToBottomIfPinned(false);
        return;
      }
      if (m.event === 'thinking_delta' && m.data && m.data.text) {
        setTaskRunning(true);
        if (!activeThinkingPre) {
          const det = document.createElement('details');
          det.className = 'thinking-box';
          det.innerHTML = '<summary>Thinking</summary><pre></pre>';
          activeThinkingPre = det.querySelector('pre');
          log.appendChild(det);
        }
        activeThinkingPre.textContent += m.data.text;
        scrollToBottomIfPinned(false);
        return;
      }
      if (m.event === 'provider_finished') {
        activeThinkingPre = null;
        return;
      }
      if (m.event === 'provider_started') {
        baseStageLabel = (m.data.label || 'Working') + ' · ' + (modelPickBtn.title || '');
        setTaskRunning(true);
      } else if (m.event === 'provider_heartbeat' && m.data) {
        const hbStage = String(m.data.stage || 'Working');
        const hbModel = String(m.data.model || modelPickBtn.title || '');
        const selModel = currentModelKey ? currentModelKey.split(':').slice(1).join(':') : '';
        const mismatchWarn = (hbModel && selModel && hbModel !== selModel && hbModel !== currentModelKey) ? ' (mismatch: UI=' + selModel + ')' : '';
        if (isPlanRun && activeStepIdx >= 0 && lastPlanSteps[activeStepIdx]) {
          baseStageLabel = 'Step ' + (activeStepIdx + 1) + '/' + lastPlanSteps.length + ' · ' + hbStage + (hbModel ? ' · ' + hbModel : '') + mismatchWarn;
        } else {
          baseStageLabel = hbStage + (hbModel ? ' · ' + hbModel : '') + mismatchWarn;
        }
        setTaskRunning(true);
      } else if (m.event === 'error' && m.data) {
        planActive = false;
        setTaskRunning(false);
        const box = document.createElement('div');
        box.className = 'perm';
        box.style.borderLeftColor = 'var(--vscode-errorForeground)';
        const title = document.createElement('strong');
        title.style.color = 'var(--vscode-errorForeground)';
        title.textContent = String(m.data.message || 'An error occurred.');
        box.appendChild(title);
        if (m.data.details) {
          const det = document.createElement('details');
          det.style.marginTop = '6px';
          det.innerHTML = '<summary>Details</summary><pre></pre>';
          det.querySelector('pre').textContent = String(m.data.details);
          box.appendChild(det);
        }
        const acts = document.createElement('div');
        acts.className = 'perm-actions';
        const retryErrBtn = document.createElement('button');
        retryErrBtn.className = 'btn btn-yes';
        retryErrBtn.textContent = 'Retry';
        retryErrBtn.onclick = () => {
          box.remove();
          setTaskRunning(true);
          vscode.postMessage({ type: 'retryTask' });
        };
        const switchBtn = document.createElement('button');
        switchBtn.className = 'btn btn-no';
        switchBtn.textContent = 'Switch model';
        switchBtn.onclick = () => {
          if (modelPickBtn) modelPickBtn.click();
        };
        acts.appendChild(retryErrBtn);
        acts.appendChild(switchBtn);
        box.appendChild(acts);
        log.appendChild(box);
        scrollToBottomIfPinned(false);
        return;
      } else if (m.event === 'tool_requested') {
        lastToolReq = m.data;
        toolStarts.set(m.data.name, Date.now());
        baseStageLabel = 'Running ' + (m.data.name || 'tool') + '...';
        setTaskRunning(true);
      } else if (m.event === 'permission_needed') {
        const box = document.createElement('div');
        box.className = 'perm';
        box.innerHTML = '<strong>Permission: ' + m.data.tool_name + '</strong><pre></pre><div class="perm-actions"></div>';
        box.querySelector('pre').textContent = m.data.preview || '';
        const acts = box.querySelector('.perm-actions');
        for (const [c, label, cls] of [
          ['y','Allow','btn-yes'],
          ['n','Deny','btn-no']
        ]) {
          const b = document.createElement('button');
          b.className = 'btn ' + cls;
          b.textContent = label;
          b.onclick = () => { vscode.postMessage({ type: 'permission', id: m.data.id, choice: c }); box.remove(); };
          acts.appendChild(b);
        }
        log.appendChild(box);
      } else if (m.event === 'tool_finished') {
        const tStart = toolStarts.get(m.data.name);
        const dur = tStart ? ((Date.now() - tStart) / 1000).toFixed(1) + 's' : '';
        const outText = String(m.data.output || '');
        const argsObj = (lastToolReq && lastToolReq.arguments) || {};
        if (m.data.repeated) {
          const repKey = isPlanRun && activeStepIdx >= 0 ? 'step_' + activeStepIdx : 'global';
          let repEl = log.querySelector('.rep-skip[data-key="' + repKey + '"]');
          if (!repEl) {
            repEl = document.createElement('div');
            repEl.className = 'notice rep-skip';
            repEl.setAttribute('data-key', repKey);
            repEl.setAttribute('data-count', '0');
            repEl.style.color = 'var(--vscode-descriptionForeground)';
            if (isPlanRun && activeStepIdx >= 0) {
              const arr = stepToolsMap.get(activeStepIdx) || [];
              arr.push(repEl);
              stepToolsMap.set(activeStepIdx, arr);
              renderPlanCard();
            } else {
              log.appendChild(repEl);
            }
          }
          const nRep = Number(repEl.getAttribute('data-count') || '0') + 1;
          repEl.setAttribute('data-count', String(nRep));
          repEl.textContent = nRep + (nRep === 1 ? ' repeated call skipped' : ' repeated calls skipped');
          return;
        }
        const det = buildToolRowEl(m.data.name, argsObj, Boolean(m.data.ok), outText, dur, m.data);
        if (isPlanRun && activeStepIdx >= 0) {
          const arr = stepToolsMap.get(activeStepIdx) || [];
          arr.push(det);
          stepToolsMap.set(activeStepIdx, arr);
          renderPlanCard();
        } else {
          log.appendChild(det);
        }
        if (isPlanRun) {
          planCopyParts.push('[' + m.data.name + ']\\n' + outText);
        }
        if (isPlanRun && activeStepIdx >= 0 && lastPlanSteps[activeStepIdx]) {
          baseStageLabel = 'Step ' + (activeStepIdx + 1) + '/' + lastPlanSteps.length + ' · ' + (lastPlanSteps[activeStepIdx].text || 'Working');
        } else {
          baseStageLabel = 'Working · ' + (modelPickBtn.title || '');
        }
        updateBusyLabel();
      } else if (m.event === 'auto_review_needed' && Array.isArray(m.data.files)) {
        const box = document.createElement('div');
        box.className = 'perm';
        const title = document.createElement('strong');
        title.textContent = 'Auto Review (' + m.data.files.length + ' file(s) changed)';
        const pre = document.createElement('pre');
        pre.textContent = m.data.files.join('\\n');
        const acts = document.createElement('div');
        acts.className = 'perm-actions';
        const keepBtn = document.createElement('button');
        keepBtn.className = 'btn btn-yes';
        keepBtn.textContent = 'Keep';
        keepBtn.onclick = () => { box.remove(); };
        const undoBtn = document.createElement('button');
        undoBtn.className = 'btn btn-no';
        undoBtn.textContent = 'Undo';
        undoBtn.onclick = () => {
          box.remove();
          vscode.postMessage({ type: 'runCmd', command: 'undo' });
        };
        acts.appendChild(keepBtn);
        acts.appendChild(undoBtn);
        box.appendChild(title);
        box.appendChild(pre);
        box.appendChild(acts);
        log.appendChild(box);
      } else if (m.event === 'task_finished') {
        if (m.data.reason === 'cancelled' && isPlanRun && m.data.text === 'Cancelled.') {
          return;
        }
        const outMsg = m.data.reason === 'cancelled' ? 'Stopped' : m.data.text;
        const lastStepDone = isPlanRun && lastPlanSteps.length > 0 && lastPlanSteps[lastPlanSteps.length - 1].status === 'done';
        if (m.data.reason === 'error' || m.data.reason === 'cancelled' || lastStepDone || !isPlanRun) {
          planActive = false;
        }
        if (!planActive) {
          setTaskRunning(false);
        }
        if (outMsg) {
          if (isPlanRun) {
            planCopyParts.push(outMsg);
          }
          if (!planActive) {
            const wrap = document.createElement('div');
            wrap.className = 'ai-msg';
            renderMarkdownTo(wrap, outMsg);
            log.appendChild(wrap);
            const copyText = isPlanRun && planCopyParts.length > 0
              ? planCopyParts.join('\\n\\n---\\n\\n')
              : m.data.text;
            const bar = document.createElement('div');
            bar.className = 'row';
            const copySvg = '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"><rect x="5.5" y="5.5" width="8" height="8" rx="1.2"/><path d="M3.5 10.5H3a1 1 0 0 1-1-1V3a1 1 0 0 1 1-1h6.5a1 1 0 0 1 1 1v.5"/></svg>';
            const checkSvg = '<svg viewBox="0 0 16 16" fill="none" stroke="#34d399" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="M3.5 8.5l3 3 6-6"/></svg>';
            const retrySvg = '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"><path d="M13 8a5 5 0 1 1-1.4-3.5"/><path d="M13 2.5v3h-3"/></svg>';
            const cp = document.createElement('button');
            cp.className = 'icon-act-btn';
            cp.title = isPlanRun ? 'Copy All' : 'Copy';
            cp.innerHTML = copySvg;
            cp.onclick = () => {
              navigator.clipboard.writeText(copyText);
              cp.innerHTML = checkSvg;
              setTimeout(() => { cp.innerHTML = copySvg; }, 1800);
            };
            const retryBtn = document.createElement('button');
            retryBtn.className = 'icon-act-btn';
            retryBtn.title = 'Retry';
            retryBtn.innerHTML = retrySvg;
            retryBtn.onclick = () => {
              if (taskRunning) return;
              setTaskRunning(true);
              vscode.postMessage({ type: 'retryTask' });
            };
            bar.appendChild(cp);
            bar.appendChild(retryBtn);
            log.appendChild(bar);
          }
        }
      }
      scrollToBottomIfPinned(false);
    });
    vscode.postMessage({ type: 'webviewReady' });
  </script>
</body>
</html>`;
  }
}
