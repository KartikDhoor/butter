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
      const modelsRes = await client.getModels();
      this.view?.webview.postMessage({ type: "models", models: modelsRes.models ?? [] });
    } catch {
      // Ignore initial model fetch errors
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
      if (msg.type === "sendTask" && typeof msg.prompt === "string") {
        await this.client.sendTask(msg.prompt);
      } else if (msg.type === "stopTask") {
        await this.client.stopTask();
      } else if (msg.type === "newSession") {
        await this.client.newSession();
      } else if (
        msg.type === "permission" &&
        typeof msg.id === "string" &&
        (msg.choice === "y" || msg.choice === "n" || msg.choice === "a" || msg.choice === "x")
      ) {
        await this.client.sendPermission(msg.id, msg.choice);
      } else if (msg.type === "setMode" && typeof msg.mode === "string") {
        await this.client.updateSettings({ mode: msg.mode });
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
        webviewView.webview.postMessage({
          type: "notice",
          message: `Switched to ${res.provider ?? msg.provider}:${res.model ?? msg.model}`,
        });
      } else if (msg.type === "saveKey" && typeof msg.provider === "string" && typeof msg.secret === "string") {
        const res = await this.client.saveKey(msg.provider, msg.secret);
        webviewView.webview.postMessage({ type: "notice", message: String(res.message ?? "Key saved.") });
      } else if (msg.type === "refreshModels") {
        const res = await this.client.getModels();
        webviewView.webview.postMessage({ type: "models", models: res.models ?? [] });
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
      } else if (msg.type === "runCmd" && typeof msg.command === "string") {
        try {
          await this.client.runCommand(msg.command);
        } catch (err) {
          webviewView.webview.postMessage({ type: "notice", message: `Command failed: ${String(err)}` });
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
  body {
    font-family: var(--vscode-font-family);
    font-size: 13px;
    padding: 0;
    margin: 0;
    height: 100vh;
    display: flex;
    flex-direction: column;
    overflow-x: hidden;
    color: var(--vscode-foreground);
    background: var(--vscode-sideBar-background);
  }
  .topbar {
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
  #settingsPanel, #historyPanel, #cmdPanel {
    display: none;
    padding: 10px;
    border-bottom: 1px solid var(--vscode-panel-border);
    background: var(--vscode-editorWidget-background);
    gap: 6px;
    flex-direction: column;
    max-height: 220px;
    overflow-y: auto;
  }
  #settingsPanel.open, #historyPanel.open, #cmdPanel.open { display: flex; }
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
  .plan-box {
    flex-shrink: 0;
    display: flex;
    padding: 8px 10px;
    border: 1px solid var(--vscode-panel-border);
    border-left: 3px solid #60a5fa;
    border-radius: 6px;
    background: var(--vscode-editorWidget-background);
    font-size: 12px;
    gap: 4px;
    flex-direction: column;
  }
  .plan-step { display: flex; gap: 6px; align-items: flex-start; line-height: 1.35; overflow-wrap: anywhere; }
  .plan-step.pending { color: var(--vscode-descriptionForeground); }
  .plan-step.active { color: #60a5fa; font-weight: 600; }
  .plan-step.done { color: #34d399; }
  .plan-step.failed { color: #f87171; }
  .row { display: flex; gap: 6px; align-items: center; }
  #log {
    flex: 1;
    overflow-y: auto;
    overflow-x: hidden;
    padding: 10px;
    display: flex;
    flex-direction: column;
    gap: 8px;
  }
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
    line-height: 1.45;
    white-space: pre-wrap;
    overflow-wrap: anywhere;
    word-break: break-word;
  }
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
    min-height: 44px;
    max-height: 120px;
    resize: none;
    border: none;
    outline: none;
    background: transparent;
    color: var(--vscode-input-foreground);
    font-family: inherit;
    font-size: 13px;
  }
  .controls { display: flex; align-items: center; gap: 4px; flex-wrap: nowrap; width: 100%; }
  .controls-left { display: flex; align-items: center; gap: 4px; flex: 1; min-width: 0; }
  select, input[type="password"] {
    background: var(--vscode-dropdown-background);
    color: var(--vscode-dropdown-foreground);
    border: 1px solid var(--vscode-dropdown-border, transparent);
    border-radius: 4px;
    padding: 3px 5px;
    font-size: 11px;
  }
  #workMode, #permLevel { flex-shrink: 0; }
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
    background: #2563eb;
    color: #fff;
    border: none;
    border-radius: 5px;
    padding: 4px 10px;
    cursor: pointer;
    font-weight: 600;
  }
</style>
</head>
<body>
  <div class="topbar">
    <div class="topbar-title"><span class="badge">B</span> Butter</div>
    <div style="display:flex;align-items:center;gap:2px;">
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
  <div id="statusLine" class="status-line">Starting Butter server...</div>
  <div id="cmdPanel">
    <strong>Commands</strong>
    <button class="hist-item" data-cmd="undo">Undo last edit <span class="hist-meta">/undo</span></button>
    <button class="hist-item" data-cmd="compact">Compact history <span class="hist-meta">/compact</span></button>
    <button class="hist-item" data-cmd="context">Context budget <span class="hist-meta">/context</span></button>
    <button class="hist-item" data-cmd="doctor">Diagnostics <span class="hist-meta">/doctor</span></button>
  </div>
  <div id="historyPanel">
    <strong>Chat History</strong>
    <div id="historyList">Loading...</div>
  </div>
  <div id="settingsPanel">
    <strong>Settings &amp; API Keys (saved once, no login)</strong>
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
  </div>
  <div id="log"></div>
  <div id="busyBar" style="display:none; padding: 0 10px 4px; font-size: 12px; color: #60a5fa;">
    Thinking... <button class="btn btn-stop" id="stopBtn">Stop</button>
  </div>
  <div class="input-wrap">
    <textarea id="prompt" placeholder="Ask Butter... (Enter to send, Shift+Enter newline)"></textarea>
    <div class="controls">
      <div class="controls-left">
        <select id="workMode" title="Work Mode">
          <option value="chat">Chat</option>
          <option value="plan">Plan</option>
          <option value="research">Research</option>
        </select>
        <select id="permLevel" title="Permission">
          <option value="ask">Ask</option>
          <option value="auto">Auto</option>
          <option value="full">Full</option>
          <option value="locked">Locked</option>
        </select>
        <div class="model-wrap" id="modelWrap">
          <button type="button" class="model-btn" id="modelPickBtn" title="Model">qwen2.5-coder:7b</button>
          <div class="model-menu" id="modelMenu"></div>
        </div>
      </div>
      <button class="send-btn" id="send">&crarr;</button>
    </div>
  </div>
  <script>
    const vscode = acquireVsCodeApi();
    const log = document.getElementById('log');
    const promptEl = document.getElementById('prompt');
    const busyBar = document.getElementById('busyBar');
    const settingsPanel = document.getElementById('settingsPanel');
    const historyPanel = document.getElementById('historyPanel');
    const historyList = document.getElementById('historyList');
    const cmdPanel = document.getElementById('cmdPanel');
    let activePlanBox = null;
    let planActive = false;
    let planCopyParts = [];
    let isPlanRun = false;
    const modelPickBtn = document.getElementById('modelPickBtn');
    const modelMenu = document.getElementById('modelMenu');
    const modelWrap = document.getElementById('modelWrap');
    const statusLine = document.getElementById('statusLine');
    let currentModelKey = 'ollama:qwen2.5-coder:7b';

    function sendPrompt() {
      const p = promptEl.value.trim();
      if (!p) return;
      planCopyParts = [];
      isPlanRun = false;
      activePlanBox = null;
      const div = document.createElement('div');
      div.className = 'user-msg';
      div.textContent = p;
      log.appendChild(div);
      log.scrollTop = log.scrollHeight;
      busyBar.style.display = 'block';
      vscode.postMessage({ type: 'sendTask', prompt: p });
      promptEl.value = '';
    }

    document.getElementById('send').onclick = sendPrompt;
    promptEl.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && !e.shiftKey) {
        e.preventDefault();
        sendPrompt();
      }
    });
    document.getElementById('stopBtn').onclick = () => {
      vscode.postMessage({ type: 'stopTask' });
      busyBar.style.display = 'none';
    };
    document.getElementById('newBtn').onclick = () => {
      log.innerHTML = '';
      activePlanBox = null;
      planActive = false;
      planCopyParts = [];
      isPlanRun = false;
      vscode.postMessage({ type: 'newSession' });
    };
    document.getElementById('settingsBtn').onclick = () => {
      historyPanel.classList.remove('open');
      cmdPanel.classList.remove('open');
      settingsPanel.classList.toggle('open');
    };
    document.getElementById('cmdBtn').onclick = () => {
      historyPanel.classList.remove('open');
      settingsPanel.classList.remove('open');
      cmdPanel.classList.toggle('open');
    };
    for (const btn of cmdPanel.querySelectorAll('[data-cmd]')) {
      btn.onclick = () => {
        cmdPanel.classList.remove('open');
        vscode.postMessage({ type: 'runCmd', command: btn.dataset.cmd });
      };
    }
    document.getElementById('historyBtn').onclick = () => {
      settingsPanel.classList.remove('open');
      cmdPanel.classList.remove('open');
      historyPanel.classList.toggle('open');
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
    document.getElementById('workMode').onchange = (e) => {
      vscode.postMessage({ type: 'setMode', mode: e.target.value });
    };
    document.getElementById('permLevel').onchange = (e) => {
      vscode.postMessage({ type: 'setPermission', permission: e.target.value });
    };
    modelPickBtn.onclick = (e) => {
      e.stopPropagation();
      modelMenu.classList.toggle('open');
    };
    document.addEventListener('click', (e) => {
      if (!modelWrap.contains(e.target)) {
        modelMenu.classList.remove('open');
      }
    });

    function selectModel(provider, id) {
      currentModelKey = provider + ':' + id;
      modelPickBtn.textContent = id + ' \u25BE';
      modelPickBtn.title = currentModelKey;
      modelMenu.classList.remove('open');
      for (const el of modelMenu.querySelectorAll('.model-opt')) {
        el.classList.toggle('active', el.dataset.key === currentModelKey);
      }
      vscode.postMessage({ type: 'setModel', provider, model: id });
    }

    window.addEventListener('message', (ev) => {
      const m = ev.data;
      if (m.type === 'status') {
        statusLine.textContent = m.text || '';
        statusLine.className = m.isError ? 'status-line err' : 'status-line';
        if (m.isError) busyBar.style.display = 'none';
        if ((m.text || '').indexOf('Connected') === 0) {
          vscode.postMessage({ type: 'setMode', mode: document.getElementById('workMode').value });
          vscode.postMessage({ type: 'setPermission', permission: document.getElementById('permLevel').value });
        }
        return;
      }
      if (m.type === 'notice') {
        const div = document.createElement('div');
        div.className = 'notice';
        div.textContent = m.message;
        log.appendChild(div);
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
          title.textContent = s.preview || s.id;
          const meta = document.createElement('div');
          meta.className = 'hist-meta';
          meta.textContent = (s.updated_at || s.id) + ' · ' + (s.message_count || 0) + ' msgs';
          btn.appendChild(title);
          btn.appendChild(meta);
          btn.onclick = () => {
            historyPanel.classList.remove('open');
            vscode.postMessage({ type: 'loadSession', id: s.id });
          };
          historyList.appendChild(btn);
        }
        return;
      }
      if (m.type === 'sessionLoaded') {
        log.innerHTML = '';
        if (Array.isArray(m.messages)) {
          for (const msg of m.messages) {
            const div = document.createElement('div');
            div.className = msg.role === 'user' ? 'user-msg' : 'ai-msg';
            div.textContent = msg.text || '';
            log.appendChild(div);
          }
        }
        log.scrollTop = log.scrollHeight;
        return;
      }
      if (m.type === 'models' && Array.isArray(m.models)) {
        modelMenu.innerHTML = '';
        for (const item of m.models) {
          const key = item.provider + ':' + item.id;
          const btn = document.createElement('button');
          btn.type = 'button';
          btn.className = 'model-opt' + (key === currentModelKey ? ' active' : '');
          btn.dataset.key = key;
          const nameSpan = document.createElement('span');
          nameSpan.className = 'model-opt-name';
          nameSpan.textContent = key;
          btn.appendChild(nameSpan);
          if (item.detail) {
            const detSpan = document.createElement('span');
            detSpan.className = 'model-opt-detail';
            detSpan.textContent = item.detail;
            btn.appendChild(detSpan);
          }
          btn.onclick = () => selectModel(item.provider, item.id);
          modelMenu.appendChild(btn);
        }
        if (m.models.length > 0) {
          const match = m.models.find((it) => (it.provider + ':' + it.id) === currentModelKey) || m.models[0];
          currentModelKey = match.provider + ':' + match.id;
          modelPickBtn.textContent = match.id + ' \u25BE';
          modelPickBtn.title = currentModelKey;
        }
        return;
      }
      if (m.type !== 'serveEvent') return;
      if (m.event === 'plan_updated' && Array.isArray(m.data.steps)) {
        isPlanRun = true;
        if (!activePlanBox) {
          activePlanBox = document.createElement('div');
          activePlanBox.className = 'plan-box';
          log.appendChild(activePlanBox);
        }
        activePlanBox.innerHTML = '<strong>Plan Tasks</strong>';
        let hasRemaining = false;
        for (const st of m.data.steps) {
          const row = document.createElement('div');
          row.className = 'plan-step ' + (st.status || 'pending');
          const icon = st.status === 'done'
            ? '[✓]'
            : st.status === 'active'
            ? '[→]'
            : st.status === 'failed'
            ? '[✗]'
            : '[ ]';
          if (st.status === 'active' || st.status === 'pending') hasRemaining = true;
          row.textContent = icon + ' ' + (st.text || '');
          activePlanBox.appendChild(row);
        }
        planActive = hasRemaining;
        log.scrollTop = log.scrollHeight;
        return;
      }
      if (m.event === 'context_notice' && m.data.message) {
        const div = document.createElement('div');
        div.className = 'notice';
        div.textContent = m.data.message;
        log.appendChild(div);
      } else if (m.event === 'provider_started') {
        busyBar.style.display = 'block';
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
        const det = document.createElement('details');
        det.innerHTML = '<summary></summary><pre></pre>';
        const outText = String(m.data.output || '');
        const firstLine = outText.split('\\n').find((l) => l.trim()) || '';
        const preview = firstLine.length > 55 ? firstLine.slice(0, 55) + '...' : firstLine;
        const title = m.data.name + (m.data.ok ? ' (ok)' : ' (failed)') + (preview ? ' — ' + preview : '');
        det.querySelector('summary').textContent = title;
        det.querySelector('summary').style.color = m.data.ok ? '#34d399' : '#f87171';
        det.querySelector('pre').textContent = outText || '(no output)';
        log.appendChild(det);
        if (isPlanRun) {
          planCopyParts.push('[' + title + ']\\n' + outText);
        }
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
        if (m.data.reason === 'error' || m.data.reason === 'cancelled') {
          planActive = false;
        }
        if (!planActive) {
          busyBar.style.display = 'none';
        }
        if (m.data.text) {
          if (isPlanRun) {
            planCopyParts.push(m.data.text);
          }
          if (!planActive) {
            const wrap = document.createElement('div');
            wrap.className = 'ai-msg';
            wrap.textContent = m.data.text;
            log.appendChild(wrap);
            const copyText = isPlanRun && planCopyParts.length > 0
              ? planCopyParts.join('\\n\\n---\\n\\n')
              : m.data.text;
            const cp = document.createElement('button');
            cp.className = 'btn btn-copy';
            cp.textContent = isPlanRun ? 'Copy All' : 'Copy';
            cp.onclick = () => {
              navigator.clipboard.writeText(copyText);
              cp.textContent = 'Copied!';
              setTimeout(() => { cp.textContent = isPlanRun ? 'Copy All' : 'Copy'; }, 2000);
            };
            log.appendChild(cp);
          }
        }
      }
      log.scrollTop = log.scrollHeight;
    });
  </script>
</body>
</html>`;
  }
}
