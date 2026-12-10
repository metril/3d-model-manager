import { render } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { MiddleTruncate } from "@/components/ui/middle-truncate";
import { splitMiddle } from "@/lib/split-middle";

describe("splitMiddle", () => {
  it("keeps the last N chars as tail without losing characters", () => {
    const text = "part_v3_final_PLA_long_name.stl";
    const { head, tail } = splitMiddle(text, 12);
    expect(head + tail).toBe(text);
    expect(tail).toBe(text.slice(-12));
  });

  it("grows the tail to keep a long extension", () => {
    expect(splitMiddle("a_very_long_model_name.something_long", 4).tail).toBe(".something_long");
  });

  it("does not split short text", () => {
    expect(splitMiddle("a.stl", 12)).toEqual({ head: "a.stl", tail: "" });
  });
});

describe("MiddleTruncate", () => {
  it("renders head and tail, with title and aria-label of the full text", () => {
    const text = "part_v3_final_PLA_long_name.3mf";
    const { container } = render(<MiddleTruncate text={text} className="font-mono" />);
    const outer = container.firstElementChild as HTMLElement;
    expect(outer).toHaveAttribute("title", text);
    expect(outer).toHaveAttribute("aria-label", text);
    expect(outer).toHaveClass("font-mono");
    expect(outer.textContent).toBe(text);
    expect(outer.children).toHaveLength(2);
    expect(outer.lastElementChild?.textContent?.endsWith(".3mf")).toBe(true);
  });

  it("renders a single span for short text and honors a custom title", () => {
    const { container } = render(<MiddleTruncate text="a.stl" title="dir/a.stl" />);
    const outer = container.firstElementChild as HTMLElement;
    expect(outer.children).toHaveLength(1);
    expect(outer).toHaveAttribute("title", "dir/a.stl");
  });
});
