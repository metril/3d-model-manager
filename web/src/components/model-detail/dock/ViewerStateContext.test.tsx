import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, waitFor } from "@testing-library/react";
import { memo } from "react";
import { expect, it, vi } from "vitest";

import { api } from "@/api/client";
import type { ModelDetail } from "@/api/types";
import { ViewerStateProvider } from "./ViewerStateContext";
import { useGuideState, useViewerState } from "./viewerState";

it("does not re-render the guide panels when the view is exploded", async () => {
  vi.spyOn(api, "get").mockResolvedValue({ version: 1, revision_id: 5, components: [{ id: "c", name: "c", group: null, ref: { path: "a.3mf", part: null }, status: "missing", bbox: null }], groups: [], views: [] });
  let renders = 0;
  let explode!: (value: number) => void;
  let exploded = 0;
  const Guide = memo(function Guide() {
    useGuideState();
    renders += 1;
    return null;
  });
  function Viewer() {
    const { assembly } = useViewerState();
    if (assembly) ({ setExplode: explode, explode: exploded } = assembly);
    return null;
  }
  render(
    <QueryClientProvider client={new QueryClient()}>
      <ViewerStateProvider model={{ id: 1, current_revision: { id: 5, files: [] } } as unknown as ModelDetail} glbable={[]}>
        <Guide />
        <Viewer />
      </ViewerStateProvider>
    </QueryClientProvider>,
  );
  await waitFor(() => expect(explode).toBeDefined());
  const before = renders;
  act(() => explode(0.5));
  expect(exploded).toBe(0.5);
  expect(renders).toBe(before);
});
