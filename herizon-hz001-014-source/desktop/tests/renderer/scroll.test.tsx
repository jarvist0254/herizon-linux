import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it } from "vitest";
import { useFollowOutput } from "../../src/renderer/features/chat/useFollowOutput";

function Harness({ revision }: { revision: string }) {
  const { ref, onScroll, following, jumpToLatest } = useFollowOutput(revision);
  return <><main ref={ref} onScroll={onScroll}>{revision}</main>{!following && <button onClick={jumpToLatest}>Latest</button>}</>;
}

it("follows output at the bottom but preserves position while reading earlier text", () => {
  const { rerender } = render(<Harness revision="A" />);
  const scroller = screen.getByRole("main");
  Object.defineProperty(scroller, "scrollHeight", { configurable: true, value: 1000 });
  Object.defineProperty(scroller, "clientHeight", { configurable: true, value: 400 });
  scroller.scrollTop = 100;
  fireEvent.scroll(scroller);
  rerender(<Harness revision="AB" />);
  expect(scroller.scrollTop).toBe(100);
  fireEvent.click(screen.getByRole("button", { name: "Latest" }));
  expect(scroller.scrollTop).toBe(1000);
  Object.defineProperty(scroller, "scrollHeight", { configurable: true, value: 1200 });
  rerender(<Harness revision="ABC" />);
  expect(scroller.scrollTop).toBe(1200);
});
