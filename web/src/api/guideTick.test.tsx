import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { describe, expect, it, vi } from "vitest";

import { useGuideBuild } from "@/api/guideBuild";
import { useGuideTick } from "@/api/guides";

const server = vi.hoisted(() => ({ ticked: false, reads: 0 }));

vi.mock("@/api/client", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/api/client")>()),
  api: {
    // The first read is slow and answers as things were when it was asked.
    get: async () => {
      const ticked = server.ticked;
      if (server.reads++ === 0) await new Promise((done) => setTimeout(done, 50));
      return { ticked };
    },
    put: async () => {
      server.ticked = true;
      return {};
    },
  },
}));

describe("useGuideTick", () => {
  it("shows a tick made before the build has arrived", async () => {
    const client = new QueryClient();
    const wrapper = ({ children }: { children: ReactNode }) => (
      <QueryClientProvider client={client}>{children}</QueryClientProvider>
    );
    const { result } = renderHook(() => ({ build: useGuideBuild(1, 1), tick: useGuideTick(1) }), { wrapper });
    result.current.tick.mutate({ kind: "item", id: "n", done: true });
    await waitFor(() => expect(result.current.build.data).toEqual({ ticked: true }));
  });
});
