import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { useState, type ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "@/api/client";
import type { HardwareOut } from "@/api/types";
import { HardwarePicker } from "@/components/guide-editor/HardwarePicker";
import { NewHardwareDialog } from "@/components/guide-editor/NewHardwareDialog";
import { CATEGORIES } from "@/lib/hardware";
import "@/i18n";
import type { HardwareSearch } from "@/pages/hardwareSearch";
import { CatalogueList } from "./CatalogueList";
import { HardwareFiles } from "./HardwareFiles";
import { useUploads } from "./uploads";

const server = vi.hoisted(() => ({ groups: [] as unknown[], parts: [] as unknown[], got: [] as string[], suggested: [] as unknown[], posted: [] as unknown[], uploads: [] as string[], refuse: "" }));

vi.mock("@/api/client", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/api/client")>()),
  api: {
    get: async (url: string) => {
      server.got.push(url);
      if (url === "/hardware/kinds" || url === "/hardware/imports") return [];
      if (url.startsWith("/hardware/groups")) return { groups: server.groups, total: server.parts.length, next_cursor: null, threads: ["M3"], suggested: server.suggested, understood: null };
      if (/^\/hardware\/\d+$/.test(url)) return server.parts[0];
      return { items: server.parts, total: server.parts.length, next_cursor: null, suggested: server.suggested, understood: null };
    },
    post: async (url: string, body: unknown) => {
      if (url === "/hardware/export") return { parts: 1, files: 0, bytes: 0 };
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

function Catalogue({ start = {} }: { start?: HardwareSearch }) {
  const [search, setSearch] = useState<HardwareSearch>(start);
  return <CatalogueList search={search} onSearch={(patch) => setSearch((old) => ({ ...old, ...patch }))} />;
}

function Files({ hardware }: { hardware: HardwareOut }) {
  return <HardwareFiles hardware={hardware} uploads={useUploads()} onView={() => {}} />;
}

describe("catalogue", () => {
  beforeEach(() => {
    Object.assign(server, { groups: [], parts: [], got: [], suggested: [], posted: [], uploads: [], refuse: "" });
  });

  const M3 = { category: "screw", kind: null, key: "socket|M3", variant: "socket", size: "M3", count: 1 };
  const bolt = entry({ id: 7, name: "Screw, socket head, M3 x 8", category: "screw", spec: { category: "screw" } as HardwareOut["spec"] });

  it("says what to do when empty, with no examples", async () => {
    wrap(<Catalogue />);
    expect(await screen.findByText(/The catalogue is empty/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "608 bearing" })).toBeNull();
  });

  it("shows groups closed, and loads a group's parts on opening it", async () => {
    Object.assign(server, { groups: [M3], parts: [bolt] });
    wrap(<Catalogue />);
    const line = await screen.findByRole("button", { name: "Screw · Socket · M3" });
    expect(line.getAttribute("aria-expanded")).toBe("false");
    expect(screen.queryByText(bolt.name)).toBeNull();
    fireEvent.click(line);
    expect(await screen.findByRole("button", { name: bolt.name })).toBeTruthy();
    expect(server.got.find((u) => u.startsWith("/hardware?"))).toContain("group=socket%7CM3&sort=length");
  });

  it("opens the groups of a short search, and a part by its row but not by its tick box", async () => {
    Object.assign(server, { groups: [M3], parts: [bolt] });
    wrap(<Catalogue start={{ q: "m3" }} />);
    const name = await screen.findByRole("button", { name: bolt.name });
    fireEvent.click(screen.getByRole("checkbox", { name: `Tick ${bolt.name} for export` }));
    fireEvent.click(screen.getByRole("button", { name: `Add stock of ${bolt.name}` }));
    expect(server.got).not.toContain("/hardware/7");
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    fireEvent.click(name.closest('[role="row"]')!);
    await waitFor(() => expect(server.got).toContain("/hardware/7"));
  });

  it("ticks a whole group without loading it, and counts it", async () => {
    Object.assign(server, { groups: [M3] });
    wrap(<Catalogue />);
    fireEvent.click(await screen.findByRole("checkbox", { name: "Tick all of Screw · Socket · M3 for export" }));
    expect(await screen.findByRole("button", { name: "1 ticked, clear" })).toBeTruthy();
    expect(server.got.some((u) => u.startsWith("/hardware?"))).toBe(false);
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
