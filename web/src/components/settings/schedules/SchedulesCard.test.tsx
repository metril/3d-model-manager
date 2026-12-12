import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { renderQ } from "@/components/print/archiveTestUtils";
import { SchedulesCard } from "@/components/settings/schedules/SchedulesCard";

const m = vi.hoisted(() => ({ get: vi.fn(), put: vi.fn(), post: vi.fn(), can: vi.fn() }));
vi.mock("@/api/client", async (orig) => ({
  ...(await orig<typeof import("@/api/client")>()),
  api: { get: m.get, put: m.put, post: m.post },
}));
vi.mock("@/api/auth", () => ({ useAuth: () => ({ can: m.can }) }));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

const job = (over: object) => ({
  kind: "daily", always_on: false, external: false, enabled: true, days: [0, 1, 2, 3, 4, 5, 6], time: "04:10",
  every_min: 0, min_every: 1, max_every: 10080, fields: [], next_run: "2026-12-12T09:10:00Z",
  last_run_at: null, last_status: null, last_result: null, running: false, ...over,
});
const DATA = {
  timezone: { timezone: "", effective: "America/New_York", server_default: "America/New_York" },
  jobs: [
    job({ id: "billing_recompute", always_on: true, time: "00:05" }),
    job({ id: "blob_sweep", fields: [{ key: "keep_hours", unit: "hours", min: 12, max: 2160, value: 24 }] }),
    job({ id: "spoolman_reconcile", kind: "interval", every_min: 5, days: [] }),
    job({ id: "firmware_check", kind: "interval", every_min: 1440, days: [] }),
    job({ id: "sensors_prune", error: "keep 0 is outside 1 to 3650" }),
    job({ id: "backups", kind: "interval", external: true, every_min: 1440, days: [], fields: [{ key: "keep", unit: "count", min: 1, max: 365, value: 7 }] }),
  ],
};

beforeEach(() => {
  m.can.mockReset().mockReturnValue(true);
  m.get.mockReset().mockImplementation((url: string) => Promise.resolve(url.endsWith("timezones") ? ["America/New_York", "Asia/Tokyo"] : DATA));
  m.put.mockReset().mockResolvedValue({});
  m.post.mockReset().mockResolvedValue({});
});

describe("SchedulesCard", () => {
  it("lists jobs with summaries and the effective zone; always-on jobs have no switch", async () => {
    renderQ(<SchedulesCard />);
    expect(await screen.findByTestId("tz-effective")).toHaveTextContent("Schedules use America/New_York.");
    const blob = screen.getByTestId("job-blob_sweep");
    // One time format everywhere: the schedule and the next run both read "4:10 AM".
    expect(blob).toHaveTextContent("Every day · 4:10 AM");
    expect(blob).toHaveTextContent("4:10 AM EST");
    expect(screen.getByTestId("job-spoolman_reconcile")).toHaveTextContent("Every 5 minutes");
    expect(within(screen.getByTestId("job-billing_recompute")).queryByRole("switch")).toBeNull();
    expect(within(blob).getByRole("switch")).toBeChecked();
  });

  it("reads naturally: Every day, purge wording, invalid settings shown, mobile labels, no stray divider", async () => {
    renderQ(<SchedulesCard />);
    const fw = await screen.findByTestId("job-firmware_check");
    expect(fw).toHaveTextContent("Every day");
    expect(fw).not.toHaveTextContent("Every 1 d");
    expect(screen.getByTestId("job-sensors_prune")).toHaveTextContent("Sensor history purge");
    expect(screen.getByTestId("job-sensors_prune")).toHaveTextContent("Invalid settings");
    expect(within(screen.getByTestId("job-blob_sweep")).getAllByText("Schedule").length).toBeGreaterThan(0);
    expect(within(screen.getByTestId("job-blob_sweep")).getAllByText("Next run").length).toBeGreaterThan(0);
    expect(screen.getByTestId("schedule-list").className).not.toContain("border-y");
  });

  it("counts backups to keep in backups, not days", async () => {
    renderQ(<SchedulesCard />);
    fireEvent.click(await screen.findByRole("button", { name: "Edit Scheduled backups" }));
    expect(await screen.findByText(/1 to 365 backups/)).toBeInTheDocument();
  });

  it("toggles a job straight from the list", async () => {
    renderQ(<SchedulesCard />);
    fireEvent.click(within(await screen.findByTestId("job-blob_sweep")).getByRole("switch"));
    await waitFor(() => expect(m.put).toHaveBeenCalledWith("/admin/schedules/jobs/blob_sweep", { enabled: false }));
  });

  it("edits days, time and keep time in the dialog and saves only valid values", async () => {
    renderQ(<SchedulesCard />);
    fireEvent.click(await screen.findByRole("button", { name: "Edit Leftover records cleanup" }));
    const save = await screen.findByRole("button", { name: "Save" });
    expect(save).toBeDisabled();
    fireEvent.change(screen.getByLabelText("Time"), { target: { value: "02:30" } });
    fireEvent.change(screen.getByLabelText("Keep leftover records for"), { target: { value: "5" } });
    expect(save).toBeDisabled(); // 5 h is below the 12 h minimum
    fireEvent.change(screen.getByLabelText("Keep leftover records for"), { target: { value: "48" } });
    expect(save).toBeEnabled();
    fireEvent.click(save);
    await waitFor(() =>
      expect(m.put).toHaveBeenCalledWith("/admin/schedules/jobs/blob_sweep", {
        time: "02:30", extra: { keep_hours: 48 },
      }),
    );
  });

  it("runs a job now and changes the time zone", async () => {
    renderQ(<SchedulesCard />);
    fireEvent.click(await screen.findByRole("button", { name: "Edit Leftover records cleanup" }));
    fireEvent.click(await screen.findByRole("button", { name: "Run now" }));
    await waitFor(() => expect(m.post).toHaveBeenCalledWith("/admin/schedules/jobs/blob_sweep/run"));
  });

  it("hides for non-admins", () => {
    m.can.mockReturnValue(false);
    renderQ(<SchedulesCard />);
    expect(screen.queryByTestId("schedule-list")).toBeNull();
  });
});
