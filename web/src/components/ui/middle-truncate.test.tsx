import { render, screen } from "@testing-library/react";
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

  it("grows the tail to keep a double extension", () => {
    expect(splitMiddle("a_very_long_model_name.gcode.3mf", 4).tail).toBe(".gcode.3mf");
  });

  it("does not treat a dotted stem as an extension", () => {
    const { tail } = splitMiddle("Benchy v1.2 high detail final", 12);
    expect(tail).toBe("detail final");
  });

  it("does not split short text", () => {
    expect(splitMiddle("a.stl", 12)).toEqual({ head: "a.stl", tail: "" });
  });
});

describe("MiddleTruncate", () => {
  it("renders head and tail, with title and an sr-only copy of the full text", () => {
    const text = "part_v3_final_PLA_long_name.3mf";
    const { container } = render(<MiddleTruncate text={text} className="font-mono" />);
    const outer = container.firstElementChild as HTMLElement;
    expect(outer).toHaveAttribute("title", text);
    expect(outer).not.toHaveAttribute("aria-label");
    expect(screen.getByText(text)).toHaveClass("sr-only");
    expect(outer).toHaveClass("font-mono");
    expect(outer.children).toHaveLength(3);
    expect(outer.lastElementChild?.textContent?.endsWith(".3mf")).toBe(true);
  });

  it("renders a single span for short text and honors a custom title", () => {
    const { container } = render(<MiddleTruncate text="a.stl" title="dir/a.stl" />);
    const outer = container.firstElementChild as HTMLElement;
    expect(outer.children).toHaveLength(1);
    expect(outer).toHaveAttribute("title", "dir/a.stl");
  });
});
