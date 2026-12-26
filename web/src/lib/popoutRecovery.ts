import type { DockviewApi, DockviewGroupPanel } from "dockview-react";

import { returnOnPagehide } from "./popoutReturn";

/** dockview drops its window handle before announcing the close, so the group in
 * the closing pop-out is the one that answers with no window. */
const isClosing = (group: DockviewGroupPanel) => {
  const location = group.api.location;
  return location.type === "popout" && !location.getWindow();
};

/** A pop-out that dies without `beforeunload` or `pagehide` is only noticed once
 * its document is gone, and every element moved back from it has lost its event
 * listeners. Recreate those panels (and groups) so dockview builds fresh
 * elements and React portals. A normal return is left alone. */
export function recoverLostPopouts(api: DockviewApi, mounted: () => boolean): void {
  const signalled = new WeakSet<Window>();

  api.onDidAddPopoutGroup(({ window: popout }) => {
    // Capture: runs before dockview's own listener, which closes the window.
    const seen = () => signalled.add(popout);
    popout.addEventListener("beforeunload", seen, { capture: true });
    popout.addEventListener("pagehide", seen, { capture: true });
    returnOnPagehide(popout);
  });

  // Fires while the panels are still in the pop-out.
  api.onWillClosePopoutWindow(({ window: popout }) => {
    // Still open: dockview is closing it itself, with the document alive.
    if (!popout.closed || signalled.has(popout)) return;
    const panelIds = api.panels.filter((p) => isClosing(p.group)).map((p) => p.id);
    const groups = api.groups.filter(isClosing);
    // dockview moves everything back synchronously after this event.
    queueMicrotask(() => {
      if (mounted()) recreate(api, panelIds, groups);
    });
  });
}

function recreate(api: DockviewApi, panelIds: string[], lostGroups: DockviewGroupPanel[]) {
  let activeGroup = api.activeGroup;
  const groups = new Set(panelIds.flatMap((id) => api.getPanel(id)?.group ?? []));
  for (const group of groups) {
    const activeId = group.activePanel?.id;
    // The group itself lived in the pop-out: its tab strip and buttons are dead too.
    if (lostGroups.includes(group) && api.groups.includes(group)) {
      const data = api.serializeGroup(group);
      const { width, height } = group.api;
      for (const panel of [...group.panels]) api.removePanel(panel, { removeEmptyGroup: false });
      const fresh = api.addGroupFromJSON(data, { referenceGroup: group, direction: "left" });
      api.removeGroup(group);
      fresh.api.setSize({ width, height });
      if (activeGroup === group) activeGroup = fresh;
      continue;
    }
    for (const [index, panel] of [...group.panels].entries()) {
      if (!panelIds.includes(panel.id)) continue;
      const state = panel.toJSON();
      api.removePanel(panel, { removeEmptyGroup: false });
      api.addPanelFromJSON(state, { position: { referenceGroup: group, index }, inactive: panel.id !== activeId });
    }
    if (activeId) api.getPanel(activeId)?.api.setActive();
  }
  activeGroup?.api.setActive();
}
