import type { DockviewApi, SerializedDockview } from "dockview-react";

import { stripPopouts } from "@/components/model-detail/dock/layoutStore";

/** Popping out is not a layout change: the last fully docked layout stays the
 * truth until everything is docked again. While a group is out, dockview keeps a
 * fixed-size hidden placeholder and grows its neighbours, so the live sizes are
 * not worth saving or keeping. */

type Node = { type: "leaf" | "branch"; size?: number; visible?: boolean; data: unknown };
type Leaf = { id: string; views?: string[]; activeView?: string };

const root = (layout: SerializedDockview) => layout.grid.root as unknown as Node;
const children = (node: Node) => (node.type === "branch" ? (node.data as Node[]) : []);
const leaves = (node: Node): Node[] => (node.type === "leaf" ? [node] : children(node).flatMap(leaves));

/** dockview serializes rendered sizes, which leave out the theme gap, so every
 * save and load drifts. Add each child's share of it back. */
export function withGaps(layout: SerializedDockview, gap: number): SerializedDockview {
  const next: SerializedDockview = JSON.parse(JSON.stringify(layout));
  const walk = (node: Node) => {
    const visible = children(node).filter((child) => child.visible !== false);
    for (const child of visible) child.size! += (gap * (visible.length - 1)) / visible.length;
    children(node).forEach(walk);
  };
  walk(root(next));
  return next;
}

/** Tree shape and which panels share a group; sizes, ids and tab order aside. */
function shape(layout: SerializedDockview): string {
  const walk = (node: Node): unknown =>
    node.type === "branch" ? children(node).map(walk) : { tabs: [...((node.data as Leaf).views ?? [])].sort() };
  const floating = (layout.floatingGroups ?? []).map((g) => [...((g as { data?: Leaf }).data?.views ?? [])].sort());
  return JSON.stringify([layout.grid.orientation, walk(root(layout)), floating]);
}

const isPoppedOut = (layout: SerializedDockview) =>
  !!layout.popoutGroups?.length || leaves(root(layout)).some((leaf) => leaf.visible === false);

const tabsOf = (node: Node) => (node.data as Leaf).views ?? [];

/** Panels popped out of a group on their own: dockview appends them at the end
 * when they return, so their live position means nothing. A group popped out
 * whole keeps its order. */
function strays(live: SerializedDockview, docked: SerializedDockview): string[] {
  const groups = leaves(root(docked)).map(tabsOf);
  return (live.popoutGroups ?? []).flatMap((popout) => {
    const { grid, data } = popout as unknown as { grid?: { root: Node }; data?: Leaf };
    const views = grid ? leaves(grid.root).flatMap(tabsOf) : (data?.views ?? []);
    const whole = groups.filter((tabs) => tabs.every((id) => views.includes(id))).flat();
    return views.filter((id) => !whole.includes(id));
  });
}

const forgetters = new WeakMap<DockviewApi, () => void>();

/** For a reset: the layout about to be built replaces the remembered one. */
export function forgetDockedLayout(api: DockviewApi): void {
  forgetters.get(api)?.();
}

/** `fromJSON` re-attaches the panel elements, which resets their scrolling and focus. */
function keepingView(api: DockviewApi, change: () => void) {
  const elements = api.groups.flatMap((group) => [...group.element.querySelectorAll("*")]);
  const scrolled = elements.filter((el) => el.scrollTop || el.scrollLeft).map((el) => [el, el.scrollTop, el.scrollLeft] as const);
  const focused = elements.find((el) => el === el.ownerDocument.activeElement) as HTMLElement | undefined;
  change();
  for (const [el, top, left] of scrolled) {
    el.scrollTop = top;
    el.scrollLeft = left;
  }
  focused?.focus({ preventScroll: true });
}

export function trackDockedLayout(
  api: DockviewApi,
  {
    save,
    rebuild,
    gap,
    mounted,
  }: { save: (layout: SerializedDockview) => void; rebuild: () => void; gap: number; mounted: () => boolean },
): void {
  let docked: SerializedDockview | undefined;
  let out = false;
  // An addPopoutGroup still waiting for its window (button or tab menu).
  let busy = false;
  const moved = new Set<string>();
  let timer: ReturnType<typeof setTimeout> | undefined;

  const read = () => withGaps(api.toJSON(), gap);
  const remember = (layout: SerializedDockview) => {
    docked = layout;
    save(layout);
  };
  /** The remembered layout with the live tabs, if it still describes the dock. */
  const restorable = (live: SerializedDockview): SerializedDockview | undefined => {
    const stripped = stripPopouts(live);
    if (!docked || shape(stripped) !== shape(docked)) return;
    const liveTabs = leaves(root(stripped)).map(tabsOf);
    const stayed = (tabs: string[]) => tabs.filter((id) => !moved.has(id)).join();
    const next: SerializedDockview = JSON.parse(JSON.stringify(docked));
    next.panels = live.panels;
    const active = new Set(api.groups.map((group) => group.activePanel?.id));
    for (const leaf of leaves(root(next))) {
      const data = leaf.data as Leaf;
      const now = liveTabs.find((tabs) => tabs.includes(data.views?.[0] ?? ""));
      // Take the live order only if the user reordered the tabs that stayed.
      if (now && stayed(now) !== stayed(tabsOf(leaf))) data.views = now;
      data.activeView = data.views?.find((id) => active.has(id)) ?? data.activeView;
      if (api.activePanel && data.views?.includes(api.activePanel.id)) next.activeGroup = data.id;
    }
    return next;
  };
  const restore = () => {
    if (!mounted() || busy) return;
    const live = read();
    if (isPoppedOut(live)) return;
    const next = restorable(live);
    out = false;
    moved.clear();
    if (!next) return remember(live);
    try {
      keepingView(api, () => api.fromJSON(next, { reuseExistingPanels: true }));
    } catch (error) {
      // dockview has cleared the dock by now: don't leave a blank page.
      console.error(error);
      return rebuild();
    }
    remember(next);
  };
  const schedule = () => {
    // A task, so the lost pop-out recovery (a microtask) has finished.
    clearTimeout(timer);
    timer = setTimeout(restore);
  };

  forgetters.set(api, () => {
    clearTimeout(timer);
    docked = undefined;
    out = false;
    moved.clear();
  });
  const first = read();
  if (!isPoppedOut(first)) docked = first;

  api.onWillMutateLayout(() => {
    busy = true;
  });
  api.onDidMutateLayout(() => {
    busy = false;
    if (out) schedule();
  });

  api.onDidLayoutChange(() => {
    const live = read();
    if (isPoppedOut(live)) {
      clearTimeout(timer);
      out = true;
      if (docked) for (const id of strays(live, docked)) moved.add(id);
      save(restorable(live) ?? live);
    } else if (out) schedule();
    else remember(live);
  });
}
