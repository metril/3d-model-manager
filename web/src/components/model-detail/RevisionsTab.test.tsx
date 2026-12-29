import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { RevisionsTab } from "@/components/model-detail/RevisionsTab";
import type { ModelDetail, NoteOut, RevisionDetail, RevisionSummary } from "@/api/types";

const { getMock, postMock, deleteMock, toastMock, me } = vi.hoisted(() => ({
  getMock: vi.fn(),
  postMock: vi.fn(),
  deleteMock: vi.fn(),
  toastMock: vi.fn(),
  me: { admin: true },
}));

vi.mock("sonner", () => ({ toast: { success: toastMock, error: vi.fn() } }));
vi.mock("@/api/auth", () => ({ useAuth: () => ({ data: { id: 1 }, can: (p: string) => p !== "admin" || me.admin }) }));

vi.mock("@/api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/client")>();
  return {
    ...actual,
    api: { ...actual.api, get: getMock, post: postMock, delete: deleteMock },
  };
});

// Radix's Select never reaches an interactive open state under jsdom (same
// floating-ui/dismissable-layer limitation StorageLocationBar.test.tsx works
// around) -- swap it for a plain native <select> so the "From"/"To" compare
// pickers are drivable via `fireEvent.change`.
vi.mock("@/components/ui/select", () => ({
  Select: ({
    value,
    onValueChange,
    children,
    ...rest
  }: {
    value?: string;
    onValueChange: (value: string) => void;
    children?: ReactNode;
  } & Record<string, unknown>) => (
    <select value={value ?? ""} onChange={(event) => onValueChange(event.target.value)} {...rest}>
      <option value="" />
      {children}
    </select>
  ),
  SelectTrigger: () => null,
  SelectValue: () => null,
  SelectContent: ({ children }: { children?: ReactNode }) => <>{children}</>,
  SelectItem: ({ value, children }: { value: string; children?: ReactNode }) => (
    <option value={value}>{children}</option>
  ),
}));

const MODEL: ModelDetail = {
  id: 1,
  slug: "articulated-dragon",
  name: "Articulated Dragon",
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
  current_revision: null,
  notes: [],
  backends: [],
  favorite: false,
  print_count: 0,
  last_printed_at: null,
  metadata: null,
  print_tips: null,
};

const REVISIONS: RevisionSummary[] = [
  {
    id: 10,
    model_id: 1,
    number: 1,
    name: "First",
    note: null,
    dir_name: "r1",
    created_at: "2026-06-01T12:00:00Z",
    file_count: 2,
  },
  {
    id: 11,
    model_id: 1,
    number: 2,
    name: "Second",
    note: null,
    dir_name: "r2",
    created_at: "2026-06-05T12:00:00Z",
    file_count: 3,
  },
];

// At least two revisions carry notes (Round 11 T7: exercises the lifted
// drawer state) -- different counts per revision (1 vs. 2) so each drawer's
// "Notes (N)" toggle has a distinct accessible name.
const NOTES_BY_REVISION: Record<number, NoteOut[]> = {
  10: [
    { id: 900, model_id: 1, revision_id: 10, body: "First revision note", created_at: "2026-06-01T12:00:00Z", updated_at: "2026-06-01T12:00:00Z" },
  ],
  11: [
    { id: 901, model_id: 1, revision_id: 11, body: "Second revision note A", created_at: "2026-06-05T12:00:00Z", updated_at: "2026-06-05T12:00:00Z" },
    { id: 902, model_id: 1, revision_id: 11, body: "Second revision note B", created_at: "2026-06-05T12:05:00Z", updated_at: "2026-06-05T12:05:00Z" },
  ],
};

function revisionDetailFor(id: number): RevisionDetail {
  const summary = REVISIONS.find((revision) => revision.id === id);
  return {
    id,
    model_id: 1,
    number: summary?.number ?? 0,
    name: summary?.name ?? null,
    note: null,
    dir_name: summary?.dir_name ?? "",
    created_at: summary?.created_at ?? "2026-06-01T12:00:00Z",
    files: [],
    notes: NOTES_BY_REVISION[id] ?? [],
  };
}

function mockOk() {
  getMock.mockImplementation((path: string) => {
    if (path === "/models/1/revisions") return Promise.resolve(REVISIONS);
    const detailMatch = /^\/revisions\/(\d+)$/.exec(path);
    if (detailMatch) return Promise.resolve(revisionDetailFor(Number(detailMatch[1])));
    if (path.includes("/diff/")) return Promise.resolve({ added: [], removed: [], changed: [], unchanged: [] });
    return Promise.resolve([]);
  });
}

function renderTab(model: ModelDetail = MODEL) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={queryClient}>
      <RevisionsTab model={model} />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  getMock.mockClear();
  mockOk();
});

describe("RevisionsTab -- compare-revisions thumb preview (feat/import-fidelity T4)", () => {
  const thumbs = () => screen.queryAllByTestId("revision-thumb").map((img) => img.getAttribute("src"));
  const src = (id: number) => `/api/revisions/${id}/assembly-thumb`;
  const open = async () => {
    renderTab();
    fireEvent.click(await screen.findByRole("button", { name: "Compare" }));
  };

  it("shows no preview thumb while closed, then both versions of the newest change", async () => {
    renderTab();
    await screen.findByRole("button", { name: "Compare" });
    expect(thumbs()).toEqual([]);
    fireEvent.click(screen.getByRole("button", { name: "Compare" }));
    expect(thumbs()).toEqual([src(11), src(10)]);
  });

  it("swaps the thumb when a different revision is picked", async () => {
    await open();
    fireEvent.change(screen.getByRole("combobox", { name: "From" }), { target: { value: "10" } });
    expect(thumbs()).toEqual([src(10), src(10)]);
  });

  it("hides the thumb gracefully if the assembly-thumb image errors (404)", async () => {
    await open();
    fireEvent.error(screen.getAllByTestId("revision-thumb")[0]);
    await waitFor(() => expect(thumbs()).toEqual([src(10)]));
  });
});

