import { useEffect, useState } from "react";
import type { DockviewPanelApi } from "dockview-react";

import { useOnRelocate, useRelocateEmitter } from "@/lib/windowRelocate";

/** The <body> of the window hosting a dock panel (undefined in the main window), for
 * `PortalContainerContext`. Read from dockview's state, not the panel's DOM: inactive
 * tabs are detached, so their `ownerDocument` is stale after a pop-out or re-dock.
 * dockview settles `location` before it fires the location event; the dock's relocate
 * emit is a fallback and doesn't re-emit, avoiding a loop. */
export function usePanelPortalContainer(api: DockviewPanelApi): HTMLElement | undefined {
  const [container, setContainer] = useState<HTMLElement | undefined>(undefined);
  const relocated = useRelocateEmitter();

  const apply = () => {
    // The window is already gone while a closing pop-out is being removed.
    const win = api.location.type === "popout" ? api.getWindow() : null;
    setContainer(win && !win.closed ? win.document.body : undefined);
  };
  useOnRelocate(apply);

  useEffect(() => {
    const sync = () => {
      apply();
      relocated?.emit();
    };
    sync();
    const sub = api.onDidLocationChange(sync);
    return () => sub.dispose();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [api, relocated]);

  return container;
}
