import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { RouterProvider, createMemoryHistory, createRootRoute, createRouter } from "@tanstack/react-router";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { FileOut, ModelDetail, ModelSummary } from "@/api/types";
import { ModelPreviewPane } from "@/components/gallery/ModelPreviewPane";
import { ModelHeader } from "@/components/model-detail/ModelHeader";
import { OpenInSlicerButton } from "@/components/model-detail/OpenInSlicerButton";
import { TooltipProvider } from "@/components/ui/tooltip";

const { getMock, postMock, assignMock, openMock } = vi.hoisted(() => ({
  getMock: vi.fn(),
  postMock: vi.fn(),
  assignMock: vi.fn(),
  openMock: vi.fn(),
}));
vi.mock("@/api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/client")>();
  return { ...actual, api: { ...actual.api, get: getMock, post: postMock } };
});
vi.mock("sonner", () => ({ toast: Object.assign(vi.fn(), { success: vi.fn(), error: vi.fn(), warning: vi.fn() }) }));

function file(id: number, rel_path: string, format: FileOut["format"]): FileOut {
  return {
    id, revision_id: 1, rel_path, storage_path: `/${rel_path}`, blob_hash: `h${id}`, size: 1, format, kind: "mesh",
    mtime: null, verified_at: "2026-10-30T00:00:00Z", meta: null, thumb_ready: false, glb_status: null, glb_preview_ready: false,
  };
}
const STEP = file(1, "a.step", "step");
const IGES = file(3, "c.iges", "iges");

function detail(files: FileOut[]) {
  return {
    id: 1, slug: "m", name: "M", description: "", source_url: null, source_site: null, source_author: null,
    is_archived: false, created_at: "2026-06-01T12:00:00Z", updated_at: "2026-06-01T12:00:00Z", tags: [], notes: [],
    backends: [], favorite: false, print_count: 0, last_printed_at: null, category: null, metadata: null,
    current_revision: { id: 1, files },
  } as unknown as ModelDetail;
}
const summary = {
  id: 1, slug: "m", name: "M", cover: null, formats: ["step"], file_count: 1, favorite: false, tags: [], category: null,
  source_site: null, print_time_s: null, updated_at: "2026-06-01T12:00:00Z", best_slicer_file: STEP, printable_file: null,
} as unknown as ModelSummary;

function mockGet({ enabled = true, files = [STEP], features }: { enabled?: boolean; files?: FileOut[]; features?: Promise<unknown> } = {}) {
  getMock.mockImplementation((path: string) => {
    if (path === "/auth/me") return Promise.resolve({ id: 1, role: "admin", permissions: ["printers:print"] });
    if (path === "/features")
      return features ?? Promise.resolve({ orcaslicer_configured: enabled, slicer_configured: true, printer_enabled: false });
    if (path === "/models/m") return Promise.resolve(detail(files));
    if (path === "/orcaslicer/session") return Promise.resolve(undefined);
    return Promise.resolve([]);
  });
}

function wrap(ui: React.ReactNode) {
  const root = createRootRoute({ component: () => <>{ui}</> });
  const router = createRouter({ routeTree: root, history: createMemoryHistory({ initialEntries: ["/"] }) });
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <TooltipProvider>
        <RouterProvider router={router as never} />
      </TooltipProvider>
    </QueryClientProvider>,
  );
}
const preview = () => wrap(<ModelPreviewPane model={summary} onClose={() => {}} />);
const header = (files: FileOut[] = [STEP]) =>
  wrap(<ModelHeader model={detail(files)} editMode={false} onToggleEditMode={() => {}} onOpenRelocate={() => {}} />);
const menu = (name: string) => fireEvent.pointerDown(screen.getByRole("button", { name }), { button: 0 });
// The first render of a file, on a busy machine, takes longer than the usual
// one second: wait nearly as long as the test itself may take.
const builtin = () => screen.findByRole("button", { name: /^Open .+ in OrcaSlicer$/ }, { timeout: 4500 });