describe("RevisionsTab -- notes drawer expand/collapse-all (Round 11 T7)", () => {
  it("keeps every revision's notes drawer collapsed by default", async () => {
    renderTab();

    const rev1Toggle = await screen.findByRole("button", { name: "Notes (1)" });
    const rev2Toggle = await screen.findByRole("button", { name: "Notes (2)" });
    expect(rev1Toggle).toHaveAttribute("aria-expanded", "false");
    expect(rev2Toggle).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByText("First revision note")).not.toBeInTheDocument();
    expect(screen.queryByText("Second revision note A")).not.toBeInTheDocument();
  });

  it("expand-all opens every revision's drawer and reveals its notes", async () => {
    renderTab();

    await screen.findByRole("button", { name: "Notes (1)" });
    fireEvent.click(screen.getByRole("button", { name: "Expand all revision notes" }));

    expect(screen.getByRole("button", { name: "Notes (1)" })).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByRole("button", { name: "Notes (2)" })).toHaveAttribute("aria-expanded", "true");
    expect(await screen.findByText("First revision note")).toBeInTheDocument();
    expect(screen.getByText("Second revision note A")).toBeInTheDocument();
    expect(screen.getByText("Second revision note B")).toBeInTheDocument();
  });

  it("collapse-all closes every drawer again", async () => {
    renderTab();

    await screen.findByRole("button", { name: "Notes (1)" });
    fireEvent.click(screen.getByRole("button", { name: "Expand all revision notes" }));
    await screen.findByText("First revision note");

    fireEvent.click(screen.getByRole("button", { name: "Collapse all revision notes" }));

    expect(screen.getByRole("button", { name: "Notes (1)" })).toHaveAttribute("aria-expanded", "false");
    expect(screen.getByRole("button", { name: "Notes (2)" })).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByText("First revision note")).not.toBeInTheDocument();
    expect(screen.queryByText("Second revision note A")).not.toBeInTheDocument();
    expect(screen.queryByText("Second revision note B")).not.toBeInTheDocument();
  });

  it("toggling one revision's drawer leaves the other untouched", async () => {
    renderTab();

    const rev1Toggle = await screen.findByRole("button", { name: "Notes (1)" });
    fireEvent.click(rev1Toggle);

    expect(rev1Toggle).toHaveAttribute("aria-expanded", "true");
    expect(await screen.findByText("First revision note")).toBeInTheDocument();

    const rev2Toggle = screen.getByRole("button", { name: "Notes (2)" });
    expect(rev2Toggle).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByText("Second revision note A")).not.toBeInTheDocument();
  });
});

describe("RevisionsTab -- moving old versions to the trash", () => {
  const current = { ...MODEL, current_revision: revisionDetailFor(11) };
  const three = [...REVISIONS, { ...REVISIONS[0], id: 9, number: 0 }];
  const confirm = () => fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Move to trash" }));

  beforeEach(() => {
    me.admin = true;
    deleteMock.mockReset().mockResolvedValue(undefined);
    postMock.mockReset().mockResolvedValue({ deleted: 2 });
    toastMock.mockReset();
  });

  it("offers it on old versions only, and to the owner or an admin only", async () => {
    me.admin = false;
    renderTab(current);
    await screen.findByRole("button", { name: "Notes (1)" });
    expect(screen.queryByRole("button", { name: "Move to trash" })).toBeNull();
  });

  it("trashes one version and undoes it from the toast", async () => {
    renderTab(current);
    const buttons = await screen.findAllByRole("button", { name: "Move to trash" });
    expect(buttons).toHaveLength(1);
    expect(screen.queryByRole("button", { name: "Move older versions to trash" })).toBeNull();
    fireEvent.click(buttons[0]);
    confirm();
    await waitFor(() => expect(deleteMock).toHaveBeenCalledWith("/revisions/10"));
    await waitFor(() => expect(toastMock).toHaveBeenCalled());
    toastMock.mock.calls[0][1].action.onClick();
    await waitFor(() => expect(postMock).toHaveBeenCalledWith("/trash/revisions/restore", { ids: [10] }));
  });

  it("trashes every old version after naming their number", async () => {
    getMock.mockImplementation((path: string) => Promise.resolve(path === "/models/1/revisions" ? three : { notes: [] }));
    renderTab(current);
    fireEvent.click(await screen.findByRole("button", { name: "Move older versions to trash" }));
    expect(screen.getByText("Move 2 older versions to trash?")).toBeInTheDocument();
    confirm();
    await waitFor(() => expect(postMock).toHaveBeenCalledWith("/models/1/revisions/delete-older"));
  });

  it("lets the compare dialog drop a chosen version that is gone", async () => {
    let list = three;
    getMock.mockImplementation((path: string) =>
      Promise.resolve(
        path === "/models/1/revisions" ? list : path.includes("/diff/") ? { added: [], removed: [], changed: [], unchanged: [] } : { notes: [] },
      ),
    );
    const client = new QueryClient();
    render(
      <QueryClientProvider client={client}>
        <RevisionsTab model={current} />
      </QueryClientProvider>,
    );
    fireEvent.click(await screen.findByRole("button", { name: "Compare" }));
    const from = screen.getByRole("combobox", { name: "From" });
    fireEvent.change(from, { target: { value: "9" } });
    list = REVISIONS;
    await client.invalidateQueries({ queryKey: ["revisions", 1] });
    await waitFor(() => expect(from).toHaveValue("11"));
  });
});
