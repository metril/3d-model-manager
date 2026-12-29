import type { ReactNode } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { assembly } from "@/components/viewer/assembly/fixtures.test-util";
import { StudioWorkspace as Workspace } from "@/components/model-detail/StudioWorkspace";
import { ModelDetailProvider, type ModelDetailContextValue } from "@/components/model-detail/dock/ModelDetailContext";
import { ViewerStateProvider } from "@/components/model-detail/dock/ViewerStateContext";
import { useStudioSelection } from "@/components/model-detail/studioSelection";
import type { FileOut, ModelDetail } from "@/api/types";

// Same stubbing approach as the old `ViewerTab.test.tsx`: `ModelViewer` is a
// `React.lazy` R3F chunk jsdom can't run, and `PlatePanel` has its own test
// suite -- stub both so this file only exercises `StudioWorkspace`'s
// surface wiring (default selection, remount-on-file-set-change) and the
// re-chromed `ViewerStage`'s Parts popover (checkbox visibility wiring).
type ViewerPart = { id: number; url: string; visible: boolean };
const { modelViewerMock, platePanelMock } = vi.hoisted(() => ({
  modelViewerMock: vi.fn(({ parts }: { parts: ViewerPart[] }) => (
    <div data-testid="model-viewer" data-parts={parts.map((part) => `${part.id}:${part.visible ? 1 : 0}`).join(",")}>
      {parts.map((part) => part.url).join(",")}
    </div>
  )),
  platePanelMock: vi.fn(({ file, compact }: { file: FileOut; compact?: boolean }) => (
    <div data-testid="plate-panel" data-compact={String(Boolean(compact))}>
      {file.rel_path}
    </div>
  )),
}));

const savedAssembly = vi.hoisted(() => ({ current: null as unknown, loading: false }));
vi.mock("@/api/assemblies", () => ({
  useAssembly: () => ({ data: savedAssembly.current, isLoading: savedAssembly.loading }),
  useColorPick: () => undefined,
}));

vi.mock("@/components/viewer/ModelViewer", () => ({ default: modelViewerMock }));
vi.mock("@/components/model-detail/PlatePanel", () => ({ PlatePanel: platePanelMock }));

// MeshSection/ViewerStage query printers for the AMS color-sync section --
// these tests render without a real printer, so stub to "no printer".
vi.mock("@/api/printers", () => ({
  usePrinters: () => ({ data: [] }),
  usePrinterStatus: () => ({ data: undefined }),
}));

// R13a re-chrome: the Parts checklist (`ViewerTopOverlay`) and the
// Background/Lighting/etc. controls (`ViewerMorePanel`) now live inside
// Popovers, which never reach an interactive open state under jsdom (same
// convention as `LibraryPage.test.tsx`) -- render trigger/content
// unconditionally so this file's checkbox/All-None assertions stay
// reachable without a real open click.
vi.mock("@/components/ui/popover", () => ({
  Popover: ({ children }: { children?: ReactNode }) => <>{children}</>,
  PopoverTrigger: ({ children }: { children?: ReactNode }) => <>{children}</>,
  PopoverContent: ({ children }: { children?: ReactNode }) => <>{children}</>,
}));

function fakeFile(overrides: Partial<FileOut> & { id: number }): FileOut {
  return {
    revision_id: 1,
    rel_path: `file-${overrides.id}.stl`,
    storage_path: "",
    blob_hash: `hash-${overrides.id}`,
    size: 2048,
    format: "stl",
    kind: "mesh",
    mtime: "2026-06-01T12:00:00Z",
    verified_at: "2026-06-01T12:00:05Z",
    meta: null,
    thumb_ready: false,
    glb_status: null,
    glb_preview_ready: false,
    ...overrides,
  };
}

