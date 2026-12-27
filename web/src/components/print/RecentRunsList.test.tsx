import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render as rtlRender, screen, waitFor } from "@testing-library/react";
import type { ReactElement } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { ArchiveOut } from "@/api/types";
import { RecentRunsList } from "@/components/print/RecentRunsList";
import { totalGrams } from "@/lib/totalGrams";

vi.mock("@/components/tags/EntityTags", () => ({ EntityTags: () => null }));
vi.mock("@/components/tags/TagFilter", async (orig) => ({
  ...(await orig<typeof import("@/components/tags/TagFilter")>()),
  TagFilter: () => null,
}));
vi.mock("@/components/print/SourceFiles", () => ({ SourceFiles: () => null }));
vi.mock("@/api/auth", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/api/auth")>()),
  useAuth: () => ({ data: meBox.current, can: () => false }),
}));
vi.mock("@/api/client", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/api/client")>()),
  api: { post: postMock, patch: vi.fn() },
}));

const { postMock, meBox, archiveDataBox } = vi.hoisted(() => ({
  postMock: vi.fn(),
  meBox: { current: { id: 1, role: "member", permissions: [], printer_access: {} } as unknown },
  archiveDataBox: { current: undefined as ArchiveOut | undefined },
}));

vi.mock("@/api/archives", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/api/archives")>()),
  useArchive: () => ({ data: archiveDataBox.current }),
}));

// `RecentRunsList` renders `RunDetailSheet`, which (P5 Task 11) now also
// renders the shared `PrintDialog` for its Reprint button -- that's a real
// react-query consumer with no `QueryClientProvider` in this file's render
// tree, so it's stubbed out here (unit-tested on its own in
// `PrintDialog.test.tsx`).
vi.mock("@/components/print/ArchiveExtras", () => ({
  ArchiveEditor: ({ canWrite, canOverride, isAdmin }: { canWrite: boolean; canOverride: boolean; isAdmin: boolean }) => (
    <div data-testid="archive-editor">{`${canWrite}/${canOverride}/${isAdmin}`}</div>
  ),
  PhotoGallery: () => null,
}));
vi.mock("@/components/print/ArchiveToolpath", () => ({ ArchiveToolpath: () => null }));
vi.mock("@/components/print/TimelapseEditorDialog", () => ({ TimelapseEditorDialog: () => null }));
vi.mock("@/components/print/PrintDialog", () => ({ PrintDialog: () => null }));

const render = (ui: ReactElement) =>
  rtlRender(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>{ui}</QueryClientProvider>);

function run(overrides: Partial<ArchiveOut> = {}): ArchiveOut {
  return {
    id: 1,
    print_job_id: 10,
    printer_id: 1,
    printer_name: "Bambu A1",
    origin: "app",
    subtask_name: "dragon.gcode.3mf",
    model_id: 7,
    model_slug: "articulated-dragon",
    model_name: "Articulated Dragon",
    revision_id: 2,
    result: "completed",
    duration_s: 3600,
    est_filament: [{ grams: 20 }, { grams: 5 }],
    plate: 1,
    fetch_state: "done",
    fetch_error: null,
    has_thumbnail: false,
    has_file: true,
    has_snapshot: false,
    has_timelapse: false,
    media_note: null,
    started_at: "2026-10-22T09:00:00Z",
    finished_at: "2026-10-22T10:00:00Z",
    created_at: "2026-10-22T10:00:00Z",
    created_by_user_id: 1,
    run: {
      id: 55,
      model_id: 7,
      print_job_id: 10,
      source: "printer",
      quality: null,
      failure_reason: null,
      filament_cost: null,
      machine_cost: null,
      energy_kwh: null,
      energy_cost: null,
      wear_cost: null,
      total_cost: 1.25,
      created_by_user_id: 1,
      printed_at: "2026-10-22T10:00:00Z",
      printer_name: "Bambu A1",
      filament: null,
      filament_g: 18,
      result: "success",
      duration_min: 60,
      notes: null,
      created_at: "2026-10-22T10:00:00Z",
      material_id: null,
      material: null,
      model_slug: null,
      model_name: null,
    },
    ...overrides,
  };
}

beforeEach(() => {
  postMock.mockReset().mockResolvedValue({});
  meBox.current = { id: 1, role: "member", permissions: [], printer_access: {} };
  archiveDataBox.current = undefined;
});

describe("totalGrams", () => {
  it("sums per-tray estimates when present", () => {
    expect(totalGrams(run())).toBe(25);
  });

  it("falls back to the graded run's filament_g otherwise", () => {
    expect(totalGrams(run({ est_filament: null }))).toBe(18);
  });
});

describe("RecentRunsList", () => {
  it("shows an empty state with no runs", () => {
    render(<RecentRunsList runs={[]} />);
    expect(screen.getByText("No print runs yet.")).toBeInTheDocument();
  });

  it("renders name, printer, grams, and cost", () => {
    render(<RecentRunsList runs={[run()]} />);

    expect(screen.getByText("Articulated Dragon")).toBeInTheDocument();
    expect(screen.getByText("Bambu A1")).toBeInTheDocument();
    expect(screen.getByText("25 g")).toBeInTheDocument();
    expect(screen.getByText("1.25")).toBeInTheDocument();
  });

  it("limits the rows shown to `limit`", () => {
    render(<RecentRunsList runs={[run({ id: 1 }), run({ id: 2, model_name: "Second" })]} limit={1} />);

    expect(screen.getByText("Articulated Dragon")).toBeInTheDocument();
    expect(screen.queryByText("Second")).not.toBeInTheDocument();
  });

  it("hides the rating buttons from people who cannot rate the run", () => {
    meBox.current = { id: 2, role: "member", permissions: [], printer_access: {} };
    render(<RecentRunsList runs={[run()]} />);

    expect(screen.queryByRole("button", { name: "Good" })).not.toBeInTheDocument();
  });

  it("shows a rated run as one chip instead of both buttons", () => {
    render(<RecentRunsList runs={[run({ user_verdict: "good" })]} />);

    expect(screen.getByRole("button", { name: "Rating: Good. Change it" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Bad" })).not.toBeInTheDocument();
  });

  it("clicking Good posts the archive verdict without opening the row", async () => {
    render(<RecentRunsList runs={[run()]} />);

    fireEvent.click(screen.getByRole("button", { name: "Good" }));

    await waitFor(() => expect(postMock).toHaveBeenCalledExactlyOnceWith("/archives/1/verdict", { verdict: "good", source: "card" }));
    expect(screen.queryByText("Archived print run")).not.toBeInTheDocument();
  });

  it("clicking a row opens the RunDetailSheet", async () => {
    archiveDataBox.current = run();
    render(<RecentRunsList runs={[run()]} />);

    fireEvent.click(screen.getByText("Articulated Dragon"));

    expect(await screen.findByText("Archived print run")).toBeInTheDocument();
  });
});

describe("RecentRunsList deleted printer", () => {
  it("names a deleted printer's run as deleted", () => {
    render(<RecentRunsList runs={[run({ printer_id: null })]} />);
    expect(screen.getAllByText("Bambu A1 (deleted)").length).toBeGreaterThan(0);
  });
});
