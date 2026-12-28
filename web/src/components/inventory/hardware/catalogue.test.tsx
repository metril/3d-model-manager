import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "@/api/client";
import type { HardwareOut } from "@/api/types";
import { HardwarePicker } from "@/components/guide-editor/HardwarePicker";
import { NewHardwareDialog } from "@/components/guide-editor/NewHardwareDialog";
import { CATEGORIES } from "@/lib/hardware";
import "@/i18n";
import { CatalogueList } from "./CatalogueList";
import { HardwareFiles } from "./HardwareFiles";
import { useUploads } from "./uploads";

const server = vi.hoisted(() => ({ suggested: [] as unknown[], posted: [] as unknown[], uploads: [] as string[], refuse: "" }));

vi.mock("@/api/client", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/api/client")>()),
  api: {
    get: async (url: string) =>
      url === "/hardware/kinds" || url === "/hardware/imports" ? [] : { items: [], total: 0, next_cursor: null, suggested: server.suggested, understood: null },
    post: async (_url: string, body: unknown) => {
      server.posted.push(body);
      return { results: [{ index: 0, status: "added", item: { id: 4, name: "Bearing 608", files: [], sources: [] }, error: null }] };
    },
  },
}));
vi.mock("@/api/hardware", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/api/hardware")>()),
  putHardwareFile: async (_id: number, file: File) => {
    server.uploads.push(file.name);
    if (server.refuse) throw new ApiError(413, server.refuse);
    return {};
  },
}));
vi.mock("@/api/auth", () => ({ useAuth: () => ({ can: (p: string) => p !== "admin", data: { id: 2 } }) }));
vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
Element.prototype.scrollIntoView = vi.fn();

const wrap = (node: ReactNode) => render(<QueryClientProvider client={new QueryClient()}>{node}</QueryClientProvider>);
const file = (name: string) => new File(["x"], name);
const entry = (more: Partial<HardwareOut>): HardwareOut =>
  ({ id: 1, name: "Clip", category: "custom", spec: { category: "custom", kind: "Clip" }, files: [], sources: [], can_edit: false, ...more }) as unknown as HardwareOut;

function Files({ hardware }: { hardware: HardwareOut }) {
  return <HardwareFiles hardware={hardware} uploads={useUploads()} onView={() => {}} />;
}

describe("catalogue", () => {
  beforeEach(() => {
    Object.assign(server, { suggested: [], posted: [], uploads: [], refuse: "" });
  });

  it("says what to do when empty, with examples to search", async () => {
    wrap(<CatalogueList />);
    fireEvent.click(await screen.findByRole("button", { name: "608 bearing" }));
    expect((screen.getByLabelText("Search") as HTMLInputElement).value).toBe("608 bearing");
  });

  it("offers a typed part first, and choosing it adds it", async () => {
    server.suggested = [{ spec: { category: "bearing", code: "608" }, name: "Bearing 608" }];
    const onPick = vi.fn();
    wrap(<HardwarePicker onPick={onPick} />);
    fireEvent.click(screen.getByRole("button", { name: "Add" }));
    fireEvent.click(await screen.findByRole("option", { name: /Bearing 608/ }));
    await waitFor(() => expect(onPick).toHaveBeenCalledWith(expect.objectContaining({ id: 4 })));
    expect(server.posted).toEqual([{ items: [{ spec: { category: "bearing", code: "608" } }] }]);
  });

  it("has a form for every category", () => {
    wrap(<NewHardwareDialog onClose={() => {}} />);
    const select = screen.getByLabelText("Category");
    for (const category of CATEGORIES) {
      fireEvent.change(select, { target: { value: category } });
      expect(screen.getByLabelText("Material")).toBeTruthy();
    }
  });

  it("keeps the part when its file is refused, names why, and retries the file alone", async () => {
    server.refuse = "the file is too large: at most 1 MB";
    const onAdded = vi.fn();
    wrap(<NewHardwareDialog onClose={() => {}} onAdded={onAdded} start={{ category: "bearing", code: "608", bore: 8, outside_diameter: 22, width: 7 }} />);
    fireEvent.change(screen.getByLabelText("Choose files", { selector: "input" }), { target: { files: [file("a.step")] } });
    fireEvent.click(screen.getByRole("button", { name: "Add" }));
    expect((await screen.findByRole("alert")).textContent).toBe(server.refuse);
    server.refuse = "";
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(onAdded).toHaveBeenCalledTimes(1));
    expect(server.posted).toHaveLength(1);
    expect(server.uploads).toEqual(["a.step", "a.step"]);
  });

  it("shows why a chosen file failed, on that file, and leaves the drawn one", () => {
    const file = { kind: "cad" as const, size: 10, source_id: null, cad_state: null, cad_error: null };
    const files = [
      { ...file, id: 9, name: "good.step" },
      { ...file, id: 10, name: "wrong.step", cad_state: "failed" as const, cad_error: "not STEP" },
    ];
    wrap(<Files hardware={entry({ files, cad: { file_id: 9, state: "ready", pose_sure: true } as HardwareOut["cad"] })} />);
    const [good, wrong] = screen.getAllByRole("listitem").map((li) => li.textContent);
    expect(good).toContain("In guides");
    expect(wrong).toContain("not STEP");
    expect(wrong).not.toContain("In guides");
  });

  it("lets others download, with nothing to change", () => {
    const files = [{ id: 9, name: "clip.step", kind: "cad" as const, size: 10, source_id: null, cad_state: null, cad_error: null }];
    wrap(<Files hardware={entry({ files })} />);
    const row = within(screen.getByRole("listitem"));
    expect(row.getByRole("link", { name: "Download clip.step" }).getAttribute("href")).toBe("/api/hardware/1/files/9");
    expect(row.queryByRole("button")).toBeNull();
  });
});
