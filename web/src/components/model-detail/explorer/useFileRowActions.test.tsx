import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import type { FileOut, ModelDetail } from "@/api/types";
import { FileExplorer } from "@/components/model-detail/explorer/FileExplorer";

const denied = vi.hoisted(() => new Set<string>());
vi.mock("@/api/auth", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/api/auth")>()),
  useAuth: () => ({
    data: { id: 1, username: "tester" },
    can: (p: string) => !denied.has(p),
    canPrinter: () => true,
  }),
}));

const { getMock } = vi.hoisted(() => ({ getMock: vi.fn() }));
vi.mock("@/api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/client")>();
  return { ...actual, api: { ...actual.api, get: getMock } };
});
vi.mock("@/hooks/eventsContext", () => ({ useEvents: () => ({ subscribe: () => () => {} }) }));

const FILE = {
  id: 5,
  revision_id: 1,
  rel_path: "part.stl",
  blob_hash: "h",
  size: 1,
  format: "stl",
  kind: "mesh",
  verified_at: "2026-06-01T12:00:00Z",
  meta: null,
} as unknown as FileOut;

const model = (creator: number) =>
  ({
    id: 1,
    slug: "m",
    name: "M",
    tags: [],
    notes: [],
    backends: [],
    created_by_user_id: creator,
    current_revision: { id: 1, model_id: 1, number: 1, dir_name: "r1", files: [FILE], notes: [] },
  }) as unknown as ModelDetail;

describe("file row menu: Queue with pipeline", () => {
  it.each([
    ["a non-owner with the permission", 2, [] as string[], true, true],
    ["a non-owner with no queue pipeline", 2, [], false, false],
    ["the owner", 1, [], true, false],
    ["a user without printers:print", 2, ["printers:print"], true, false],
  ])("for %s", async (_, creator, without, hasQueue, shown) => {
    denied.clear();
    for (const p of ["admin", ...without]) denied.add(p);
    const pipelines = [
      { id: 1, name: "Slice only", recipe_id: 1, recipe_name: "r", steps: [] },
      ...(hasQueue ? [{ id: 2, name: "To queue", recipe_id: 1, recipe_name: "r", steps: [{ kind: "queue" }] }] : []),
    ];
    getMock.mockImplementation(async (url: string) =>
      url.includes("features") ? { slicer_configured: true } : url.includes("slicer-pipelines") ? pipelines : [],
    );
    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <FileExplorer model={model(creator)} />
      </QueryClientProvider>,
    );
    await new Promise((r) => setTimeout(r, 100));
    fireEvent.pointerDown(await screen.findByRole("button", { name: "More ways to open part.stl" }), { button: 0 });
    await screen.findByRole("menu");
    const item = screen.queryByRole("menuitem", { name: "Queue with pipeline…" });
    expect(item !== null).toBe(shown);
  });
});
