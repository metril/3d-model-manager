import { act, fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import type { Assembly, PickColor } from "@/api/assemblies";
import type { FileOut } from "@/api/types";
import { AssemblyControls } from "@/components/viewer/assembly/AssemblyControls";
import { AssemblyPartsTree } from "@/components/viewer/assembly/AssemblyPartsTree";
import { assembly, component } from "@/components/viewer/assembly/fixtures.test-util";
import { useAssemblyView, type AssemblyViewState } from "@/components/viewer/assembly/useAssemblyView";

let state: AssemblyViewState;
const report = (next: AssemblyViewState) => {
  state = next;
};

const FILES: FileOut[] = [];

function Harness({ doc, onPick }: { doc: Assembly; onPick?: PickColor }) {
  const view = useAssemblyView(doc, FILES, undefined, "", undefined, onPick)!;
  report(view);
  return (
    <>
      <AssemblyControls state={view} />
      <AssemblyPartsTree state={view} />
    </>
  );
}

const slider = () => screen.queryByRole("slider", { name: "Explode" });

describe("AssemblyControls", () => {
  it("shows no slider, picker or steps for a document without moves", () => {
    render(<Harness doc={assembly({ views: [] })} />);
    expect(screen.queryByTestId("assembly-controls")).toBeNull();
  });

  it("names a single view and offers no picker", () => {
    render(<Harness doc={assembly({ views: [{ id: "v", name: "Exploded", moves: [{ component: "lid", direction: [0, 0, 1], distance: 1 }] }] })} />);
    expect(screen.getByText("Exploded")).toBeTruthy();
    expect(screen.queryByRole("combobox")).toBeNull();
    expect(screen.queryByRole("button", { name: "Next step" })).toBeNull();
    expect(slider()).toBeTruthy();
  });

  it("steps through, setting the slider to 100 %", () => {
    render(<Harness doc={assembly()} />);
    fireEvent.click(screen.getByRole("button", { name: "Next step" }));
    expect(state.step).toBe(1);
    expect(state.explode).toBe(1);
    expect(state.parts.map((p) => p.visible)).toEqual([true, false]);
    expect(screen.getByText("Step 1 / 2")).toBeTruthy();
    expect(state.windowParams()).toEqual({ asm: "1", av: "build", st: "1", ex: "1.00" });
    fireEvent.click(screen.getByRole("button", { name: "All" }));
    expect(state.parts.map((p) => p.visible)).toEqual([true, true]);
  });

  it("hides, isolates and shows all", () => {
    render(<Harness doc={assembly()} />);
    fireEvent.click(screen.getByRole("button", { name: "Hide Body" }));
    expect(state.parts.map((p) => p.visible)).toEqual([false, true]);
    fireEvent.click(screen.getByRole("button", { name: "Isolate base" }));
    expect(state.parts.map((p) => p.visible)).toEqual([true, false]);
    fireEvent.click(screen.getByRole("button", { name: "Show all" }));
    expect(state.parts.map((p) => p.visible)).toEqual([true, true]);
  });

  it("lists missing and changed parts with a badge and one line", () => {
    const doc = assembly({
      components: [component("base", { status: "missing", blob_hash: null }), component("lid", { status: "changed" })],
    });
    render(<Harness doc={doc} />);
    expect(screen.getByRole("status").textContent).toBe("1 missing · 1 changed");
    expect(screen.getByText("Missing")).toBeTruthy();
    expect(state.parts).toHaveLength(1);
  });

  it("marks parts whose file fails to load", () => {
    render(<Harness doc={assembly()} />);
    const url = state.scene.instances[0].url;
    act(() => state.scene.onFail(url));
    expect(screen.getByRole("status").textContent).toBe("2 failed");
  });
});

describe("part colours in the list", () => {
  const saved = () => assembly({ components: [component("base", { color: "#112233" }), component("lid")] });

  it("shows a plain dot, no control, to those who may not pick", () => {
    render(<Harness doc={saved()} />);
    expect(screen.queryByLabelText("Color for base")).toBeNull();
    expect(screen.queryByRole("button", { name: "Reset color for base" })).toBeNull();
    expect(state.colors.get("base")).toBe("#112233");
  });

  it("picks, and resets a saved colour", () => {
    const pick = vi.fn();
    render(<Harness doc={saved()} onPick={pick} />);
    fireEvent.change(screen.getByLabelText("Color for lid"), { target: { value: "#ff0000" } });
    fireEvent.click(screen.getByRole("button", { name: "Reset color for base" }));
    expect(pick.mock.calls).toEqual([["lid", "#ff0000"], ["base", null]]);
  });

  it("keeps the parts where they are when only a colour changes", () => {
    const doc = saved();
    const view = render(<Harness doc={doc} />);
    const before = state.scene.instances;
    view.rerender(<Harness doc={{ ...doc, components: doc.components.map((c) => ({ ...c, color: "#000000" })) }} />);
    expect(state.scene.instances).toBe(before);
    expect(state.colors.get("lid")).toBe("#000000");
  });
});
