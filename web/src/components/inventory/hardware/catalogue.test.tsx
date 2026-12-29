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

const server = vi.hoisted(() => ({ groups: [] as unknown[], parts: [] as unknown[], got: [] as string[], suggested: [] as unknown[], posted: [] as unknown[], uploads: [] as string[], refuse: "", deletes: [] as unknown[], doomed: 1, stale: false, listed: 0, held: null as Promise<void> | null, kinds: [] as unknown[], threads: ["M3"], imports: [] as unknown[] }));

vi.mock("@/api/client", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/api/client")>()),
  api: {
    get: async (url: string) => {
      server.got.push(url);
      if (url === "/hardware/kinds") return server.kinds;
      if (url === "/hardware/imports") return server.imports;
      if (url.startsWith("/hardware/imports/")) throw new ApiError(404, "gone");
      if (url.startsWith("/hardware/groups") && server.held) await server.held;
      if (url.startsWith("/hardware/groups")) return { groups: server.groups, total: server.parts.length, next_cursor: null, threads: server.threads, kinds: server.kinds, suggested: server.suggested, understood: null };
      if (/^\/hardware\/\d+$/.test(url)) return server.parts[0];
      return { items: server.parts, total: server.parts.length, next_cursor: null, suggested: server.suggested, understood: null };
    },
    post: async (url: string, body: unknown) => {
      if (url === "/hardware/export") return { parts: 1, files: 0, bytes: 0 };
      if (url === "/hardware/delete") {
        server.deletes.push(body);
        const sent = body as { count?: boolean; digest?: string; start?: number };
        if (!sent.count && server.stale) {
          server.stale = false;
          server.doomed += 1;
          throw new ApiError(409, "changed");
        }
        const items = [{ id: 7, name: "Doomed part", why: null }, { id: 8, name: "Held part", why: "in_stock" }];
        return { deleted: server.doomed, kept: { not_yours: 2, in_guide: 0, in_stock: 1 }, digest: `d${server.doomed}`, items: sent.count ? items : [], next: null, on_parts_lists: server.listed };
      }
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
    Object.assign(server, { groups: [], parts: [], got: [], suggested: [], posted: [], uploads: [], refuse: "", deletes: [], doomed: 1, stale: false, listed: 0, held: null, kinds: [], threads: ["M3"], imports: [] });
    localStorage.clear();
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
    fireEvent.click(screen.getByRole("checkbox", { name: `Tick ${bolt.name}` }));
    fireEvent.click(screen.getByRole("button", { name: `Add stock of ${bolt.name}` }));
    expect(server.got).not.toContain("/hardware/7");
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    fireEvent.click(name.closest('[role="row"]')!);
    await waitFor(() => expect(server.got).toContain("/hardware/7"));
  });

  it("asks once for the parts of a short search's groups", async () => {
    const other = entry({ id: 8, name: "Screw, button head, M3 x 8", category: "screw" });
    Object.assign(server, { groups: [{ ...M3, ids: [7] }, { ...M3, key: "button|M3", variant: "button", ids: [8] }], parts: [bolt, other] });
    wrap(<Catalogue start={{ q: "m3" }} />);
    expect(await screen.findByRole("button", { name: other.name })).toBeTruthy();
    expect(screen.getAllByRole("button", { name: bolt.name })).toHaveLength(1);
    const asked = server.got.filter((u) => u.startsWith("/hardware?"));
    expect(asked).toHaveLength(1);
    expect(asked[0]).not.toContain("group=");
  });

  it("leaves the kind out of a group's name where one is chosen", async () => {
    Object.assign(server, { groups: [M3] });
    wrap(<Catalogue start={{ kind: "screw" }} />);
    expect(await screen.findByRole("button", { name: "Socket · M3" })).toBeTruthy();
  });

  it("marks a length it cannot read, and takes one with mm", async () => {
    Object.assign(server, { groups: [M3] });
    wrap(<Catalogue start={{ from: "abc", to: "10mm" }} />);
    expect(screen.getByLabelText("Length from").getAttribute("aria-invalid")).toBe("true");
    expect(screen.getByLabelText("Length to").getAttribute("aria-invalid")).toBeNull();
    await screen.findByRole("button", { name: "Screw · Socket · M3" });
    expect(server.got.find((u) => u.startsWith("/hardware/groups"))).toContain("length_to=10");
    fireEvent.click(screen.getByRole("button", { name: "Export" }));
    expect((await screen.findByRole("option", { name: "Matching search" })).hasAttribute("disabled")).toBe(true);
  });

  it("ticks a whole group without loading it, and counts it", async () => {
    Object.assign(server, { groups: [M3] });
    wrap(<Catalogue />);
    fireEvent.click(await screen.findByRole("checkbox", { name: "Tick all of Screw · Socket · M3" }));
    await waitFor(() => expect(screen.getByRole("status").textContent).toBe("1 selected"));
    expect(screen.getByRole("button", { name: "Clear" })).toBeTruthy();
    expect(server.got.some((u) => u.startsWith("/hardware?"))).toBe(false);
  });

  it("selects all, clears and deletes by buttons, also once a search finds nothing", async () => {
    Object.assign(server, { groups: [M3], parts: [bolt] });
    wrap(<Catalogue />);
    const all = await screen.findByRole("button", { name: "Select all" });
    expect(screen.queryByRole("button", { name: "Clear" })).toBeNull();
    fireEvent.click(all);
    const box = screen.getByRole("checkbox", { name: "Tick all of Screw · Socket · M3" });
    await waitFor(() => expect(box.getAttribute("aria-checked")).toBe("true"));
    // One look for both, and one size for all three.
    const clear = screen.getByRole("button", { name: "Clear" });
    expect(clear.className).toBe(all.className);
    for (const button of [all, clear, screen.getByRole("button", { name: "Delete" })]) expect(button.className).toContain("h-8 w-20 px-1 sm:w-26");
    fireEvent.click(screen.getByRole("button", { name: "Clear" }));
    expect(box.getAttribute("aria-checked")).toBe("false");
    expect(screen.queryByRole("button", { name: "Delete" })).toBeNull();
    fireEvent.click(box);
    server.groups = [];
    fireEvent.change(screen.getByRole("textbox", { name: "Search" }), { target: { value: "zzz" } });
    expect(await screen.findByText("Nothing matches.")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Delete" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Clear" }));
    expect(screen.queryByRole("toolbar", { name: "Selection" })).toBeNull();
  });

  it.each(["Search", "Length from"])("selects nothing while the list still shows another search than the one typed: %s", async (name) => {
    Object.assign(server, { groups: [M3], parts: [bolt] });
    wrap(<Catalogue />);
    const all = await screen.findByRole("button", { name: "Select all" });
    expect(all).toHaveProperty("disabled", false);
    let answer = () => {};
    server.held = new Promise<void>((done) => (answer = done));
    fireEvent.change(screen.getByRole("textbox", { name }), { target: { value: "8" } });
    expect(all).toHaveProperty("disabled", true);
    await waitFor(() => expect(filtered()).toMatch(/q=8|length_from=8/));
    expect(all).toHaveProperty("disabled", true);
    answer();
    await waitFor(() => expect(all).toHaveProperty("disabled", false));
  });

  it("offers a waiting import to be finished, in place of a new one", async () => {
    server.imports = [{ id: 3, state: "ready", done: 0, total: 0 }];
    wrap(<Catalogue />);
    const finish = await screen.findByRole("button", { name: "Finish import" });
    expect(within(finish.parentElement!).queryByRole("button", { name: "Import" })).toBeNull();
    fireEvent.click(finish);
    expect(await screen.findByRole("dialog")).toBeTruthy();
    await waitFor(() => expect(server.got).toContain("/hardware/imports/3"));
  });

  it("offers to view an import that is still going", async () => {
    server.imports = [{ id: 3, state: "applying", done: 1, total: 4 }];
    wrap(<Catalogue />);
    expect(await screen.findByRole("button", { name: "View import" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Finish import" })).toBeNull();
  });

  const filtered = () => server.got.filter((u) => u.startsWith("/hardware/groups")).at(-1)!;
  const SCREWS = { category: "screw", kind: null, count: 4 };

  it("narrows by kind, thread, length and stock from the sidebar", async () => {
    Object.assign(server, { groups: [M3], kinds: [SCREWS] });
    wrap(<Catalogue />);
    const panel = within(screen.getByRole("navigation", { name: "Filters" }));
    const kind = panel.getByRole("combobox", { name: "Kind" });
    const screw = await panel.findByRole<HTMLOptionElement>("option", { name: "Screw (4)" });
    fireEvent.change(kind, { target: { value: screw.value } });
    await waitFor(() => expect(filtered()).toContain("category=screw"));
    expect(screen.getByRole("combobox", { name: "Kind" })).toHaveProperty("value", screw.value);
    expect(panel.getByRole("textbox", { name: "Length from" })).toHaveProperty("placeholder", "Min");
    expect(panel.getByRole("textbox", { name: "Length to" })).toHaveProperty("placeholder", "Max");
    fireEvent.change(panel.getByRole("combobox", { name: "Thread" }), { target: { value: "M3" } });
    await waitFor(() => expect(filtered()).toContain("thread=M3"));
    fireEvent.change(panel.getByRole("textbox", { name: "Length from" }), { target: { value: "8" } });
    fireEvent.change(panel.getByRole("textbox", { name: "Length to" }), { target: { value: "12,5" } });
    await waitFor(() => expect(filtered()).toContain("length_to=12.5"));
    expect(filtered()).toContain("length_from=8");
    fireEvent.change(panel.getByRole("combobox", { name: "Stock" }), { target: { value: "mine" } });
    await waitFor(() => expect(filtered()).toContain("mine=true"));
    fireEvent.change(panel.getByRole("combobox", { name: "Kind" }), { target: { value: "" } });
    await waitFor(() => expect(filtered()).not.toContain("category="));
  });

  it("keeps a chosen thread and head offered when nothing has them", async () => {
    server.threads = [];
    wrap(<Catalogue start={{ thread: "M99", head: "hex", kind: "washer" }} />);
    expect(screen.getByRole("combobox", { name: "Thread" })).toHaveProperty("value", "M99");
    expect(screen.getByRole("combobox", { name: "Head / style" })).toHaveProperty("value", "hex");
  });

  it("minimizes to one button that counts a length range once, and keeps the focus", async () => {
    Object.assign(server, { groups: [M3] });
    wrap(<Catalogue start={{ from: "4", to: "8", thread: "M3" }} />);
    fireEvent.click(screen.getByRole("button", { name: "Collapse filters" }));
    const open = screen.getByRole("button", { name: "Expand filters, 2 on" });
    expect(open.getAttribute("aria-expanded")).toBe("false");
    expect(open.textContent).toBe("2");
    expect(document.activeElement).toBe(open);
    fireEvent.click(open);
    expect(document.activeElement).toBe(screen.getByRole("button", { name: "Collapse filters" }));
  });

  it("has the same filters in a sheet on a phone", async () => {
    Object.assign(server, { groups: [M3], kinds: [SCREWS] });
    wrap(<Catalogue start={{ thread: "M3" }} />);
    fireEvent.click(screen.getByRole("button", { name: /^Filters\s*1$/ }));
    const sheet = within(await screen.findByRole("dialog"));
    fireEvent.change(sheet.getByRole("combobox", { name: "Stock" }), { target: { value: "mine" } });
    await waitFor(() => expect(filtered()).toContain("mine=true"));
    fireEvent.click(sheet.getByRole("button", { name: "Collapse filters" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(screen.getByRole("button", { name: /^Filters\s*2$/ })).toBeTruthy();
  });

  it("keeps a length typed just before the phone's sheet closes", async () => {
    Object.assign(server, { groups: [M3] });
    wrap(<Catalogue />);
    fireEvent.click(screen.getByRole("button", { name: "Filters" }));
    const sheet = within(await screen.findByRole("dialog"));
    fireEvent.change(sheet.getByRole("textbox", { name: "Length from" }), { target: { value: "8" } });
    fireEvent.click(sheet.getByRole("button", { name: "Collapse filters" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    await waitFor(() => expect(filtered()).toContain("length_from=8"));
  });

  it("lists what goes and what stays, deletes it and hands the focus on", async () => {
    Object.assign(server, { groups: [M3], parts: [bolt] });
    wrap(<Catalogue />);
    expect(screen.queryByRole("button", { name: "Delete" })).toBeNull();
    fireEvent.click(await screen.findByRole("button", { name: "Select all" }));
    fireEvent.click(await screen.findByRole("button", { name: "Delete" }));
    const dialog = within(screen.getByRole("dialog"));
    expect(await dialog.findByText("1 part will be deleted. Kept: 2 added by someone else, 1 in stock.")).toBeTruthy();
    const rowOf = (name: string) => dialog.getByText(name).closest("[role=row]")?.textContent;
    expect(rowOf("Doomed part")).toBe("Doomed part");
    expect(rowOf("Held part")).toBe("Held partIn stock");
    expect(dialog.queryByRole("checkbox")).toBeNull();
    const chosen = { ids: [], groups: [{ category: "screw", key: "socket|M3" }], exclude: [] };
    expect(server.deletes).toEqual([{ ...chosen, count: true, start: 0 }]);
    fireEvent.click(dialog.getByRole("button", { name: "Delete" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(server.deletes.at(-1)).toEqual({ ...chosen, digest: "d1" });
    expect(screen.queryByRole("button", { name: "Delete" })).toBeNull();
    await waitFor(() => expect(document.activeElement).toBe(screen.getByRole("button", { name: "New part" })));
  });

  it("lists again and says so when what would go has changed", async () => {
    Object.assign(server, { groups: [M3], parts: [bolt], stale: true, listed: 12 });
    wrap(<Catalogue />);
    fireEvent.click(await screen.findByRole("checkbox", { name: "Tick all of Screw · Socket · M3" }));
    fireEvent.click(screen.getByRole("button", { name: "Delete" }));
    const dialog = within(screen.getByRole("dialog"));
    await dialog.findByText(/1 part will be deleted/);
    fireEvent.click(dialog.getByRole("button", { name: "Delete" }));
    expect(await dialog.findByText(/2 parts will be deleted/)).toBeTruthy();
    expect(dialog.getByRole("alert").textContent).toContain("The list has changed.");
    expect(dialog.getByText("12 are on parts lists. Those lines stay but lose their link to the catalogue.")).toBeTruthy();
    const confirm = dialog.getByRole("button", { name: "Delete" });
    expect(confirm).toHaveProperty("disabled", true);
    fireEvent.click(dialog.getByRole("button", { name: "Review the new list" }));
    expect(confirm).toHaveProperty("disabled", false);
    fireEvent.click(confirm);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(server.deletes.at(-1)).toMatchObject({ digest: "d2" });
  });

  it("asks for no second look when a list is read again unchanged", async () => {
    Object.assign(server, { groups: [M3], parts: [bolt] });
    const client = new QueryClient();
    render(
      <QueryClientProvider client={client}>
        <Catalogue />
      </QueryClientProvider>,
    );
    fireEvent.click(await screen.findByRole("checkbox", { name: "Tick all of Screw · Socket · M3" }));
    fireEvent.click(screen.getByRole("button", { name: "Delete" }));
    const dialog = within(screen.getByRole("dialog"));
    await dialog.findByText(/1 part will be deleted/);
    await client.invalidateQueries({ queryKey: ["hardware"] });
    expect(server.deletes).toHaveLength(2);
    expect(dialog.queryByRole("button", { name: "Review the new list" })).toBeNull();
    await waitFor(() => expect(dialog.getByRole("button", { name: "Delete" })).toHaveProperty("disabled", false));
  });

  it("cannot confirm a delete of nothing", async () => {
    Object.assign(server, { groups: [M3], parts: [bolt], doomed: 0 });
    wrap(<Catalogue />);
    fireEvent.click(await screen.findByRole("checkbox", { name: "Tick all of Screw · Socket · M3" }));
    fireEvent.click(screen.getByRole("button", { name: "Delete" }));
    const dialog = within(screen.getByRole("dialog"));
    expect(dialog.getByRole("button", { name: "Delete" })).toHaveProperty("disabled", true);
    expect(await dialog.findByText(/None of them can be deleted/)).toBeTruthy();
    expect(dialog.getByRole("button", { name: "Delete" })).toHaveProperty("disabled", true);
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

  it("lets Tab out of the popup's buttons, so that it can go round", async () => {
    wrap(<HardwarePicker onPick={() => {}} />);
    fireEvent.click(screen.getByRole("button", { name: "Add" }));
    const button = await screen.findByRole("button", { name: "Import" });
    const reached: string[] = [];
    const hear = (e: Event) => reached.push((e as KeyboardEvent).key);
    window.addEventListener("keydown", hear);
    fireEvent.keyDown(button, { key: "Tab" });
    fireEvent.keyDown(button, { key: "Enter" });
    window.removeEventListener("keydown", hear);
    expect(reached).toEqual(["Tab"]);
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
