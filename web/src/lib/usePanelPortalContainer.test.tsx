import { act, render } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { PortalContainerContext, usePortalContainer } from "@/lib/portalContainer";
import { usePanelPortalContainer } from "@/lib/usePanelPortalContainer";
import { RelocateContext, createRelocateEmitter } from "@/lib/windowRelocate";

function setup() {
  const emitter = createRelocateEmitter();
  const emitSpy = vi.spyOn(emitter, "emit");
  let locationChange: () => void = () => {};
  const api = { onDidLocationChange: (cb: () => void) => ((locationChange = cb), { dispose: () => {} }) };
  let seen: HTMLElement | undefined;
  function Probe() {
    seen = usePortalContainer();
    return null;
  }
  function Frame() {
    const [ref, container] = usePanelPortalContainer(api as never);
    return (
      <PortalContainerContext.Provider value={container}>
        <div ref={ref} data-testid="panel" />
        <Probe />
      </PortalContainerContext.Provider>
    );
  }
  const view = render(
    <RelocateContext.Provider value={emitter}>
      <Frame />
    </RelocateContext.Provider>,
  );
  const panel = view.getByTestId("panel");
  const home = panel.parentElement!;
  restore.push(() => home.appendChild(panel));
  const iframe = document.createElement("iframe");
  document.body.appendChild(iframe);
  return { emitter, emitSpy, panel, iframe, seen: () => seen, locationChange: () => act(() => locationChange()) };
}

const restore: Array<() => void> = [];
afterEach(() => restore.splice(0).forEach((fn) => fn()));

describe("usePanelPortalContainer", () => {
  it("re-syncs on the relocate emit when the location event fired before the DOM moved back", () => {
    const t = setup();
    expect(t.seen()).toBeUndefined();
    // Pop out: the panel now lives in the other document.
    act(() => void t.iframe.contentDocument!.body.appendChild(t.panel));
    t.locationChange();
    expect(t.seen()).toBe(t.iframe.contentDocument!.body);
    // Dock back: dockview reports the location change while the node is still in the pop-out...
    t.locationChange();
    expect(t.seen()).toBe(t.iframe.contentDocument!.body);
    // ...then moves it home and the dock announces the relocation.
    act(() => {
      document.body.appendChild(t.panel);
      t.emitter.emit();
    });
    expect(t.seen()).toBeUndefined();
  });

  it("does not re-emit when reacting to an emit", () => {
    const t = setup();
    t.emitSpy.mockClear();
    act(() => t.emitter.emit());
    expect(t.emitSpy).toHaveBeenCalledTimes(1);
  });
});
