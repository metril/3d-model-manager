import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { toast } from "sonner";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { BulkEditDialog } from "@/components/inventory/BulkEditDialog";

const { getMock, postMock } = vi.hoisted(() => ({ getMock: vi.fn(), postMock: vi.fn() }));

vi.mock("@/api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/client")>();
  return { ...actual, api: { ...actual.api, get: getMock, post: postMock } };
});
vi.mock("@/components/ui/select", () => import("@/test/selectMock"));

function setup() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={qc}>
      <BulkEditDialog ids={[1, 2]} open onOpenChange={vi.fn()} />
    </QueryClientProvider>,
  );
}

describe("BulkEditDialog last dried", () => {
  beforeEach(() => {
    getMock.mockReset().mockResolvedValue([]);
    postMock.mockReset().mockResolvedValue({ results: [{ id: 1, ok: true }], not_found: [] });
  });

  it("sends null when enabled with an empty value", async () => {
    setup();
    fireEvent.click(screen.getByRole("checkbox", { name: /Last dried/ }));
    fireEvent.click(screen.getByRole("button", { name: /\d/ }));
    await waitFor(() => expect(postMock).toHaveBeenCalled());
    expect(postMock.mock.calls[0][1]).toEqual({ ids: [1, 2], update: { last_dried_at: null } });
  });

  it("sends an ISO timestamp when set", async () => {
    setup();
    fireEvent.change(screen.getByLabelText("Last dried"), { target: { value: "2026-01-02T03:04" } });
    fireEvent.click(screen.getByRole("button", { name: /\d/ }));
    await waitFor(() => expect(postMock).toHaveBeenCalled());
    expect(postMock.mock.calls[0][1].update).toEqual({ last_dried_at: new Date("2026-01-02T03:04").toISOString() });
  });
});

describe("BulkEditDialog with other people's spools", () => {
  it("reports how many were skipped", async () => {
    getMock.mockReset().mockResolvedValue([]);
    postMock.mockReset().mockResolvedValue({ results: [{ id: 1, ok: true }, { id: 2, ok: false, code: "not_owner" }], not_found: [] });
    const spy = vi.spyOn(toast, "success");
    setup();
    fireEvent.click(screen.getByRole("checkbox", { name: /Last dried/ }));
    fireEvent.click(screen.getByRole("button", { name: /\d/ }));
    await waitFor(() => expect(spy).toHaveBeenCalledWith("Updated 1 spool. Skipped 1 that belongs to someone else."));
  });
});