beforeEach(() => {
  for (const m of [getMock, postMock, assignMock, openMock]) m.mockReset();
  openMock.mockReturnValue({});
  vi.stubGlobal("open", openMock);
  localStorage.clear();
  Object.defineProperty(window, "location", { value: { ...window.location, assign: assignMock }, writable: true });
});

describe.each([
  ["library preview", preview],
  ["model header", () => header()],
])("%s slicer button", (_name, show) => {
  it("is a single built-in button when enabled", async () => {
    mockGet();
    show();
    await builtin();
    expect(screen.getAllByText("Open in OrcaSlicer")).toHaveLength(1);
    expect(screen.queryByRole("button", { name: "Choose slicer" })).toBeNull();
  });

  it("falls back to the desktop button when OrcaSlicer is off", async () => {
    mockGet({ enabled: false });
    show();
    expect(await screen.findByText(/Open in OrcaSlicer \(this computer\)|Slice…/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Choose slicer" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "OrcaSlicer options" })).toBeNull();
  });
});

describe("desktop section", () => {
  it("opens the desktop file with the picked scheme", async () => {
    // built-in gets the step file; the desktop apps get the preferred 3mf-first pick
    const stp = file(4, "z.stp", "stp" as FileOut["format"]);
    mockGet({ files: [stp, STEP] });
    postMock.mockResolvedValue({ url: "http://t/dl?x=1" });
    preview();
    await builtin();
    menu("OrcaSlicer options");
    expect(await screen.findByText("On this computer")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("menuitem", { name: "PrusaSlicer" }));
    await waitFor(() => expect(postMock).toHaveBeenCalledWith("/files/1/slicer-link"));
    await waitFor(() => expect(assignMock).toHaveBeenCalledWith("prusaslicer://open?file=" + encodeURIComponent("http://t/dl?x=1")));
  });

  it("keeps the built-in main click and label after a desktop pick", async () => {
    localStorage.setItem("tdmm.lastSlicer", "prusaslicer");
    mockGet();
    postMock.mockReturnValue(new Promise(() => {}));
    preview();
    fireEvent.click(await builtin());
    expect(screen.getAllByText("Open in OrcaSlicer")).toHaveLength(1);
    await waitFor(() => expect(openMock).toHaveBeenCalled());
  });
});

it("unopenable format falls back to the desktop button", async () => {
  mockGet({ files: [IGES] });
  wrap(<ModelPreviewPane model={{ ...summary, best_slicer_file: IGES }} onClose={() => {}} />);
  expect(await screen.findByRole("button", { name: "Open c.iges in OrcaSlicer (this computer)" })).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "OrcaSlicer options" })).toBeNull();
});

it("model page: Slice is a plain button beside the built-in one", async () => {
  mockGet();
  header();
  await builtin();
  expect(await screen.findByRole("button", { name: "Slice…" })).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Choose slicer" })).toBeNull();
});

it("model page: Slice stays a split button without OrcaSlicer", async () => {
  mockGet({ enabled: false });
  header();
  await screen.findByRole("button", { name: "Slice" });
  menu("Choose slicer");
  expect(await screen.findByRole("menuitem", { name: "Open in OrcaSlicer (this computer)" })).toBeInTheDocument();
  expect(screen.getByRole("menuitem", { name: "Open in Bambu Studio" })).toBeInTheDocument();
});

it("desktop icon button says it opens on this computer", async () => {
  mockGet();
  wrap(<OpenInSlicerButton file={STEP} />);
  const button = await screen.findByRole("button", { name: "Open a.step in OrcaSlicer (this computer)" });
  fireEvent.focus(button);
  expect(await screen.findByRole("tooltip")).toHaveTextContent("Open in OrcaSlicer (this computer)");
});

it("shows no desktop button while the setting loads", async () => {
  let resolve: (v: unknown) => void = () => {};
  mockGet({ features: new Promise((r) => (resolve = r)) });
  preview();
  expect(await screen.findByTestId("slicer-pending")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Choose slicer" })).toBeNull();
  resolve({ orcaslicer_configured: true });
  await builtin();
  expect(screen.queryByTestId("slicer-pending")).toBeNull();
});
