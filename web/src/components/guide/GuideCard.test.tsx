import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import type { ModelDetail } from "@/api/types";
import { GuideCard } from "./GuideCard";

afterEach(() => vi.unstubAllGlobals());

const model = { current_revision: { id: 3 } } as ModelDetail;

// No guide, and one that was emptied: its 404 carries a version.
it.each([{}, { ETag: '"v4"' }] as Record<string, string>[])("offers to create a guide (%o)", async (headers) => {
  vi.stubGlobal(
    "fetch",
    vi.fn().mockResolvedValue(new Response(JSON.stringify({ code: "no_guide", detail: "none" }), { status: 404, headers })),
  );
  render(
    <QueryClientProvider client={new QueryClient()}>
      <GuideCard model={model} title="Guide" empty={<button>create</button>}>
        {() => null}
      </GuideCard>
    </QueryClientProvider>,
  );
  expect(await screen.findByRole("button", { name: "create" })).toBeTruthy();
});