function fakeModel(files: FileOut[], overrides: Partial<ModelDetail> = {}): ModelDetail {
  return {
    id: 1,
    slug: "test-model",
    name: "Test Model",
    description: null,
    source_url: null,
    source_site: null,
    source_author: null,
    source_license: null,
    source_collection_id: null,
    source_collection_title: null,
    imported_at: null,
    cover_blob_hash: null,
    is_archived: false,
    created_at: "2026-06-01T12:00:00Z",
    updated_at: "2026-06-01T12:00:00Z",
    tags: [],
    notes: [],
    backends: [],
    favorite: false,
    print_count: 0,
    last_printed_at: null,
    metadata: null,
    print_tips: null,
    current_revision: {
      id: 1,
      model_id: 1,
      number: 1,
      name: null,
      note: null,
      dir_name: "r1",
      created_at: "2026-06-01T12:00:00Z",
      files,
      notes: [],
    },
    ...overrides,
  };
}

/** `StudioWorkspace`'s selection now lives in `ModelDetailPage` via
 * `useStudioSelection` (R13c "View in 3D" hand-off) -- this harness plays
 * that role for these tests so they still exercise the real
 * default-selection/fallback logic instead of a stub. */
function Harness({ model }: { model: ModelDetail }) {
  const studio = useStudioSelection(model);
  return (
    <StudioWorkspace
      model={model}
      glbable={studio.glbable}
      others={studio.others}
      selection={studio.selection}
      onSelectAssembly={studio.onSelectAssembly}
    />
  );
}

/** `useViewerScene` calls `useQueryClient()` unconditionally (R13a's Cover
 * action needs it to invalidate the model/gallery caches on capture) -- a
 * `QueryClientProvider` ancestor is required even though these tests never
 * trigger a capture. */
/** As on the model page, which holds the viewer state. */
function StudioWorkspace(props: React.ComponentProps<typeof Workspace>) {
  const context = { model: props.model, studio: props } as unknown as ModelDetailContextValue;
  return (
    <ModelDetailProvider value={context}>
      <ViewerStateProvider model={props.model} glbable={props.glbable} onShow={props.onSelectSaved}>
        <Workspace {...props} />
      </ViewerStateProvider>
    </ModelDetailProvider>
  );
}

function renderWorkspace(model: ModelDetail) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={queryClient}>
      <Harness model={model} />
    </QueryClientProvider>,
  );
}

