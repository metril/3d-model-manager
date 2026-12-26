import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createMemoryHistory, createRootRoute, createRoute, createRouter, RouterProvider } from "@tanstack/react-router";
import { TooltipProvider } from "@/components/ui/tooltip";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ModelRow } from "@/components/gallery/ModelRow";
import type { ModelSummary } from "@/api/types";

const { patchMock, getMock } = vi.hoisted(() => ({
  patchMock: vi.fn().mockResolvedValue({}),
  getMock: vi.fn((path: string) => Promise.resolve(path === "/tags" ? [] : {})),
}));

vi.mock("@/api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/client")>();
  return {
    ...actual,
    api: { ...actual.api, patch: patchMock, get: getMock },
  };
});

const MODEL: ModelSummary = {
  id: 1,
  slug: "articulated-dragon",
  name: "Articulated Dragon",
  description: null,
  tags: ["fantasy", "dragon"],
  updated_at: "2026-06-01T12:00:00Z",
  created_at: "2026-05-01T12:00:00Z",
  file_count: 3,
  formats: ["stl", "3mf"],
  cover: null,
  render_url: null,
  print_time_s: null,
  has_sliced: false,
  source_site: null,
  source_collection_id: null,
  source_collection_title: null,
  favorite: false,
  dims_mm: null,
  best_slicer_file: null,
  printable_file: null,
};

function renderRow(
  model: ModelSummary,
  rowProps: {
    selected?: boolean;
    onSelectChange?: (id: number, next: boolean) => void;
    index?: number;
    onModifiedClick?: (event: React.MouseEvent, index: number) => void;
    onOpen?: (model: ModelSummary) => void;
    onDelete?: (model: ModelSummary) => void;
  } = {},
) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const rootRoute = createRootRoute();
  const rowRoute = createRoute({
    getParentRoute: () => rootRoute,
    path: "/",
    component: () => (
      <ul className="@container/files">
        <ModelRow model={model} {...rowProps} />
      </ul>
    ),
  });
  const detailRoute = createRoute({ getParentRoute: () => rootRoute, path: "/models/$slug", component: () => null });
  const router = createRouter({
    routeTree: rootRoute.addChildren([rowRoute, detailRoute]),
    history: createMemoryHistory({ initialEntries: ["/"] }),
  });
  return {
    router,
    ...render(
      <QueryClientProvider client={queryClient}>
        <TooltipProvider>
          <RouterProvider router={router} />
        </TooltipProvider>
      </QueryClientProvider>,
    ),
  };
}

beforeEach(() => {
  patchMock.mockClear();
  getMock.mockClear();
});

describe("ModelRow", () => {
  it("renders name, tags, file count, and updated date", async () => {
    renderRow(MODEL);

    expect(await screen.findByText("Articulated Dragon")).toBeInTheDocument();
    expect(screen.getByText("fantasy, dragon")).toBeInTheDocument();
    expect(screen.getByText("3 files")).toBeInTheDocument();
    expect(screen.getByTitle(/Updated/)).toBeInTheDocument();
  });

  it("shows a category badge when the model has one", async () => {
    renderRow({ ...MODEL, category: { id: 1, name: "Miniatures", color: "red", model_count: 1 } });

    expect(await screen.findByText("Miniatures")).toBeInTheDocument();
  });

  it("renders no category badge when the model has none", async () => {
    renderRow(MODEL);

    await screen.findByText("Articulated Dragon");
    expect(screen.queryByText("Miniatures")).not.toBeInTheDocument();
  });

  it("always mounts a select checkbox and calls onSelectChange without navigating", async () => {
    const onSelectChange = vi.fn();
    const { router } = renderRow(MODEL, { selected: false, onSelectChange });

    const checkbox = await screen.findByRole("checkbox", { name: "Select Articulated Dragon" });
    fireEvent.click(checkbox);

    expect(onSelectChange).toHaveBeenCalledExactlyOnceWith(1, true);
    expect(router.state.location.pathname).toBe("/");
  });

  it("renders the checkbox as checked when selected", async () => {
    renderRow(MODEL, { selected: true, onSelectChange: vi.fn() });

    expect(await screen.findByRole("checkbox", { name: "Select Articulated Dragon" })).toBeChecked();
  });

  it("clicking the star PATCHes the toggled favorite value without navigating", async () => {
    const { router } = renderRow(MODEL);

    fireEvent.click(await screen.findByRole("button", { name: "Add to favorites" }));

    await waitFor(() =>
      expect(patchMock).toHaveBeenCalledExactlyOnceWith("/models/articulated-dragon", { favorite: true }),
    );
    expect(router.state.location.pathname).toBe("/");
  });

  it("calls onModifiedClick with the index on a shift-click and does not open", async () => {
    const onModifiedClick = vi.fn();
    const onOpen = vi.fn();
    renderRow(MODEL, { index: 3, onModifiedClick, onOpen });

    fireEvent.click(await screen.findByRole("button", { name: "Articulated Dragon" }), { shiftKey: true });

    expect(onModifiedClick).toHaveBeenCalledTimes(1);
    expect(onModifiedClick.mock.calls[0][1]).toBe(3);
    expect(onOpen).not.toHaveBeenCalled();
  });

  it("a plain click opens the preview once and does not navigate", async () => {
    const onModifiedClick = vi.fn();
    const onOpen = vi.fn();
    const { router } = renderRow(MODEL, { index: 0, onModifiedClick, onOpen });

    fireEvent.click(await screen.findByRole("button", { name: "Articulated Dragon" }));

    expect(onOpen).toHaveBeenCalledExactlyOnceWith(MODEL);
    expect(onModifiedClick).not.toHaveBeenCalled();
    expect(router.state.location.pathname).toBe("/");
  });

  it("clicking row whitespace opens the preview; double-click opens the model page", async () => {
    const onOpen = vi.fn();
    const { router } = renderRow(MODEL, { onOpen });
    const row = (await screen.findByRole("checkbox", { name: "Select Articulated Dragon" })).closest("li")!;

    fireEvent.click(row);
    expect(onOpen).toHaveBeenCalledTimes(1);

    fireEvent.doubleClick(row);
    await waitFor(() => expect(router.state.location.pathname).toBe("/models/articulated-dragon"));
  });

  it("the kebab offers Delete only when onDelete is given and calls it", async () => {
    const onDelete = vi.fn();
    renderRow(MODEL, { onDelete });

    const kebab = await screen.findByRole("button", { name: "More actions for Articulated Dragon" });
    fireEvent.pointerDown(kebab, { button: 0, ctrlKey: false });
    fireEvent.click(await screen.findByRole("menuitem", { name: "Delete" }));

    expect(onDelete).toHaveBeenCalledExactlyOnceWith(MODEL);
  });
});
