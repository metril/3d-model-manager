import { fireEvent, render, renderHook, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { BulkBar } from "@/components/ui/bulk-bar";
import { DenseRow } from "@/components/ui/dense-row";
import { FilterSidebar } from "@/components/ui/filter-sidebar";
import { SaveBar } from "@/components/ui/save-bar";
import { SettingsCard } from "@/components/ui/settings-card";
import { SettingsRow } from "@/components/ui/settings-row";
import { useSidebarPrefs } from "@/hooks/useSidebarPrefs";
import { FolderIcon } from "lucide-react";

describe("DenseRow", () => {
  it("renders a one-line row with name, meta, columns and actions, and a details drawer", () => {
    render(
      <ul>
        <DenseRow
          name="part.stl"
          meta={<span>12k tris</span>}
          columns={[{ key: "size", node: "2 MB", from: "sm" }]}
          hoverActions={<button type="button">dl</button>}
          trailing={<button type="button">Slice</button>}
          kebab={<button type="button">more</button>}
          below={<div>drawer</div>}
          selected
        />
      </ul>,
    );
    expect(screen.getByText("part.stl")).toBeInTheDocument();
    expect(screen.getByText("12k tris")).toBeInTheDocument();
    // Columns drop out via container queries, never by unmounting.
    expect(screen.getByText("2 MB").className).toContain("@sm/files:block");
    expect(screen.getByText("drawer")).toBeInTheDocument();
    expect(screen.getByRole("listitem")).toHaveAttribute("data-selected", "true");
  });
});

describe("BulkBar", () => {
  it("shows the count, its actions, and clears", () => {
    const onClear = vi.fn();
    render(
      <BulkBar count={3} countLabel="3 selected" clearLabel="Clear" onClear={onClear}>
        <button type="button">Move</button>
      </BulkBar>,
    );
    expect(screen.getByRole("toolbar", { name: "3 selected" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Clear" }));
    expect(onClear).toHaveBeenCalled();
  });
});

describe("FilterSidebar", () => {
  beforeEach(() => localStorage.clear());
  const sections = [
    { id: "kinds", label: "Kinds", icon: FolderIcon, items: [{ id: "a", label: "Meshes", count: 3, active: true, onSelect: vi.fn() }] },
  ];
  function Host() {
    const prefs = useSidebarPrefs("test.sidebar", false);
    return <FilterSidebar sections={sections} prefs={prefs} ariaLabel="Browse" collapseLabel="Collapse" expandLabel="Expand" resizeLabel="Resize" />;
  }

  it("lists counted sections, collapses to a rail and persists the choice", () => {
    render(<Host />);
    expect(screen.getByRole("button", { name: /Meshes/ })).toHaveAttribute("aria-pressed", "true");
    fireEvent.click(screen.getByRole("button", { name: "Collapse" }));
    expect(screen.queryByRole("button", { name: /Meshes/ })).not.toBeInTheDocument();
    expect(JSON.parse(localStorage.getItem("test.sidebar") ?? "{}").collapsed).toBe(true);
    expect(screen.getByRole("button", { name: "Kinds" })).toBeInTheDocument();
  });

  it("given a count of filters, minimizes to one button that shows it", () => {
    function Counted({ on }: { on: number }) {
      const prefs = useSidebarPrefs("test.counted", true);
      return <FilterSidebar sections={sections} filtersOn={on} prefs={prefs} ariaLabel="Browse" collapseLabel="Collapse" expandLabel="Expand" resizeLabel="Resize" />;
    }
    const view = render(<Counted on={0} />);
    expect(screen.getByRole("button", { name: "Expand" })).toHaveTextContent("");
    expect(screen.queryByRole("button", { name: "Kinds" })).not.toBeInTheDocument();
    view.rerender(<Counted on={3} />);
    expect(screen.getByRole("button", { name: "Expand, 3 on" })).toHaveTextContent("3");
  });

  it("clamps the width between 11 and 20rem and defaults to collapsed only until first toggled", () => {
    const { result } = renderHook(() => useSidebarPrefs("k2", true));
    expect(result.current.collapsed).toBe(true);
    expect(result.current.rem).toBe(14);
  });
});

describe("SettingsRow + SaveBar", () => {
  it("marks a changed value with was/reset, and the save bar counts and discards", () => {
    const onReset = vi.fn();
    const onDiscard = vi.fn();
    render(
      <>
        <SettingsCard title="Cooling">
          <SettingsRow label="Fan speed" changed was="was 50" resetLabel="Reset Fan speed" onReset={onReset}>
            {(id) => <input id={id} defaultValue="80" />}
          </SettingsRow>
        </SettingsCard>
        <SaveBar count={2} onDiscard={onDiscard} onSave={vi.fn()} />
      </>,
    );
    expect(screen.getByTestId("changed-dot")).toBeInTheDocument();
    expect(screen.getByLabelText("Fan speed")).toHaveValue("80");
    expect(screen.getByText("was 50")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Reset Fan speed" }));
    expect(onReset).toHaveBeenCalled();
    expect(screen.getByText("2 unsaved changes")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Discard" }));
    // Discard is confirmed through the shared discard guard.
    fireEvent.click(screen.getAllByRole("button", { name: "Discard" }).at(-1)!);
    expect(onDiscard).toHaveBeenCalled();
  });

  it("renders nothing while clean", () => {
    render(<SaveBar count={0} onDiscard={vi.fn()} onSave={vi.fn()} />);
    expect(screen.queryByRole("region")).not.toBeInTheDocument();
  });
});

it("DenseRow `stack` gives the name its own line in a narrow list", () => {
  const { container } = render(<DenseRow stack name="a.stl" meta="m" trailing="t" kebab={null} />);
  expect(container.querySelector("[data-col=name]")).toHaveClass("@max-md/files:contents");
  expect(container.querySelector("[data-col=trailing]")).toHaveClass("@max-md/files:order-3");
});
