import { act, render } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { PortalContainerContext, usePortalContainer } from "@/lib/portalContainer";
import { usePanelPortalContainer } from "@/lib/usePanelPortalContainer";
import { RelocateContext, createRelocateEmitter } from "@/lib/windowRelocate";

function setup() {
  const emitter = createRelocateEmitter();
  const emitSpy = vi.spyOn(emitter, "emit");
  const iframe = document.createElement("iframe");
  document.body.appendChild(iframe);
  const popout = iframe.contentWindow!;
  let locationChange: () => void = () => {};
  const state = { type: "grid" as "grid" | "popout", gone: false };
  // Mirrors dockview: location/getWindow reflect the settled state when the event fires.
  const api = {
    get location() {
      return { type: state.type };
    },
    getWindow: () => (state.type === "popout" && !state.gone ? popout : state.gone ? null : window),
    onDidLocationChange: (cb: () => void) => ((locationChange = cb), { dispose: () => {} }),
  };
  let seen: HTMLElement | undefined;
  function Probe() {
    seen = usePortalContainer();
    return null;
  }
  function Frame() {
    const container = usePanelPortalContainer(api as never);
    return (
      <PortalContainerContext.Provider value={container}>
        <Probe />
      </PortalContainerContext.Provider>
    );
  }
  render(
    <RelocateContext.Provider value={emitter}>
      <Frame />
    </RelocateContext.Provider>,
  );
  const move = (type: "grid" | "popout") => {
    state.type = type;
    act(() => locationChange());
  };
  return { state, emitter, emitSpy, body: popout.document.body, seen: () => seen, move };
}

// The panel's own node is never consulted: an inactive tab is detached, so its
// ownerDocument says nothing about the window that hosts it.
describe("usePanelPortalContainer", () => {
  it("follows the dock's location, not the (possibly detached) panel DOM", () => {
    const t = setup();
    expect(t.seen()).toBeUndefined();
    t.move("popout");
    expect(t.seen()).toBe(t.body);
    t.move("grid");
    expect(t.seen()).toBeUndefined();
  });

  it("tolerates a closing pop-out whose window is already gone", () => {
    const t = setup();
    t.move("popout");
    t.state.gone = true;
    t.move("popout");
    expect(t.seen()).toBeUndefined();
  });

  it("re-syncs on the relocate emit", () => {
    const t = setup();
    t.move("popout");
    act(() => t.emitter.emit());
    expect(t.seen()).toBe(t.body);
  });

  it("does not re-emit when reacting to an emit", () => {
    const t = setup();
    t.emitSpy.mockClear();
    act(() => t.emitter.emit());
    expect(t.emitSpy).toHaveBeenCalledTimes(1);
  });
});
