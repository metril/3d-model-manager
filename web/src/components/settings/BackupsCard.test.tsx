import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { BackupsCard } from "@/components/settings/BackupsCard";

const { getMock, putMock } = vi.hoisted(() => ({ getMock: vi.fn(), putMock: vi.fn() }));
vi.mock("@/api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/client")>();
  return { ...actual, api: { ...actual.api, get: getMock, put: putMock } };
});
vi.mock("@/api/auth", () => ({ useAuth: () => ({ can: () => true }) }));

const ops = (hours: number) => ({
  backup_enabled: true,
  backup_interval_hours: hours,
  git_provider: null,
  git_base_url: null,
  git_repo: null,
  git_branch: "main",
  git_token_set: false,
});

describe("BackupsCard", () => {
  beforeEach(() => {
    getMock.mockReset().mockImplementation((path: string) =>
      Promise.resolve(path === "/settings/ops" ? ops(12) : []),
    );
  });

  it("seeds the draft once: a refetch does not clobber in-progress edits", async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <BackupsCard />
      </QueryClientProvider>,
    );
    const input = (await screen.findByLabelText("Interval (hours)")) as HTMLInputElement;
    await vi.waitFor(() => expect(input.value).toBe("12"));
    fireEvent.change(input, { target: { value: "6" } });
    expect(input.value).toBe("6");

    getMock.mockImplementation((path: string) => Promise.resolve(path === "/settings/ops" ? ops(48) : []));
    await act(async () => {
      await qc.refetchQueries();
    });
    expect(input.value).toBe("6");
  });

  it("saves only the backup fields that were edited, so a stale form cannot undo a Schedules change", async () => {
    putMock.mockReset().mockResolvedValue(ops(12));
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(<QueryClientProvider client={qc}><BackupsCard /></QueryClientProvider>);
    const input = (await screen.findByLabelText("Interval (hours)")) as HTMLInputElement;
    await vi.waitFor(() => expect(input.value).toBe("12"));
    // Schedules turned scheduled backups off meanwhile; our untouched draft adopts it.
    qc.setQueryData(["settings", "ops"], { ...ops(12), backup_enabled: false });
    await vi.waitFor(() => expect(screen.getByRole("switch", { name: "Scheduled backups" })).not.toBeChecked());
    fireEvent.change(input, { target: { value: "6" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await vi.waitFor(() => expect(putMock).toHaveBeenCalled());
    const body = putMock.mock.calls[0][1];
    expect(body.backup_interval_hours).toBe(6);
    expect("backup_enabled" in body).toBe(false);
  });
});

describe("BackupsCard git push", () => {
  const run = {
    id: 1, kind: "manual", status: "ok", size_bytes: 1, location: "backups/x", git_pushed: true,
    git_dump_skipped: true, error: null, created_by_user_id: 1, created_at: "2026-01-01T00:00:00Z", finished_at: null,
  };

  it("flags a push that left out the database and saves the dump toggle", async () => {
    getMock.mockReset().mockImplementation((path: string) =>
      Promise.resolve(
        path === "/settings/ops" ? { ...ops(12), git_provider: "github", git_push_dump: true } : [run],
      ),
    );
    putMock.mockReset().mockResolvedValue(ops(12));
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(<QueryClientProvider client={qc}><BackupsCard /></QueryClientProvider>);
    expect(await screen.findByText("Settings only")).toBeInTheDocument();
    expect(screen.queryByText("Pushed")).not.toBeInTheDocument();
    fireEvent.click(await screen.findByRole("switch", { name: "Push the database dump" }));
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await vi.waitFor(() => expect(putMock).toHaveBeenCalled());
    expect(putMock.mock.calls[0][1]).toMatchObject({ git_push_dump: false });
  });
});
