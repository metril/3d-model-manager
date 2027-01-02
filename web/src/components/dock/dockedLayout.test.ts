import type { DockviewApi, SerializedDockview } from "dockview-react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { forgetDockedLayout, trackDockedLayout, withGaps } from "./dockedLayout";

type Node = { type: "leaf" | "branch"; size: number; visible?: boolean; data: unknown };
const leaf = (id: string, views: string[], size: number, extra: Partial<Node> = {}): Node => ({
  type: "leaf",
  size,
  data: { id, views, activeView: views[0] },
  ...extra,
});
const branch = (data: Node[], size: number): Node => ({ type: "branch", data, size });

function layout(root: Node, popouts?: { ref: string; views: string[] }[]): SerializedDockview {
  return {
    grid: { root, width: 1006, height: 600, orientation: "HORIZONTAL" },
    panels: Object.fromEntries(["a", "b", "c"].map((id) => [id, { id }])),
    ...(popouts
      ? { popoutGroups: popouts.map((p, i) => ({ data: { id: `p${i}`, views: p.views }, gridReferenceGroup: p.ref })) }
      : {}),
  } as unknown as SerializedDockview;
}

// Rendered sizes, as dockview reports them: 6px gaps left out.
const docked = () => layout(branch([leaf("1", ["a"], 600), branch([leaf("2", ["b"], 297), leaf("3", ["c"], 297)], 400)], 600));
// "a" popped out: hidden placeholder, grown neighbour.
const out = (rightSize = 1006) =>
  layout(
    branch([leaf("1", [], 603, { visible: false }), branch([leaf("2", ["b"], 297), leaf("3", ["c"], 297)], rightSize)], 600),
    [{ ref: "1", views: ["a"] }],
  );

function setup(mounted = () => true) {
  let json = docked();
  let listener = () => {};
  const active: Record<string, string> = {};
  const api = {
    toJSON: () => JSON.parse(JSON.stringify(json)) as SerializedDockview,
    fromJSON: vi.fn((next: SerializedDockview) => {
      json = next;
    }),
    onDidLayoutChange: (fn: () => void) => {
      listener = fn;
      return { dispose: () => {} };
    },
    element: document.createElement("div"),
    get groups() {
      return [{ element: this.element }, ...Object.values(active).map((id) => ({ activePanel: { id }, element: this.element }))];
    },
    get activePanel() {
      return active.focus ? { id: active.focus } : undefined;
    },
  };
  const events: Record<"will" | "did", () => void> = { will: () => {}, did: () => {} };
  Object.assign(api, {
    onWillMutateLayout: (fn: () => void) => void (events.will = fn),
    onDidMutateLayout: (fn: () => void) => void (events.did = fn),
  });
  const save = vi.fn<(l: SerializedDockview) => void>();
  const rebuild = vi.fn();
  trackDockedLayout(api as unknown as DockviewApi, { save, rebuild, gap: 6, mounted });
  return {
    api: api as unknown as DockviewApi,
    fromJSON: api.fromJSON,
    element: api.element,
    active,
    saved: () => save.mock.lastCall![0],
    rebuild,
    events,
    change(next: SerializedDockview) {
      json = next;
      listener();
    },
  };
}

const sizes = (l: SerializedDockview) => {
  const walk = (n: Node): unknown => (n.type === "branch" ? [n.size, (n.data as Node[]).map(walk)] : n.size);
  return walk(l.grid.root as unknown as Node);
};
const FULL = sizes(withGaps(docked(), 6));

beforeEach(() => void vi.useFakeTimers());
afterEach(() => void vi.useRealTimers());

