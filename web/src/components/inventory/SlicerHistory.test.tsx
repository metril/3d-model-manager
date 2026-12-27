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

  it("shows every change and long value on demand, and a copy's source", async () => {
    const changes = Array.from({ length: 12 }, (_, i) => ({ key: `k${i}`, before: "a", after: "b" }));
    const source = { name: "PLA Basic", owner: "kim", gcode: ["filament_end_gcode"] };
    getMock.mockResolvedValue([entry(2, { changes }), entry(1, { created: true, changes: [], copied_from: source })]);
    show();
    expect(await screen.findByText("Copied from PLA Basic (kim)")).toBeInTheDocument();
    expect(screen.getByText("Copied G-code: filament_end_gcode")).toBeInTheDocument();
    expect(screen.queryByText("k11")).not.toBeInTheDocument();
    fireEvent.click(screen.getByText("Show all"));
    expect(screen.getByText("k11")).toBeInTheDocument();
  });

  it("names nobody where versions were removed, and says what has no limit", async () => {
    const source = { name: "Lone", owner: "kim", no_limit: ["nozzle_temperature"], no_preset: true };
    getMock.mockResolvedValue([
      entry(9, { gap: true, by: null, by_ai: false }),
      entry(1, { created: true, changes: [], copied_from: source }),
    ]);
    show();
    expect(await screen.findByText("Several edits")).toBeInTheDocument();
    expect(screen.getByText("Some history was removed here, so these changes may be from more than one edit.")).toBeInTheDocument();
    expect(screen.getByText("AI can't check: nozzle_temperature")).toBeInTheDocument();
    expect(screen.getByText("Not based on a system preset, so there is nothing to compare with.")).toBeInTheDocument();
  });

  it("cuts a copy's long lists until asked, then says how many more there are", async () => {
    const no_limit = Array.from({ length: 10 }, (_, i) => `k${i}`);
    getMock.mockResolvedValue([entry(1, { created: true, changes: [], copied_from: { name: "x", owner: "kim", no_limit, no_limit_more: 3 } })]);
    show();
    expect(await screen.findByText("AI can't check: k0, k1, k2, k3, k4, k5…")).toBeInTheDocument();
    fireEvent.click(screen.getByText("Show all"));
    expect(screen.getByText(/k9 and 3 more not listed/)).toBeInTheDocument();
  });

  it("badges only AI changes", () => {
    render(<AiBadge row={{ changed_by_ai: false, changed_by: "sam" }} />);
    expect(screen.queryByText("Changed by AI")).not.toBeInTheDocument();
  });
});
