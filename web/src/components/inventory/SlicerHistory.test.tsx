import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { AiBadge, HistoryDialog } from "@/components/inventory/SlicerHistory";

const { getMock, postMock } = vi.hoisted(() => ({ getMock: vi.fn(), postMock: vi.fn() }));

vi.mock("@/api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/client")>();
  return { ...actual, api: { ...actual.api, get: getMock, post: postMock } };
});

const entry = (version: number, extra: object = {}) => ({
  version,
  at: "2026-01-01T10:00:00Z",
  by: "sam",
  by_ai: true,
  via_label: "key",
  created: false,
  changes: [{ key: "nozzle_temperature", before: ["220"], after: ["230"] }],
  ...extra,
});

function show(canEdit = true) {
  render(
    <QueryClientProvider client={new QueryClient()}>
      <HistoryDialog owner="profiles" id={5} name="PLA" canEdit={canEdit} open onOpenChange={() => {}} />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  getMock.mockReset().mockResolvedValue([entry(3), entry(2, { by_ai: false }), entry(1, { created: true, changes: [] })]);
  postMock.mockReset().mockResolvedValue({});
});

describe("HistoryDialog", () => {
  it("shows who changed what and undoes the newest change", async () => {
    show();
    expect(await screen.findByText("Undo")).toBeInTheDocument();
    expect(screen.getAllByText("Changed by AI")).toHaveLength(2);
    expect(screen.getAllByText(/220 → 230/)).toHaveLength(2);
    expect(screen.getAllByText("Restore before")).toHaveLength(1); // nothing before "Created"
    fireEvent.click(screen.getByText("Undo"));
    await waitFor(() => expect(postMock).toHaveBeenCalledWith("/profiles/5/history/3/restore"));
  });

  it("offers no undo to someone who can't edit it", async () => {
    show(false);
    expect(await screen.findByText("Created")).toBeInTheDocument();
    expect(screen.queryByText("Undo")).not.toBeInTheDocument();
  });

  it("badges only AI changes", () => {
    render(<AiBadge row={{ changed_by_ai: false, changed_by: "sam" }} />);
    expect(screen.queryByText("Changed by AI")).not.toBeInTheDocument();
  });
});
