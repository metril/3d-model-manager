import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { primaryActionKind } from "@/components/model-detail/explorer/primaryAction";
import { SplitButton } from "@/components/ui/split-button";
import type { FileOut } from "@/api/types";

const f = (format: string, kind: string, over: Partial<FileOut> = {}) =>
  ({ id: 1, rel_path: `x.${format}`, format, kind, verified_at: "2026-01-01T00:00:00Z", ...over }) as FileOut;
const gates = { canPrint: true, canSlice: true, canPrintSource: true };

describe("primaryActionKind", () => {
  it("leads with Print for sliced output, Slice for sources, Preview for docs", () => {
    expect(primaryActionKind(f("gcode_3mf", "sliced"), gates)).toBe("print");
    expect(primaryActionKind(f("stl", "mesh"), gates)).toBe("slice");
    expect(primaryActionKind(f("3mf", "mesh"), gates)).toBe("slice");
    expect(primaryActionKind(f("step", "cad"), gates)).toBe("slice");
    expect(primaryActionKind(f("pdf", "doc"), gates)).toBe("preview");
    expect(primaryActionKind(f("md", "doc"), gates)).toBe("preview");
  });

  it("leads a source with Print for someone who can't slice this model", () => {
    expect(primaryActionKind(f("stl", "mesh"), { ...gates, canSlice: false })).toBe("print");
  });

  it("has no lead action when the viewer can't do it or nothing fits", () => {
    expect(primaryActionKind(f("gcode_3mf", "sliced"), { ...gates, canPrint: false })).toBeNull();
    expect(primaryActionKind(f("stl", "mesh"), { ...gates, canSlice: false, canPrintSource: false })).toBeNull();
    expect(primaryActionKind(f("stl", "mesh", { verified_at: null }), gates)).toBeNull();
    expect(primaryActionKind(f("png", "image"), gates)).toBeNull();
  });
});

describe("SplitButton", () => {
  it("fires the primary action and opens the menu from the caret", async () => {
    const onPrimary = vi.fn();
    const onSelect = vi.fn();
    render(
      <SplitButton
        primaryLabel="Slice"
        onPrimary={onPrimary}
        menuAriaLabel="More ways"
        groups={[{ items: [{ id: "orca", label: "Open in OrcaSlicer", onSelect }] }]}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: "Slice" }));
    expect(onPrimary).toHaveBeenCalledTimes(1);
    fireEvent.pointerDown(screen.getByRole("button", { name: "More ways" }), { button: 0 });
    fireEvent.click(await screen.findByRole("menuitem", { name: "Open in OrcaSlicer" }));
    expect(onSelect).toHaveBeenCalledTimes(1);
  });

  it("degrades to just the menu with no primary, and to just the primary with no items", () => {
    const { rerender } = render(<SplitButton menuAriaLabel="More ways" groups={[{ items: [{ id: "a", label: "A" }] }]} />);
    expect(screen.getByRole("button", { name: "More ways" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Slice" })).not.toBeInTheDocument();
    rerender(<SplitButton primaryLabel="Slice" onPrimary={vi.fn()} menuAriaLabel="More ways" groups={[{ items: [{ id: "a", label: "A", hidden: true }] }]} />);
    expect(screen.getByRole("button", { name: "Slice" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "More ways" })).not.toBeInTheDocument();
  });
});
