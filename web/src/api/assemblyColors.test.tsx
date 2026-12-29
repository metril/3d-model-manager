import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderHook } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { COLOR_SAVE_MS, useColorPick, type Assembly } from "@/api/assemblies";
import { assembly } from "@/components/viewer/assembly/fixtures.test-util";

const { patch } = vi.hoisted(() => ({ patch: vi.fn() }));
vi.mock("@/api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/client")>();
  return { ...actual, api: { ...actual.api, patch } };
});

const KEY = ["models", "assembly", 1];
beforeEach(() => {
  vi.useFakeTimers();
  patch.mockReset();
});
afterEach(() => vi.useRealTimers());

function setup(allowed = true) {
  const client = new QueryClient();
  client.setQueryData(KEY, assembly());
  const { result } = renderHook(() => useColorPick(1, allowed), {
    wrapper: ({ children }: { children: ReactNode }) => <QueryClientProvider client={client}>{children}</QueryClientProvider>,
  });
  const color = () => client.getQueryData<Assembly>(KEY)!.components[0].color ?? null;
  return { pick: result.current!, color, allowed: result.current, client };
}

it("is absent for those who may not pick", () => {
  expect(setup(false).allowed).toBeUndefined();
});

it("shows a drag at once and sends its last colour only", async () => {
  patch.mockImplementation((_path, body) =>
    Promise.resolve(assembly({ components: assembly().components.map((c) => ({ ...c, color: body.colors[c.id] })) })),
  );
  const { pick, color } = setup();
  pick("base", "#000001");
  pick("base", "#000002");
  expect(color()).toBe("#000002");
  await vi.advanceTimersByTimeAsync(COLOR_SAVE_MS);
  expect(patch.mock.calls).toEqual([["/revisions/1/assembly/colors", { colors: { base: "#000002" } }, { keepalive: undefined }]]);
  expect(color()).toBe("#000002");
});

it("sends a reset at once, and puts the old colour back when saving fails", async () => {
  patch.mockRejectedValue(new Error("no"));
  const { pick, color } = setup();
  pick("base", "#000001");
  await vi.advanceTimersByTimeAsync(COLOR_SAVE_MS);
  expect(color()).toBeNull();
  pick("base", null);
  await vi.advanceTimersByTimeAsync(0);
  expect(patch).toHaveBeenLastCalledWith("/revisions/1/assembly/colors", { colors: { base: null } }, { keepalive: undefined });
});

it("sends a waiting pick as the page goes", async () => {
  patch.mockResolvedValue(assembly());
  const { pick } = setup();
  pick("base", "#000003");
  window.dispatchEvent(new Event("pagehide"));
  expect(patch).toHaveBeenCalledWith("/revisions/1/assembly/colors", { colors: { base: "#000003" } }, { keepalive: true });
});

it("drops a refetch that started before the save was answered", async () => {
  let answer!: (doc: Assembly) => void;
  patch.mockReturnValue(new Promise<Assembly>((resolve) => (answer = resolve)));
  const { pick, color, client } = setup();
  pick("base", "#000004");
  await vi.advanceTimersByTimeAsync(COLOR_SAVE_MS);
  let old!: (doc: Assembly) => void;
  void client
    .fetchQuery({ queryKey: KEY, staleTime: 0, queryFn: () => new Promise<Assembly>((resolve) => (old = resolve)) })
    .catch(() => {});
  answer(assembly({ components: assembly().components.map((c) => ({ ...c, color: "#000004" })) }));
  await vi.advanceTimersByTimeAsync(0);
  old(assembly());
  await vi.advanceTimersByTimeAsync(0);
  expect(color()).toBe("#000004");
});
