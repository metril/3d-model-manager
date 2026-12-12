import { useEffect, useRef, useState, type RefObject } from "react";
import type { DockviewPanelApi } from "dockview-react";

import { useOnRelocate, useRelocateEmitter } from "@/lib/windowRelocate";

/** Tracks which window hosts a dock panel: returns a ref for its frame and the
 * window's <body> (undefined in the main window) for `PortalContainerContext`.
 * dockview reports a location change before it moves the DOM back on re-dock, so
 * the dock's relocate emit (after the move) re-syncs too; that path doesn't
 * re-emit, avoiding a loop. */
export function usePanelPortalContainer(api: DockviewPanelApi): [RefObject<HTMLDivElement | null>, HTMLElement | undefined] {
  const ref = useRef<HTMLDivElement>(null);
  const [container, setContainer] = useState<HTMLElement | undefined>(undefined);
  const relocated = useRelocateEmitter();

  const apply = () => {
    const body = ref.current?.ownerDocument.body;
    setContainer(body && body !== document.body ? body : undefined);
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

  return [ref, container];
}
