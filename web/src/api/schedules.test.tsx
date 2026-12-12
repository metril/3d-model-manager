import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { describe, expect, it, vi } from "vitest";

import { useUpdateAppSettings } from "@/api/appSettings";
import { useSaveOpsSettings } from "@/api/ops";
import { useSaveJob } from "@/api/schedules";
import { useUpdateArchivePurgeSettings } from "@/api/archives";

const m = vi.hoisted(() => ({ put: vi.fn() }));
vi.mock("@/api/client", async (orig) => ({ ...(await orig<typeof import("@/api/client")>()), api: { put: m.put, get: vi.fn() } }));

function setup() {
  const qc = new QueryClient();
  const spy = vi.spyOn(qc, "invalidateQueries");
  const wrapper = ({ children }: { children: ReactNode }) => <QueryClientProvider client={qc}>{children}</QueryClientProvider>;
  return { spy, wrapper };
}
const keys = (spy: { mock: { calls: unknown[][] } }) => spy.mock.calls.map((c) => JSON.stringify((c[0] as { queryKey: unknown }).queryKey));

describe("settings caches stay in step in both directions", () => {
  it("a Schedules save refreshes the old cards' settings", async () => {
    m.put.mockResolvedValue({});
    const { spy, wrapper } = setup();
    const { result } = renderHook(() => useSaveJob(), { wrapper });
    await act(async () => { await result.current.mutateAsync({ id: "trash_purge", body: { enabled: false } }); });
    for (const k of [["settings", "app"], ["settings", "archive_purge"], ["settings", "ops"]]) expect(keys(spy)).toContain(JSON.stringify(k));
  });

  it.each([
    ["app settings", () => useUpdateAppSettings(), { trash_retention_days: 5 }],
    ["archive purge", () => useUpdateArchivePurgeSettings(), { older_than_days: 5 }],
    ["ops settings", () => useSaveOpsSettings(), { backup_enabled: true }],
  ])("an old card's %s save refreshes Schedules", async (_n, hook, body) => {
    m.put.mockResolvedValue({});
    const { spy, wrapper } = setup();
    const { result } = renderHook(hook as () => { mutateAsync: (b: unknown) => Promise<unknown> }, { wrapper });
    await act(async () => { await result.current.mutateAsync(body); });
    await waitFor(() => expect(keys(spy)).toContain(JSON.stringify(["admin", "schedules"])));
  });
});
