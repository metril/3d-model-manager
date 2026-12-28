import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import { fetchGuide, useSaveGuide } from "@/api/guides";
import type { GuideIn } from "@/api/types";

afterEach(() => vi.unstubAllGlobals());

it("saves over an emptied guide with the version its 404 carried", async () => {
  const fetch = vi.fn().mockResolvedValueOnce(
    new Response(JSON.stringify({ code: "no_guide", detail: "none" }), { status: 404, headers: { ETag: '"v3"' } }),
  );
  fetch.mockResolvedValue(new Response("{}", { status: 200 }));
  vi.stubGlobal("fetch", fetch);
  await fetchGuide(9);
  const client = new QueryClient();
  const { result } = renderHook(() => useSaveGuide(9), {
    wrapper: ({ children }) => <QueryClientProvider client={client}>{children}</QueryClientProvider>,
  });
  await act(() => result.current.mutateAsync({ guide: {} as GuideIn, version: null }));
  expect(fetch.mock.calls[1][1].headers).toMatchObject({ "If-Match": '"v3"' });
});
