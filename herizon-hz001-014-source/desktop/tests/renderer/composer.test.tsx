import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import Composer from "../../src/renderer/features/composer/Composer";
import type { CatalogEntry, LocalIntelligenceApi } from "../../src/shared/contracts";

const model = (vision: "available" | "unavailable" | "unknown" = "unavailable") => ({
  number: 1, group: "family_models", route: "ollama:test", display_name: "Test", available: true,
  loaded: true, reason: null, modalities: { vision }, capabilities: ["completion", "attachments"]
}) as CatalogEntry;

describe("Composer", () => {
  beforeEach(() => { sessionStorage.clear(); });

  it("sends exact non-empty text with Enter, keeps Shift+Enter multiline, and disables empty send", async () => {
    const onSend = vi.fn().mockResolvedValue(true);
    render(<Composer conversationId="c1" selectedModel={model()} busy={false} onSend={onSend} />);
    const input = screen.getByRole("textbox", { name: /message/i });
    expect(screen.getByRole("button", { name: /^send$/i })).toBeDisabled();
    fireEvent.change(input, { target: { value: "line one" } });
    fireEvent.keyDown(input, { key: "Enter", shiftKey: true });
    expect(onSend).not.toHaveBeenCalled();
    fireEvent.change(input, { target: { value: "  line one\nline two  " } });
    fireEvent.keyDown(input, { key: "Enter" });
    await waitFor(() => expect(onSend).toHaveBeenCalledWith("  line one\nline two  ", []));
    expect(input).toHaveValue("");
  });

  it("restores separate drafts per conversation", () => {
    const { rerender } = render(<Composer conversationId="first" selectedModel={model()} busy={false} onSend={vi.fn()} />);
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "first draft" } });
    rerender(<Composer conversationId="second" selectedModel={model()} busy={false} onSend={vi.fn()} />);
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "second draft" } });
    rerender(<Composer conversationId="first" selectedModel={model()} busy={false} onSend={vi.fn()} />);
    expect(screen.getByRole("textbox")).toHaveValue("first draft");
  });

  it("uploads native selections, renders safe chips, and removes durable drafts", async () => {
    const pick = vi.fn().mockResolvedValue([{ ok: true, attachment: { id: "a", name: "notes.md",
      mimeType: "text/markdown", size: 5, kind: "text", status: "ready", extractionStatus: "extracted" } }]);
    const remove = vi.fn().mockResolvedValue({ deleted: "a" });
    window.localIntelligence = { attachments: { pick, upload: vi.fn(), remove } } as unknown as LocalIntelligenceApi;
    render(<Composer conversationId="c1" selectedModel={model()} busy={false} onSend={vi.fn()} />);
    fireEvent.click(screen.getByRole("button", { name: /attach files/i }));
    expect(await screen.findByText("notes.md")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /remove notes.md/i }));
    await waitFor(() => expect(remove).toHaveBeenCalledWith("a"));
    expect(screen.queryByText("notes.md")).not.toBeInTheDocument();
  });

  it("retains an image and explains when the selected route lacks vision evidence", async () => {
    const upload = vi.fn();
    window.localIntelligence = { attachments: { pick: vi.fn(), upload, remove: vi.fn() } } as unknown as LocalIntelligenceApi;
    render(<Composer conversationId="c1" selectedModel={model("unknown")} busy={false} onSend={vi.fn()} />);
    const image = new File([new Uint8Array([1, 2, 3])], "photo.png", { type: "image/png" });
    fireEvent.drop(screen.getByTestId("composer-dropzone"), { dataTransfer: { files: [image] } });
    expect(await screen.findByText(/does not have verified vision support/i)).toBeInTheDocument();
    expect(upload).not.toHaveBeenCalled();
  });

  it("removes a native-picked image when the selected route lacks verified vision", async () => {
    const pick = vi.fn().mockResolvedValue([{ ok: true, attachment: { id: "image-draft", name: "photo.png",
      mimeType: "image/png", size: 3, kind: "image", status: "ready", extractionStatus: "not_applicable" } }]);
    const remove = vi.fn().mockResolvedValue({ deleted: "image-draft" });
    window.localIntelligence = { attachments: { pick, upload: vi.fn(), remove } } as unknown as LocalIntelligenceApi;
    render(<Composer conversationId="c1" selectedModel={model("unknown")} busy={false} onSend={vi.fn()} />);
    fireEvent.click(screen.getByRole("button", { name: /attach files/i }));
    expect(await screen.findByText(/does not have verified vision support/i)).toBeInTheDocument();
    await waitFor(() => expect(remove).toHaveBeenCalledWith("image-draft"));
    expect(screen.queryByText("photo.png")).not.toBeInTheDocument();
  });

  it("allows text attachments only when the catalog explicitly grants attachments", async () => {
    const pick = vi.fn().mockResolvedValue([{ ok: true, attachment: { id: "text-draft", name: "notes.md",
      mimeType: "text/markdown", size: 3, kind: "text", status: "ready", extractionStatus: "extracted" } }]);
    window.localIntelligence = { attachments: { pick, upload: vi.fn(), remove: vi.fn() } } as unknown as LocalIntelligenceApi;
    const recipe = { ...model(), group: "primary", route: "ollama:still-direct", capabilities: ["completion"] };
    render(<Composer conversationId="c1" selectedModel={recipe} busy={false} onSend={vi.fn()} />);
    fireEvent.click(screen.getByRole("button", { name: /attach files/i }));
    expect(await screen.findByText(/does not support attachments/i)).toBeInTheDocument();
    expect(pick).not.toHaveBeenCalled();
  });
});
