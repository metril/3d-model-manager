import { fireEvent, render, screen } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterAll, beforeAll, describe, expect, it, vi } from "vitest";

import { FilamentPresetField } from "@/components/inventory/FilamentPresetField";

const { userMock } = vi.hoisted(() => ({ userMock: vi.fn() }));
vi.mock("@/api/orcaslicer", () => ({ useOrcaUserFilaments: () => userMock() }));
vi.mock("@/components/ui/popover", () => ({
  Popover: ({ children }: { children?: ReactNode }) => <div>{children}</div>,
  PopoverTrigger: ({ children }: { children?: ReactNode }) => <>{children}</>,
  PopoverContent: ({ children }: { children?: ReactNode }) => <div>{children}</div>,
}));

// cmdk needs ResizeObserver and scrollIntoView, which jsdom lacks.
beforeAll(() => {
  vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
  Element.prototype.scrollIntoView = vi.fn();
});
afterAll(() => vi.unstubAllGlobals());

describe("FilamentPresetField", () => {
  it("lists the user's OrcaSlicer presets above the generic ones and picks their id", () => {
    userMock.mockReturnValue({
      data: [{ name: "My Silk", filament_id: "P123", filament_type: "PLA", colour: null, nozzle_min: null, nozzle_max: null }],
    });
    const onChange = vi.fn();
    render(<FilamentPresetField value="" onChange={onChange} />);
    const mine = screen.getByText("My Silk");
    expect(mine.compareDocumentPosition(screen.getByText("Generic PLA")) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    fireEvent.click(mine);
    expect(onChange).toHaveBeenCalledWith("P123", "My Silk");
  });

  it("shows only generic presets when the slicer is offline", () => {
    userMock.mockReturnValue({ data: undefined });
    render(<FilamentPresetField value="" onChange={vi.fn()} />);
    expect(screen.queryByText("My Silk")).toBeNull();
    expect(screen.getByText("Generic PLA")).toBeTruthy();
  });
});
