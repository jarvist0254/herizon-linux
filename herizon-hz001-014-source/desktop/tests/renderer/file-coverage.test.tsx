import { fireEvent, render, screen, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import FileCoverage from "../../src/renderer/features/goals/FileCoverage";
import type { LocalIntelligenceApi } from "../../src/shared/contracts";

describe("Recorded file coverage", () => {
  it("shows an unreadable file and its reason without claiming it was read or hashed", async () => {
    window.localIntelligence = { goals: { entries: vi.fn().mockResolvedValue({
      entries: [{ path: "denied.txt", kind: "file", status: "unreadable", bytes: 0,
        reason: "PermissionError: access denied", sha256: null }], offset: 0, limit: 100
    }) } } as unknown as LocalIntelligenceApi;
    render(<FileCoverage goalId="goal-denied" />);
    fireEvent.click(screen.getByRole("button", { name: "File coverage" }));
    const cell = await screen.findByRole("cell", { name: "denied.txt" });
    const row = cell.closest("tr")!;
    expect(within(row).getByRole("cell", { name: "unreadable" })).toBeInTheDocument();
    expect(within(row).getByRole("cell", { name: "PermissionError: access denied" })).toBeInTheDocument();
    expect(cell).not.toHaveAttribute("title");
    expect(within(row).queryByText("Text read and hashed")).not.toBeInTheDocument();
  });

  it("retains recorded entries on refresh failure and recovers updated coverage on retry", async () => {
    const entry = { path: "denied.txt", kind: "file", status: "unreadable", bytes: 0, reason: "Permission denied", sha256: null };
    window.localIntelligence = { goals: { entries: vi.fn()
      .mockResolvedValueOnce({ entries: [entry], offset: 0, limit: 100 })
      .mockRejectedValueOnce(new Error("Coverage unavailable"))
      .mockResolvedValue({ entries: [{ ...entry, status: "read", reason: null, sha256: "a".repeat(64) }], offset: 0, limit: 100 })
    } } as unknown as LocalIntelligenceApi;
    render(<FileCoverage goalId="goal-denied" />);
    fireEvent.click(screen.getByRole("button", { name: "File coverage" }));
    await screen.findByRole("cell", { name: "unreadable" });
    fireEvent.click(screen.getByRole("button", { name: "Refresh coverage" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Coverage unavailable");
    expect(screen.getByRole("cell", { name: "unreadable" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Refresh coverage" }));
    await screen.findByRole("cell", { name: "Text read and hashed" });
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(screen.getAllByRole("cell", { name: "denied.txt" })).toHaveLength(1);
  });
});
