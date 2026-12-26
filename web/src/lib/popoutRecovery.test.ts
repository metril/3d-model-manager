import type { DockviewApi } from "dockview-react";
import { describe, expect, it, vi } from "vitest";

import { recoverLostPopouts } from "./popoutRecovery";

type Win = Window & { closed: boolean };
const fakeWindow = () => Object.assign(new EventTarget(), { closed: false }) as unknown as Win;

function setup() {
  let onAdd!: (e: { window: Window }) => void;
  let onClose!: (e: { window: Window }) => void;
  const win = fakeWindow();
  // dockview has already dropped its handle when it announces the close.
  const inPopout = { type: "popout", getWindow: () => undefined };
  const group = { id: "g", api: { location: { type: "grid" } as object, setActive: vi.fn() }, panels: [] as { id: string }[] };
  const popGroup = { id: "p", api: { location: inPopout as object, setActive: vi.fn() }, panels: [{ id: "a" }, { id: "b" }] };
  const state = { panels: [] as { id: string; group: typeof group; api: { setActive: () => void }; toJSON: () => object }[] };
  const make = (id: string) => ({ id, group, api: { setActive: vi.fn() }, toJSON: () => ({ id }) });
  state.panels = [make("a"), make("b")];
  const api = {
    onDidAddPopoutGroup: (f: typeof onAdd) => (onAdd = f),
    onWillClosePopoutWindow: (f: typeof onClose) => (onClose = f),
    get groups() {
      return [group, popGroup].filter((g) => g === group || !returned);
    },
    get panels() {
      return state.panels;
    },
    get activeGroup() {
      return group;
    },
    getPanel: (id: string) => state.panels.find((p) => p.id === id),
    removePanel: vi.fn(),
    addPanelFromJSON: vi.fn(),
  };
  let returned = false;
  Object.assign(group, { activePanel: state.panels[1], panels: state.panels });
  const alive = { value: true };
  recoverLostPopouts(api as unknown as DockviewApi, () => alive.value);
  onAdd({ window: win });
  const close = async (signal?: string) => {
    if (signal) win.dispatchEvent(new Event(signal));
    win.closed = true;
    // In the pop-out while it closes, merged back into the grid group right after.
    for (const p of state.panels) p.group = popGroup;
    onClose({ window: win });
    for (const p of state.panels) p.group = group;
    returned = true;
    await Promise.resolve();
  };
  return { api, group, close, alive };
}

describe("recoverLostPopouts", () => {
  it("recreates each panel once, in place, when the window died silently", async () => {
    const { api, group, close } = setup();
    await close();
    expect(api.removePanel.mock.calls.map((c) => [c[0].id, c[1]])).toEqual([
      ["a", { removeEmptyGroup: false }],
      ["b", { removeEmptyGroup: false }],
    ]);
    expect(api.addPanelFromJSON.mock.calls).toEqual([
      [{ id: "a" }, { position: { referenceGroup: group, index: 0 }, inactive: true }],
      [{ id: "b" }, { position: { referenceGroup: group, index: 1 }, inactive: false }],
    ]);
  });

  it.each(["beforeunload", "pagehide"])("leaves panels alone after %s", async (signal) => {
    const { api, close } = setup();
    await close(signal);
    expect(api.removePanel).not.toHaveBeenCalled();
  });

  it("does nothing once the dock is gone", async () => {
    const { api, close, alive } = setup();
    alive.value = false;
    await close();
    expect(api.removePanel).not.toHaveBeenCalled();
  });
});
