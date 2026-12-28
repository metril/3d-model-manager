import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, expect, it, vi } from "vitest";

import { useGuideMotion, useGuideSteps } from "@/api/guides";
import { useGuideScene } from "@/components/viewer/guide/useGuideScene";
import { actionFrame, flattenGuide, flattenOutline } from "@/components/viewer/guide/guideMath";
import { createGuidePlayback } from "@/components/viewer/guide/playback";
import { action, guide } from "@/components/viewer/guide/fixtures.test-util";
import type { AssemblyViewState } from "@/components/viewer/assembly/useAssemblyView";

afterEach(() => vi.unstubAllGlobals());

const full = guide(
  [action("a", { adds: [{ component: "lid" }] })],
  [action("b", { moves: [{ component: "lid", path: [[0, 0, 9], [0, 0, 0]] }] }), action("c", { adds: [{ component: "pin" }] })],
);
const steps = full.sections[0].steps;

function server(versions = [1, 1]) {
  const state = { version: 1, versions, motionDown: false, requests: [] as string[] };
  const summaries = () =>
    steps.map((step, i) => ({
      id: step.id,
      title: step.title,
      version: state.versions[i],
      action_count: step.actions.length,
      actions: step.actions.map((a) => a.id),
      parts: [],
      hardware: [],
      photos: [],
      components: i === 0 ? { lid: null } : { lid: null, pin: null },
    }));
  const answer = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });
  vi.stubGlobal("fetch", async (input: string) => {
    const url = new URL(input, "http://localhost");
    state.requests.push(url.pathname.replace(/.*guide\//, "") + url.search);
    const { version } = state;
    if (url.pathname.endsWith("/outline"))
      return answer({ version, revision_id: 1, sections: [{ id: "s", title: "S", steps: summaries() }] });
    if (url.pathname.endsWith("/steps")) {
      const ids = url.searchParams.get("ids")!.split(",");
      const found = steps.flatMap((s, i) => (ids.includes(s.id) ? [{ ...s, section: "s", version: state.versions[i] }] : []));
      return answer({ version, revision_id: 1, steps: found, next_cursor: null });
    }
    if (state.motionDown) return answer({ detail: "down" }, 500);
    // One action a page.
    const at = Number(url.searchParams.get("cursor") ?? 0);
    const all = steps.flatMap((s) => s.actions.map((a) => ({ ...a, step: s.id })));
    return answer({ version, revision_id: 1, actions: [all[at]], next_cursor: at + 1 < all.length ? `${at + 1}` : null });
  });
  return state;
}

function wrapper() {
  const client = new QueryClient();
  return ({ children }: { children: ReactNode }) => <QueryClientProvider client={client}>{children}</QueryClientProvider>;
}

it("reads again only the steps a newer version changed", async () => {
  const state = server();
  const { result, rerender } = renderHook((ids: string[]) => useGuideSteps(1, ids), {
    wrapper: wrapper(),
    initialProps: ["step0"],
  });
  await waitFor(() => expect(result.current.steps.has("step0")).toBe(true));
  // Scrolling on: the answer for the next step is of a newer version.
  state.version = 2;
  state.versions = [1, 2];
  rerender(["step0", "step1"]);
  await waitFor(() => expect(result.current.steps.get("step1")?.version).toBe(2));
  await waitFor(() => expect(state.requests.filter((r) => r === "outline")).toHaveLength(2));
  expect(state.requests.filter((r) => r.startsWith("steps"))).toEqual(["steps?ids=step0", "steps?ids=step1"]);
});

it("retries a motion page that failed", async () => {
  const state = server();
  state.motionDown = true;
  const { result } = renderHook(() => useGuideMotion(1), { wrapper: wrapper() });
  await waitFor(() => expect(result.current.retry).not.toBeNull(), { timeout: 5000 });
  state.motionDown = false;
  await act(async () => result.current.retry!());
  await waitFor(() => expect(result.current.actions.size).toBe(3));
});

it("frames a partly loaded guide as the whole one", () => {
  const components = [{ id: "lid" }, { id: "pin" }];
  const outline = {
    sections: [
      {
        id: "s",
        title: "S",
        steps: steps.map((s, i) => ({
          ...s,
          version: 1,
          action_count: s.actions.length,
          actions: s.actions.map((a) => a.id),
          hardware: [],
          photos: [],
          components: (i === 0 ? { lid: null } : { lid: null, pin: null }) as Record<string, null>,
        })),
      },
    ],
  };
  const loaded = new Map([["a", { ...steps[0].actions[0], step: "step0" }]]);
  expect(actionFrame(components, flattenOutline(outline, loaded), 0)).toEqual(
    actionFrame(components, flattenGuide(full), 0),
  );
});

it("holds the last action until the one asked for has its movements", () => {
  const playback = createGuidePlayback(() => false);
  const assembly = {
    doc: { components: [{ id: "lid" }] },
    hidden: new Set(),
    scene: { instances: [], selected: new Set(), shift: [0, 0, 0] },
  } as unknown as AssemblyViewState;
  const ready = flattenGuide(full);
  const partial: typeof ready = ready.map((a) => ({ ...a, pending: a.index > 0 }));
  const { result, rerender } = renderHook(
    ({ actions }) => useGuideScene(assembly, actions, playback, playback.getSnapshot()),
    { initialProps: { actions: partial } },
  );
  act(() => playback.show("a"));
  rerender({ actions: partial });
  act(() => playback.show("b"));
  rerender({ actions: partial });
  const held = result.current!.scene!.guide!;
  expect([held.playing, held.run]).toEqual([false, 1]);
  rerender({ actions: ready });
  const guided = result.current!.scene!.guide!;
  expect([guided.playing, guided.run]).toEqual([true, 2]);
});

it("reads again only the steps an edit changed, not the movements", async () => {
  const state = server();
  const client = new QueryClient();
  const { result } = renderHook(() => useGuideMotion(1), {
    wrapper: ({ children }) => <QueryClientProvider client={client}>{children}</QueryClientProvider>,
  });
  await waitFor(() => expect(result.current.actions.size).toBe(3));
  const before = result.current.actions;
  state.requests.length = 0;
  state.version = 2;
  state.versions = [1, 2];
  await act(() => client.invalidateQueries({ queryKey: ["models", "guide", 1] }));
  await waitFor(() => expect(result.current.actions).not.toBe(before));
  expect(state.requests).toEqual(["outline", "steps?ids=step1"]);
  const after = result.current.actions;
  await act(async () => {});
  expect(result.current.actions).toBe(after);
});