describe("trackDockedLayout", () => {
  it("adds each child's share of the gaps back", () => {
    expect(FULL).toEqual([600, [603, [403, [300, 300]]]]);
  });

  it("saves the docked layout with the gaps added back", () => {
    const t = setup();
    t.change(docked());
    expect(sizes(t.saved())).toEqual(FULL);
  });

  it("keeps saving the docked sizes while popped out, with the live active tabs", () => {
    const t = setup();
    t.active.g = "c";
    t.change(out());
    expect(sizes(t.saved())).toEqual(FULL);
    expect(t.saved().popoutGroups).toBeUndefined();
    expect(JSON.stringify(t.saved().grid.root)).toContain('"activeView":"c"');
  });

  it("treats a hidden placeholder without popoutGroups as popped out", () => {
    const t = setup();
    const transient = out();
    delete transient.popoutGroups;
    t.change(transient);
    t.change(docked());
    vi.runAllTimers();
    expect(sizes(t.fromJSON.mock.calls[0][0])).toEqual(FULL);
  });

  it("restores the docked sizes after the pop-out docks, reusing panels", () => {
    const t = setup();
    t.change(out());
    // Main window was resized meanwhile: the live sizes are lopsided.
    t.change(layout(branch([leaf("1", ["a"], 600), branch([leaf("2", ["b"], 97), leaf("3", ["c"], 497)], 199)], 600)));
    expect(t.fromJSON).not.toHaveBeenCalled();
    vi.runAllTimers();
    expect(t.fromJSON).toHaveBeenCalledTimes(1);
    expect(sizes(t.fromJSON.mock.calls[0][0])).toEqual(FULL);
    expect(t.fromJSON.mock.calls[0]).toContainEqual({ reuseExistingPanels: true });
  });

  it("keeps scroll positions through the restore", () => {
    const t = setup();
    const scroller = t.element.appendChild(document.createElement("div"));
    Object.defineProperty(scroller, "scrollTop", { writable: true, value: 40 });
    t.fromJSON.mockImplementationOnce(() => void (scroller.scrollTop = 0));
    t.change(out());
    t.change(docked());
    vi.runAllTimers();
    expect(t.fromJSON).toHaveBeenCalled();
    expect(scroller.scrollTop).toBe(40);
  });

  it("waits for the last pop-out", () => {
    const t = setup();
    const two = layout(branch([leaf("1", ["a"], 600), leaf("2", [], 397, { visible: false })], 600), [
      { ref: "2", views: ["b"] },
      { ref: "3", views: ["c"] },
    ]);
    t.change(two);
    t.change(out());
    vi.runAllTimers();
    expect(t.fromJSON).not.toHaveBeenCalled();
    t.change(docked());
    vi.runAllTimers();
    expect(t.fromJSON).toHaveBeenCalledTimes(1);
  });

  it.each([
    ["a panel was closed", layout(branch([leaf("1", ["a"], 600), leaf("2", ["b"], 400)], 600))],
    ["panels moved", layout(branch([leaf("1", ["a", "c"], 600), leaf("2", ["b"], 400)], 600))],
  ])("keeps the live arrangement when %s", (_name, next) => {
    const t = setup();
    t.change(out());
    t.change(next);
    vi.runAllTimers();
    expect(t.fromJSON).not.toHaveBeenCalled();
    expect(sizes(t.saved())).toEqual(sizes(withGaps(next, 6)));
  });

  const tabs = (first: string[], second: string[], popped: string[][] = []) =>
    layout(
      branch([leaf("1", first, 500, first.length ? {} : { visible: false }), leaf("2", second, 500)], 600),
      popped.length ? popped.map((views) => ({ ref: "1", views })) : undefined,
    );
  const order = (l: SerializedDockview) =>
    (l.grid.root.data as unknown as { data: { views: string[] } }[]).map((n) => n.data.views.join(""));

  it.each([
    ["a tab popped out alone goes back to its place", tabs(["a", "b", "c"], ["d"]), tabs(["b", "c"], ["d"], [["a"]]), tabs(["b", "c", "a"], ["d"]), ["abc", "d"]],
    ["a reorder beside a popped tab is kept", tabs(["a", "b", "c"], ["d"]), tabs(["c", "b"], ["d"], [["a"]]), tabs(["c", "b", "a"], ["d"]), ["cba", "d"]],
    ["a reorder while another group is out is kept", tabs(["a"], ["b", "c"]), tabs([], ["c", "b"], [["a"]]), tabs(["a"], ["c", "b"]), ["a", "cb"]],
    ["a reorder inside a popped-out group is kept", tabs(["a", "b"], ["c"]), tabs([], ["c"], [["b", "a"]]), tabs(["b", "a"], ["c"]), ["ba", "c"]],
  ])("%s", (_name, before, popped, returned, expected) => {
    const t = setup();
    t.change(before);
    t.change(popped);
    t.change(returned);
    vi.runAllTimers();
    expect(order(t.fromJSON.mock.calls[0][0])).toEqual(expected);
    expect(order(t.saved())).toEqual(expected);
  });

  it("rebuilds the default layout when the restore throws", () => {
    const t = setup();
    t.fromJSON.mockImplementationOnce(() => {
      throw new Error("bad layout");
    });
    t.change(out());
    t.change(docked());
    vi.runAllTimers();
    expect(t.rebuild).toHaveBeenCalledTimes(1);
  });

  it("holds the restore while another pop-out is still opening", () => {
    const t = setup();
    t.change(out());
    t.events.will();
    t.change(docked());
    vi.runAllTimers();
    expect(t.fromJSON).not.toHaveBeenCalled();
    t.events.did();
    vi.runAllTimers();
    expect(t.fromJSON).toHaveBeenCalledTimes(1);
  });

  it("does not restore after unmount", () => {
    let alive = true;
    const t = setup(() => alive);
    t.change(out());
    t.change(docked());
    alive = false;
    vi.runAllTimers();
    expect(t.fromJSON).not.toHaveBeenCalled();
  });

  it("does not restore over a reset", () => {
    const t = setup();
    t.change(out());
    forgetDockedLayout(t.api);
    const reset = layout(branch([leaf("1", ["a"], 500), branch([leaf("2", ["b"], 297), leaf("3", ["c"], 297)], 500)], 600));
    t.change(reset);
    vi.runAllTimers();
    expect(t.fromJSON).not.toHaveBeenCalled();
    expect(sizes(t.saved())).toEqual(sizes(withGaps(reset, 6)));
  });
});
