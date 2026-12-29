import * as vscode from "vscode";
import { ButterServeClient, ServeEvent } from "./serveClient";

export class ButterChatViewProvider implements vscode.WebviewViewProvider {
  public static readonly viewType = "butter.chatView";
  private view?: vscode.WebviewView;
  private client?: ButterServeClient;
  private unsubscribe?: () => void;

  setClient(client: ButterServeClient): void {
    this.unsubscribe?.();
    this.client = client;
    this.unsubscribe = client.subscribeEvents((ev: ServeEvent) => {
      this.view?.webview.postMessage({ type: "serveEvent", event: ev.event, data: ev.data });
    });
  }

  resolveWebviewView(webviewView: vscode.WebviewView): void {
    this.view = webviewView;
    webviewView.webview.options = { enableScripts: true };
    webviewView.webview.html = this.getHtml();

    webviewView.webview.onDidReceiveMessage(async (msg: Record<string, unknown>) => {
      if (!this.client) {
        webviewView.webview.postMessage({
          type: "error",
          message: "Butter backend is not connected yet. Run 'Butter: Start Server'.",
        });
        return;
      }
      if (msg.type === "sendTask" && typeof msg.prompt === "string") {
        await this.client.sendTask(msg.prompt);
      } else if (
        msg.type === "permission" &&
        typeof msg.id === "string" &&
        (msg.choice === "y" || msg.choice === "n" || msg.choice === "a" || msg.choice === "x")
      ) {
        await this.client.sendPermission(msg.id, msg.choice);
      } else if (msg.type === "setMode" && typeof msg.mode === "string") {
        await this.client.updateSettings({ mode: msg.mode });
      }
    });
  }

  private getHtml(): string {
    return `<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8" />
<style>
  body { font-family: var(--vscode-font-family); padding: 8px; color: var(--vscode-foreground); }
  .bar { display: flex; gap: 6px; margin-bottom: 8px; align-items: center; }
  #log { max-height: 70vh; overflow-y: auto; display: flex; flex-direction: column; gap: 6px; }
  details { border: 1px solid var(--vscode-panel-border); padding: 4px 8px; border-radius: 4px; }
  .perm { border: 1px solid var(--vscode-editorWarning-foreground); padding: 8px; border-radius: 4px; }
  pre { white-space: pre-wrap; margin: 4px 0; }
  .row { display: flex; gap: 4px; margin-top: 8px; }
  input { flex: 1; padding: 6px; }
  button { padding: 4px 8px; cursor: pointer; }
</style>
</head>
<body>
  <div class="bar">
    <strong>Butter</strong>
    <select id="mode">
      <option value="ask">Ask</option>
      <option value="plan">Plan</option>
      <option value="act">Act</option>
    </select>
  </div>
  <div id="log"></div>
  <div class="row">
    <input id="prompt" placeholder="Ask Butter..." />
    <button id="send">Send</button>
  </div>
  <script>
    const vscode = acquireVsCodeApi();
    const log = document.getElementById('log');
    const promptEl = document.getElementById('prompt');
    document.getElementById('send').onclick = () => {
      const p = promptEl.value.trim();
      if (!p) return;
      const div = document.createElement('div');
      div.textContent = 'You: ' + p;
      log.appendChild(div);
      vscode.postMessage({ type: 'sendTask', prompt: p });
      promptEl.value = '';
    };
    document.getElementById('mode').onchange = (e) => {
      vscode.postMessage({ type: 'setMode', mode: e.target.value });
    };
    window.addEventListener('message', (ev) => {
      const m = ev.data;
      if (m.type !== 'serveEvent') return;
      if (m.event === 'permission_needed') {
        const box = document.createElement('div');
        box.className = 'perm';
        box.innerHTML = '<strong>Permission: ' + m.data.tool_name + '</strong><pre></pre>';
        box.querySelector('pre').textContent = m.data.preview || '';
        for (const [c, label] of [['y','Allow Once'],['a','Always'],['n','Deny'],['x','Stop']]) {
          const b = document.createElement('button');
          b.textContent = label;
          b.onclick = () => { vscode.postMessage({ type: 'permission', id: m.data.id, choice: c }); box.remove(); };
          box.appendChild(b);
        }
        log.appendChild(box);
      } else if (m.event === 'tool_finished') {
        const det = document.createElement('details');
        det.innerHTML = '<summary></summary><pre></pre>';
        det.querySelector('summary').textContent = m.data.name + (m.data.ok ? ' (ok)' : ' (failed)');
        det.querySelector('pre').textContent = m.data.output || '';
        log.appendChild(det);
      } else if (m.event === 'task_finished' && m.data.text) {
        const div = document.createElement('div');
        div.textContent = 'Butter: ' + m.data.text;
        log.appendChild(div);
      }
    });
  </script>
</body>
</html>`;
  }
}
