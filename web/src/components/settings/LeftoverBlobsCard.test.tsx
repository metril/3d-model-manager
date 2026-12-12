import { fireEvent, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { renderQ } from "@/components/print/archiveTestUtils";
import { LeftoverBlobsCard } from "@/components/settings/LeftoverBlobsCard";

const m = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn(), success: vi.fn(), can: vi.fn() }));
vi.mock("@/api/client", async (orig) => ({
  ...(await orig<typeof import("@/api/client")>()),
  api: { get: m.get, post: m.post },
}));
vi.mock("@/api/auth", () => ({ useAuth: () => ({ can: m.can }) }));
vi.mock("sonner", () => ({ toast: { success: m.success, error: vi.fn() } }));

beforeEach(() => {
  m.can.mockReset().mockReturnValue(true);
  m.success.mockReset();
  m.get.mockReset().mockResolvedValue({ count: 127, last_run_at: "2026-12-10T04:10:00Z", last_deleted: 3, last_bytes: 0 });
  m.post.mockReset().mockResolvedValue({ deleted: 120, bytes: 0, skipped: 7 });
});

describe("LeftoverBlobsCard", () => {
  it("shows the count and last run, cleans up and toasts the result", async () => {
    renderQ(<LeftoverBlobsCard />);
    expect(await screen.findByTestId("leftover-count")).toHaveTextContent("127 leftover records");
    expect(screen.getByTestId("leftover-stats")).toHaveTextContent("3 removed");
    fireEvent.click(screen.getByRole("button", { name: "Clean up now" }));
    await waitFor(() => expect(m.post).toHaveBeenCalledWith("/admin/blobs/leftovers/cleanup"));
    await waitFor(() => expect(m.success).toHaveBeenCalledWith("Removed 120 records · 7 kept (still in use)"));
  });

  it("renders nothing for non-admins", async () => {
    m.can.mockReturnValue(false);
    renderQ(<LeftoverBlobsCard />);
    await waitFor(() => expect(m.get).toHaveBeenCalled());
    expect(screen.queryByTestId("leftover-count")).toBeNull();
  });
});
