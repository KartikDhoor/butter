import * as vscode from "vscode";
import { ButterServeClient } from "./serveClient";

/**
 * Optional native VS Code language model picker registration (Session 9.11).
 * Safely no-ops on VS Code builds that do not expose `vscode.lm.registerLanguageModelChatProvider`.
 */
export function registerButterModelPicker(
  context: vscode.ExtensionContext,
  getClient: () => ButterServeClient | undefined
): void {
  const lmAny = (vscode as unknown as { lm?: Record<string, unknown> }).lm;
  const registerFn = lmAny?.registerLanguageModelChatProvider;
  if (typeof registerFn !== "function") {
    return;
  }
  const provider = {
    async provideLanguageModelChatInformation(): Promise<Array<Record<string, unknown>>> {
      const client = getClient();
      if (!client) {
        return [];
      }
      const res = await client.getModels();
      const models = Array.isArray(res.models) ? res.models : [];
      return models.map((m) => {
        const rec = m as Record<string, unknown>;
        const id = String(rec.id ?? "butter-local");
        return {
          id: `butter:${id}`,
          name: `Butter (${id})`,
          family: String(rec.provider ?? "ollama"),
          version: "1.0",
          maxInputTokens: 8192,
          maxOutputTokens: 2048,
        };
      });
    },
  };
  const disposable = (registerFn as (id: string, p: unknown) => vscode.Disposable)(
    "butter",
    provider
  );
  context.subscriptions.push(disposable);
}
