import { act, fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import type { Assembly } from "@/api/assemblies";
import { AssemblyControls } from "@/components/viewer/assembly/AssemblyControls";
import { AssemblyPartsTree } from "@/components/viewer/assembly/AssemblyPartsTree";
import { assembly, component } from "@/components/viewer/assembly/fixtures.test-util";
import { useAssemblyView, type AssemblyViewState } from "@/components/viewer/assembly/useAssemblyView";

let state: AssemblyViewState;
const report = (next: AssemblyViewState) => {
  state = next;
};

function Harness({ doc }: { doc: Assembly }) {
  const view = useAssemblyView(doc, [])!;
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
