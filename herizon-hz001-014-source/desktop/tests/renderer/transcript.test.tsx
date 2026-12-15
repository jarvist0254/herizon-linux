import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import Transcript from "../../src/renderer/features/chat/Transcript";
import type { LocalIntelligenceApi, MessageRecord } from "../../src/shared/contracts";

const message = (id: number, role: "user" | "assistant", content: string, extra: Partial<MessageRecord> = {}): MessageRecord => ({
  id, role, content, model: null, created_at: "2026-09-03T10:00:00Z", ...extra
});

describe("Transcript", () => {
  it("resolves recorded weight tags against the catalog instead of displaying technical identifiers", () => {
    render(<Transcript messages={[message(1, "assistant", "Answer", { model: "direct::local-weights-42" })]} state="ready"
      catalog={[{ number: 6, route: "farm/current:qwen38-q2-16k", display_name: "Qwen 3.8", tag: "local-weights-42", available: true }] as any} />);
    expect(screen.getByText("Qwen 3.8 27B")).toBeInTheDocument();
    expect(screen.queryByText("direct::local-weights-42")).not.toBeInTheDocument();
  });
  it("colors Herizon Lead, Reviewer, and Scout labels to match the avatars", () => {
    render(<Transcript messages={[message(1, "assistant", "Herizon Lead: Plan.\n\nHerizon Reviewer: Check.\n\nHerizon Scout: Found it.")]} state="ready" />);
    expect(screen.getByTestId("speaker-lead")).toHaveClass("speaker-lead");
    expect(screen.getByTestId("speaker-review")).toHaveClass("speaker-review");
    expect(screen.getByTestId("speaker-scout")).toHaveClass("speaker-scout");
  });
  it("distinguishes model loading from loading conversation history", () => {
    render(<Transcript messages={[message(1, "user", "Hello")]} state={"model-loading" as any} />);
    expect(screen.getByText("Loading model")).toBeInTheDocument();
    expect(screen.queryByText("Loading conversation")).not.toBeInTheDocument();
  });
  it("omits redundant user headings and resolves technical routes to friendly model names", () => {
    render(<Transcript messages={[message(1, "user", "My question"), message(2, "assistant", "Answer", {
      model: "farm/current:qwen38-q2-16k"
    })]} state="ready" />);
    expect(screen.queryByText("You")).not.toBeInTheDocument();
    expect(screen.getByText("Qwen 3.8 27B")).toBeInTheDocument();
    expect(screen.queryByText("farm/current:qwen38-q2-16k")).not.toBeInTheDocument();
  });
  beforeEach(() => {
    window.localIntelligence = {
      openExternal: vi.fn().mockResolvedValue(true),
      clipboard: { writeText: vi.fn().mockResolvedValue(true) }
    } as unknown as LocalIntelligenceApi;
  });

  it("renders markdown as React nodes, blocks hostile HTML, and delegates approved links", async () => {
    const hostile = message(1, "assistant", [
      "# Grounded answer", "", "- first", "- second", "",
      "[GitHub source](https://github.com/example/project)", "",
      "<script>window.pwned = true</script>", "", "```ts", "const safe = true;", "```"
    ].join("\n"), { model: "qwen3.5:27b-actual" });
    render(<Transcript messages={[hostile]} state="ready" />);

    expect(screen.getByRole("heading", { name: /grounded answer/i })).toBeInTheDocument();
    expect(screen.getAllByRole("listitem")).toHaveLength(2);
    expect(document.querySelector("script")).toBeNull();
    expect(screen.queryByText(/window\.pwned/)).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /open github source/i }));
    expect(window.localIntelligence.openExternal).toHaveBeenCalledWith("https://github.com/example/project");
    expect(screen.getByText("qwen3.5:27b-actual")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /copy code/i }));
    await waitFor(() => expect(window.localIntelligence.clipboard.writeText).toHaveBeenCalledWith(expect.stringContaining("const safe")));
  });

  it("offers revision actions, safe source markers, and alternative switching", () => {
    const onEditResend = vi.fn();
    const onRegenerate = vi.fn();
    const messages = [
      message(1, "user", "Original question"),
      message(2, "assistant", "First answer", {
        model: "actual-model",
        sources: [{ label: "local file", kind: "retrieval", id: "local-source" }],
        alternatives: [{ id: "other", content: "Alternative answer", model: "second-actual-model" }]
      })
    ];
    render(<Transcript messages={messages} state="ready" onEditResend={onEditResend} onRegenerate={onRegenerate} />);

    fireEvent.click(screen.getByRole("button", { name: /edit and resend/i }));
    fireEvent.click(screen.getByRole("button", { name: /regenerate/i }));
    expect(onEditResend).toHaveBeenCalledWith(messages[0]);
    expect(onRegenerate).toHaveBeenCalledWith(messages[1]);
    expect(screen.getByText("local file")).toHaveAttribute("title", "Local source; path is not opened automatically");
    fireEvent.change(screen.getByRole("combobox", { name: /answer alternative/i }), { target: { value: "other" } });
    expect(screen.getByText("Alternative answer")).toBeInTheDocument();
    expect(screen.getByText("second-actual-model", { selector: ".message-header > strong" })).toBeInTheDocument();
  });

  it.each([
    ["loading", "Loading conversation"], ["error", "Conversation unavailable"],
    ["partial", "Partial response"], ["cancelled", "Generation cancelled"]
  ] as const)("shows an explicit %s transcript state", (state, label) => {
    render(<Transcript messages={[]} state={state} />);
    expect(screen.getByText(label)).toBeInTheDocument();
  });

  it("labels a generation failure without relabeling a conversation fetch error", () => {
    render(<Transcript messages={[]} state="generation-error" />);
    expect(screen.getByText("Generation failed")).toBeInTheDocument();
    expect(screen.queryByText("Conversation unavailable")).not.toBeInTheDocument();
  });

  it("shows 'Copied!' on copy button click for code block and message actions", async () => {
    const msg = message(1, "assistant", "Here is code:\n```js\nconsole.log('hi');\n```");
    render(<Transcript messages={[msg]} state="ready" />);

    const copyBtns = screen.getAllByRole("button", { name: /copy/i });
    expect(copyBtns).toHaveLength(2);
    const codeCopy = copyBtns[0];
    if (!codeCopy) throw new Error("code copy action was not rendered");

    fireEvent.click(codeCopy);
    expect(codeCopy).toHaveTextContent("Copied!");
    expect(window.localIntelligence.clipboard.writeText).toHaveBeenCalled();
  });
});
