import { render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { createElement } from "react";
import type { MessageRecord } from "../../src/shared/contracts";

const parsed = vi.hoisted(() => [] as string[]);
vi.mock("react-markdown", async (importOriginal) => {
  const actual = await importOriginal<typeof import("react-markdown")>();
  return { ...actual, default: (props: { children: string }) => {
    parsed.push(props.children);
    return createElement(actual.default, props);
  } };
});
import Transcript from "../../src/renderer/features/chat/Transcript";

it("does not reparse earlier Markdown answers when the active answer grows", () => {
  const old: MessageRecord = { id: 1, role: "assistant", content: "**Earlier answer**", model: null, created_at: "2026-09-04" };
  const live: MessageRecord = { id: 2, role: "assistant", content: "Current", model: null, created_at: "2026-09-04" };
  const { rerender } = render(<Transcript state="generating" messages={[old, live]} />);
  const earlier = screen.getByText("Earlier answer");
  rerender(<Transcript state="generating" messages={[old, { ...live, content: "Current output" }]} />);
  expect(screen.getByText("Earlier answer")).toBe(earlier);
  expect(parsed.filter((content) => content === "**Earlier answer**")).toHaveLength(1);
  expect(screen.getByText("Current output")).toBeInTheDocument();
});