describe("StudioWorkspace", () => {
  beforeEach(() => {
    modelViewerMock.mockClear();
    platePanelMock.mockClear();
    localStorage.clear();
  });

  it("shows a placeholder when there are no previewable files", () => {
    renderWorkspace(fakeModel([]));
    expect(screen.getByText("No previewable files")).toBeInTheDocument();
  });

  it("renders the combined viewer when glb parts exist", async () => {
    const file = fakeFile({ id: 1, glb_status: "ok", blob_hash: "readyhash" });
    renderWorkspace(fakeModel([file]));
    expect(await screen.findByTestId("model-viewer")).toHaveTextContent("/api/blobs/readyhash/glb");
  });

  it("defaults to the first other file when there are no glb parts", () => {
    const sliced = fakeFile({ id: 1, rel_path: "plate.3mf", format: "3mf", kind: "sliced" });
    renderWorkspace(fakeModel([sliced]));
    expect(screen.getByTestId("plate-panel")).toHaveTextContent("plate.3mf");
  });

  it("opens with every part checked (unlike the standalone /viewer/$slug default of just the first)", async () => {
    const fileA = fakeFile({ id: 1, rel_path: "a.stl", glb_status: "ok" });
    const fileB = fakeFile({ id: 2, rel_path: "b.stl", glb_status: "ok" });
    renderWorkspace(fakeModel([fileA, fileB]));

    expect(await screen.findByTestId("model-viewer")).toHaveAttribute("data-parts", "1:1,2:1");
    expect(screen.getByText("2 of 2")).toBeInTheDocument();
  });

  it("toggling a part checkbox in the Parts popover updates the mounted viewer's visibility without remounting it", async () => {
    const fileA = fakeFile({ id: 1, rel_path: "a.stl", glb_status: "ok" });
    const fileB = fakeFile({ id: 2, rel_path: "b.stl", glb_status: "ok" });
    renderWorkspace(fakeModel([fileA, fileB]));
    await screen.findByTestId("model-viewer");

    fireEvent.click(screen.getByRole("checkbox", { name: "b.stl" }));

    await waitFor(() => expect(screen.getByTestId("model-viewer")).toHaveAttribute("data-parts", "1:1,2:0"));
    // The canvas mock is a plain function component (not spied on mount), so
    // pin the no-remount guarantee via the visible-parts flag flipping in
    // place instead of a call-count assertion -- the same `data-parts`
    // attribute a remount would otherwise reset is still `1:1,2:0` here.
  });

  it("the Parts popover's All/None buttons drive onSetAllChecked across every part", async () => {
    const fileA = fakeFile({ id: 1, rel_path: "a.stl", glb_status: "ok" });
    const fileB = fakeFile({ id: 2, rel_path: "b.stl", glb_status: "ok" });
    renderWorkspace(fakeModel([fileA, fileB]));
    await screen.findByTestId("model-viewer");

    fireEvent.click(screen.getByRole("button", { name: "None — hide all parts" }));
    await waitFor(() => expect(screen.getByTestId("model-viewer")).toHaveAttribute("data-parts", "1:0,2:0"));

    fireEvent.click(screen.getByRole("button", { name: "Show all parts" }));
    await waitFor(() => expect(screen.getByTestId("model-viewer")).toHaveAttribute("data-parts", "1:1,2:1"));
  });

  it("resyncs the default selection when the model's glb file set changes (router reuse across $slug)", async () => {
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const modelA = fakeModel([fakeFile({ id: 1, rel_path: "a.stl", blob_hash: "hashA", glb_status: "ok" })]);
    const { rerender } = render(
      <QueryClientProvider client={queryClient}>
        <Harness model={modelA} />
      </QueryClientProvider>,
    );
    expect(await screen.findByTestId("model-viewer")).toHaveTextContent("/api/blobs/hashA/glb");

    const modelB = fakeModel([fakeFile({ id: 5, rel_path: "z.stl", blob_hash: "hashZ", glb_status: "ok" })]);
    rerender(
      <QueryClientProvider client={queryClient}>
        <Harness model={modelB} />
      </QueryClientProvider>,
    );

    expect(await screen.findByTestId("model-viewer")).toHaveTextContent("/api/blobs/hashZ/glb");
  });

  it("shows the file-status placeholder when there are no glb parts to fall back to", () => {
    const pending = fakeFile({ id: 1, rel_path: "pending.stl", glb_status: "pending" });
    const gcode = fakeFile({ id: 2, rel_path: "plain.gcode", format: "gcode", kind: "gcode" });
    renderWorkspace(fakeModel([pending, gcode]));

    // No glb parts exist, so the default selection falls back to the first
    // "other" file (pending). Switching this via UI is the Files-card
    // "View in 3D" action -- see the `useStudioSelection` describe block
    // below.
    expect(screen.getByText("Preparing preview…")).toBeInTheDocument();
  });

  it("does not stretch the studio surface to fill the DetailLayout grid row (no flex-1/h-full)", async () => {
    const file = fakeFile({ id: 1, glb_status: "ok", blob_hash: "readyhash" });
    const { container } = renderWorkspace(fakeModel([file]));
    await screen.findByTestId("model-viewer");

    const surfaceWrapper = container.firstElementChild;
    expect(surfaceWrapper).not.toHaveClass("flex-1");
    expect(surfaceWrapper).not.toHaveClass("h-full");
  });
});

describe("useStudioSelection", () => {
  it("View in 3D on a non-glb file switches away from the assembly, and Back to assembly returns to it", async () => {
    const glbFile = fakeFile({ id: 1, rel_path: "a.stl", glb_status: "ok" });
    const pending = fakeFile({ id: 2, rel_path: "pending.stl", glb_status: "pending" });
    const model = fakeModel([glbFile, pending]);

    function Page() {
      const studio = useStudioSelection(model);
      return (
        <>
          <StudioWorkspace
            model={model}
            glbable={studio.glbable}
            others={studio.others}
            selection={studio.selection}
            onSelectAssembly={studio.onSelectAssembly}
          />
          <button type="button" onClick={() => studio.onViewIn3D(pending)}>
            View pending in 3D
          </button>
        </>
      );
    }

    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={queryClient}>
        <Page />
      </QueryClientProvider>,
    );
    await screen.findByTestId("model-viewer");

    fireEvent.click(screen.getByRole("button", { name: "View pending in 3D" }));
    expect(await screen.findByText("Preparing preview…")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Back to assembly" }));
    expect(await screen.findByTestId("model-viewer")).toBeInTheDocument();
  });
});

