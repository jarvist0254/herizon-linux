import { expect, it } from "vitest";
import { parseWorkIntent } from "../../src/renderer/features/goals/workIntent";

it("uses the selected project for a clear project scan imperative", () => {
  expect(parseWorkIntent("scan the complete project")).toEqual({ objective: "scan the complete project", kind: "scan" });
});
it("requires a scope for an ambiguous filesystem scan instead of assuming the current project", () => {
  expect(parseWorkIntent("scan the entire filesystem")).toEqual({ objective: "scan the entire filesystem", kind: "scan", root: "", requireScope: true });
});
it("preserves a quoted absolute scan scope", () => {
  expect(parseWorkIntent('scan "E:\\Example project"')).toEqual({ objective: 'scan "E:\\Example project"', kind: "scan", root: "E:\\Example project" });
});
it("keeps a set-goal objective intact", () => {
  expect(parseWorkIntent("set a goal: review the project for errors")).toEqual({ objective: "review the project for errors", kind: "goal" });
});
it.each(['Can you scan the complete project?', 'Explain "scan the complete project"', 'What does set a goal mean?'])('does not execute a question or quoted mention: %s', (text) => {
  expect(parseWorkIntent(text)).toBeNull();
});
