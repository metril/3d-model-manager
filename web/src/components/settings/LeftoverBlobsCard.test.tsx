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
vi.mock("@tanstack/react-router", () => ({ Link: ({ children }: { children: React.ReactNode }) => <a href="#schedules">{children}</a> }));

const SCHED = {
  timezone: { timezone: "", effective: "America/New_York", server_default: "America/New_York" },
  jobs: [{ id: "blob_sweep", enabled: true, next_run: "2026-12-12T09:10:00Z", fields: [{ key: "keep_hours", value: 24 }] }],
};

beforeEach(() => {
  m.can.mockReset().mockReturnValue(true);
  m.success.mockReset();
  m.get.mockReset().mockImplementation((url: string) =>
    Promise.resolve(
      url.includes("schedules")
        ? SCHED
        : { count: 127, ready: 100, recent: 27, last_run_at: "2026-12-10T04:10:00Z", last_deleted: 3, last_bytes: 0 },
    ),
  );
  m.post.mockReset().mockResolvedValue({ deleted: 120, bytes: 0, skipped: 7 });
});

describe("LeftoverBlobsCard", () => {
  it("shows counts, the next run and keep time, cleans up and toasts the result", async () => {
    renderQ(<LeftoverBlobsCard />);
    expect(await screen.findByTestId("leftover-count")).toHaveTextContent("127 leftover records");
    expect(screen.getByTestId("leftover-split")).toHaveTextContent("100 ready to remove · 27 too recent");
    expect(screen.getByTestId("leftover-stats")).toHaveTextContent("3 removed");
    await waitFor(() => expect(screen.getByTestId("leftover-next")).toHaveTextContent("(America/New_York)"));
    expect(screen.getByTestId("leftover-next")).toHaveTextContent("keeps records for 24 h");
    expect(screen.getByRole("link", { name: "Edit schedule" })).toBeInTheDocument();
    expect(document.body.textContent).not.toContain("04:10 ");
    fireEvent.click(screen.getByRole("button", { name: "Clean up now" }));
    await waitFor(() => expect(m.post).toHaveBeenCalledWith("/admin/blobs/leftovers/cleanup"));
    await waitFor(() => expect(m.success).toHaveBeenCalledWith("Removed 120 records · 7 kept (still in use)"));
  });

  it("says the schedule is off", async () => {
    m.get.mockImplementation((url: string) =>
      Promise.resolve(
        url.includes("schedules")
          ? { ...SCHED, jobs: [{ ...SCHED.jobs[0], enabled: false, next_run: null }] }
          : { count: 1, ready: 1, recent: 0, last_run_at: null, last_deleted: 0, last_bytes: 0 },
      ),
    );
    renderQ(<LeftoverBlobsCard />);
    await waitFor(() => expect(screen.getByTestId("leftover-next")).toHaveTextContent("Scheduled cleanup is off"));
  });

  it("renders nothing for non-admins", async () => {
    m.can.mockReturnValue(false);
    renderQ(<LeftoverBlobsCard />);
    expect(screen.queryByTestId("leftover-count")).toBeNull();
  });

  it("does not poll the admin endpoints for a non-admin", async () => {
    m.can.mockReturnValue(false);
    renderQ(<LeftoverBlobsCard />);
    await new Promise((r) => setTimeout(r, 50));
    expect(m.get).not.toHaveBeenCalled();
  });

  it("shows an invalid keep setting and blocks the cleanup", async () => {
    m.get.mockImplementation((url: string) =>
      Promise.resolve(
        url.includes("schedules")
          ? SCHED
          : { count: 5, ready: 5, recent: 0, last_run_at: null, last_deleted: 0, last_bytes: 0, error: "keep_hours 0 is outside 12 to 2160" },
      ),
    );
    renderQ(<LeftoverBlobsCard />);
    expect(await screen.findByTestId("leftover-error")).toHaveTextContent("keep_hours 0");
    expect(screen.getByRole("button", { name: "Clean up now" })).toBeDisabled();
  });
});