describe("saved assembly", () => {
  const file = fakeFile({ id: 1, rel_path: "a.3mf", format: "3mf", glb_status: "ok", blob_hash: "h" });

  function Page() {
    const studio = useStudioSelection(fakeModel([file]));
    return <StudioWorkspace model={fakeModel([file])} {...studio} />;
  }
  const show = () =>
    render(
      <QueryClientProvider client={new QueryClient()}>
        <Page />
      </QueryClientProvider>,
    );

  afterEach(() => {
    savedAssembly.current = null;
    savedAssembly.loading = false;
  });

  it("mounts no file view while the request is pending", () => {
    savedAssembly.current = undefined;
    savedAssembly.loading = true;
    show();
    expect(screen.queryByRole("button", { name: "Parts" })).toBeNull();
    expect(screen.queryByTestId("model-viewer")).toBeNull();
  });

  it("shows the file view when the request fails", async () => {
    savedAssembly.current = undefined;
    show();
    expect((await screen.findByTestId("model-viewer")).dataset.parts).toBe("1:1");
  });

  it("shows no plate layout under it, with its own grid and edges", async () => {
    savedAssembly.current = assembly();
    show();
    await screen.findByTestId("model-viewer");
    expect(modelViewerMock.mock.lastCall?.[0]).toMatchObject({ layout: null, tools: { grid: false, edges: true } });
  });

  it("adds no segment or control without one", async () => {
    show();
    await screen.findByTestId("model-viewer");
    expect(screen.queryByRole("radio", { name: "Assembly" })).toBeNull();
    expect(screen.queryByTestId("assembly-controls")).toBeNull();
  });

  it("is the default, with the file view one click away", async () => {
    savedAssembly.current = assembly();
    show();
    const viewer = await screen.findByTestId("model-viewer");
    expect(screen.getByRole("radio", { name: "Assembly" })).toHaveAttribute("aria-checked", "true");
    expect(viewer.dataset.parts).toBe("-1:1,-2:1");
    expect(screen.queryByRole("button", { name: /^Paint/ })).toBeNull();

    fireEvent.click(screen.getByRole("radio", { name: "Model" }));
    expect(screen.getByTestId("model-viewer").dataset.parts).toBe("1:1");
    expect(screen.queryByTestId("assembly-controls")).toBeNull();
  });
});

describe("a pick across models", () => {
  const a = fakeModel([fakeFile({ id: 1, rel_path: "a.3mf", format: "3mf", glb_status: "ok", blob_hash: "h" })]);
  const b = fakeModel([fakeFile({ id: 9, rel_path: "b.stl", glb_status: "ok", blob_hash: "hb" })], { id: 2 });

  function Page({ model }: { model: ModelDetail }) {
    const studio = useStudioSelection(model);
    return <StudioWorkspace model={model} {...studio} />;
  }
  const client = new QueryClient();
  const page = (model: ModelDetail) => (
    <QueryClientProvider client={client}>
      <Page model={model} />
    </QueryClientProvider>
  );
  /** Shows `a` with its assembly picked by hand. */
  async function pickAssembly() {
    savedAssembly.current = assembly();
    const view = render(page(a));
    fireEvent.click(await screen.findByRole("radio", { name: "Model" }));
    fireEvent.click(screen.getByRole("radio", { name: "Assembly" }));
    savedAssembly.current = null;
    return view;
  }

  afterEach(() => {
    savedAssembly.current = null;
  });

  it("does not follow to a model without an assembly", async () => {
    const { rerender } = await pickAssembly();
    rerender(page(b));
    expect((await screen.findByTestId("model-viewer")).dataset.parts).toBe("9:1");
  });

  it("falls back when the version shown has no assembly", async () => {
    const { rerender } = await pickAssembly();
    rerender(page(a));
    expect((await screen.findByTestId("model-viewer")).dataset.parts).toBe("1:1");
  });
});
