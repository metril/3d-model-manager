import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import { fetchGuideOutline, usePatchGuide } from "@/api/guides";

afterEach(() => vi.unstubAllGlobals());

it("sends a change against the version it was made on", async () => {
  const fetch = vi.fn().mockResolvedValue(new Response("{}", { status: 200 }));
  vi.stubGlobal("fetch", fetch);
  const client = new QueryClient();
  const { result } = renderHook(() => usePatchGuide(9), {
    wrapper: ({ children }) => <QueryClientProvider client={client}>{children}</QueryClientProvider>,
  });
  await act(() => result.current.mutateAsync({ patch: { operations: [{ op: "clear" }] }, version: 3 }));
  expect(fetch.mock.calls[0][0]).toContain("/revisions/9/guide");
  expect(fetch.mock.calls[0][1]).toMatchObject({ method: "PATCH", headers: { "If-Match": '"v3"' } });
});

it("reads a missing outline as none", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn().mockResolvedValue(new Response(JSON.stringify({ code: "no_guide", detail: "none" }), { status: 404 })),
  );
  await expect(fetchGuideOutline(9)).resolves.toBeNull();
});
