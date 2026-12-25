import assert from "node:assert/strict";
import { describe, it } from "node:test";
import {
  BUTTER_TERMINAL_NAME,
  buildButterCommand,
  openButterTerminal,
  quoteArg,
} from "../butterTerminal";

interface MockTerminal {
  name: string;
  shown: boolean;
  sent: string[];
  show: (preserveFocus?: boolean) => void;
  sendText: (text: string, addNewLine?: boolean) => void;
}

function makeMockVscode(initialTerminals: MockTerminal[] = []) {
  const terminals = [...initialTerminals];
  return {
    terminals,
    api: {
      window: {
        terminals,
        createTerminal(name: string): MockTerminal {
          const term: MockTerminal = {
            name,
            shown: false,
            sent: [],
            show() {
              this.shown = true;
            },
            sendText(text: string) {
              this.sent.push(text);
            },
          };
          terminals.push(term);
          return term;
        },
      },
    },
  };
}

describe("Butter VS Code extension skeleton", () => {
  it("builds butter command with optional workspace quoting", () => {
    assert.equal(buildButterCommand(), "butter");
    assert.equal(buildButterCommand("   "), "butter");
    assert.equal(buildButterCommand("D:\\butter"), "butter --workspace D:\\butter");
    assert.equal(
      buildButterCommand("D:\\my repo\\butter"),
      'butter --workspace "D:\\my repo\\butter"'
    );
    assert.equal(quoteArg("plain"), "plain");
  });

  it("creates a Butter terminal and sends butter command", () => {
    const mock = makeMockVscode();
    const term = openButterTerminal(mock.api as never, "D:\\butter-sandbox") as unknown as MockTerminal;
    assert.equal(term.name, BUTTER_TERMINAL_NAME);
    assert.equal(term.shown, true);
    assert.deepEqual(term.sent, ["butter --workspace D:\\butter-sandbox"]);
  });

  it("reuses existing Butter terminal without re-sending startup command", () => {
    const existing: MockTerminal = {
      name: BUTTER_TERMINAL_NAME,
      shown: false,
      sent: [],
      show() {
        this.shown = true;
      },
      sendText(text: string) {
        this.sent.push(text);
      },
    };
    const mock = makeMockVscode([existing]);
    const term = openButterTerminal(mock.api as never, "D:\\butter") as unknown as MockTerminal;
    assert.equal(term, existing);
    assert.equal(existing.shown, true);
    assert.deepEqual(existing.sent, []);
  });
});
