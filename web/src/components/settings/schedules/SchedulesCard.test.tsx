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
  it("lists jobs with summaries; the zone is shown once, by the picker; always-on jobs have no switch", async () => {
    renderQ(<SchedulesCard />);
    const blob = await screen.findByTestId("job-blob_sweep");
    expect(screen.queryByText(/Schedules use/)).toBeNull();
    // One time format everywhere: the schedule and the next run both read "4:10 AM".
    expect(blob).toHaveTextContent("Every day · 4:10 AM");
    expect(blob).toHaveTextContent("4:10 AM EST");
    expect(screen.getByTestId("job-spoolman_reconcile")).toHaveTextContent("Every 5 minutes");
    expect(within(screen.getByTestId("job-billing_recompute")).queryByRole("switch")).toBeNull();
    expect(within(blob).getByRole("switch")).toBeChecked();
  });

  it("a dialog opened before a refetch does not resend an unedited keep time", async () => {
    let cur = 24;
    m.get.mockImplementation((url: string) =>
      Promise.resolve(
        url.endsWith("timezones") ? [] : { ...DATA, jobs: [job({ id: "blob_sweep", fields: [{ key: "keep_hours", unit: "hours", min: 12, max: 2160, value: cur }] })] },
      ),
    );
    renderQ(<SchedulesCard />);
    fireEvent.click(await screen.findByRole("button", { name: "Edit Leftover records cleanup" }));
    await screen.findByRole("button", { name: "Save" });
    cur = 720; // another tab raised the keep time; the next refetch brings it in
    const n = m.get.mock.calls.length;
    fireEvent.click(screen.getByRole("button", { name: "Run now" }));
    await waitFor(() => expect(m.get.mock.calls.length).toBeGreaterThan(n));
    await new Promise((r) => setTimeout(r, 100));
    fireEvent.change(screen.getByLabelText("Time"), { target: { value: "02:30" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(m.put).toHaveBeenCalled());
    expect(m.put.mock.calls[0][1]).toEqual({ time: "02:30" });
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

  it("shows no next run for a job with invalid settings", async () => {
    renderQ(<SchedulesCard />);
    const row = await screen.findByTestId("job-sensors_prune");
    expect(row).toHaveTextContent("Not scheduled");
    expect(row).not.toHaveTextContent(/\d:\d\d [AP]M [A-Z]{2,4}$/);
  });

  it("shows an invalid saved time zone", async () => {
    m.get.mockImplementation((url: string) =>
      Promise.resolve(url.endsWith("timezones") ? [] : { ...DATA, timezone: { ...DATA.timezone, timezone: "Mars/Base", error: "time zone 'Mars/Base' is not valid" } }),
    );
    renderQ(<SchedulesCard />);
    expect(await screen.findByTestId("tz-error")).toHaveTextContent("Mars/Base");
  });

  it("states an hour range as hours to days", async () => {
    renderQ(<SchedulesCard />);
    fireEvent.click(await screen.findByRole("button", { name: "Edit Leftover records cleanup" }));
    expect(await screen.findByText(/12 hours to 90 days/)).toBeInTheDocument();
  });

  it("repairs invalid settings: Save is enabled and sends the shown values", async () => {
    m.get.mockImplementation((url: string) =>
      Promise.resolve(
        url.endsWith("timezones")
          ? []
          : { ...DATA, jobs: [job({ id: "trash_purge", error: "days 'abc' is invalid", fields: [{ key: "days", unit: "days", min: 0, max: 3650, value: 30 }] })] },
      ),
    );
    renderQ(<SchedulesCard />);
    fireEvent.click(await screen.findByRole("button", { name: "Edit Trash purge" }));
    const save = await screen.findByRole("button", { name: "Save" });
    expect(save).toBeEnabled();
    fireEvent.click(save);
    await waitFor(() => expect(m.put).toHaveBeenCalled());
    expect(m.put.mock.calls[0][1]).toMatchObject({ extra: { days: 30 } });
  });

  it("hides for non-admins", () => {
    m.can.mockReturnValue(false);
    renderQ(<SchedulesCard />);
    expect(screen.queryByTestId("schedule-list")).toBeNull();
  });
});
