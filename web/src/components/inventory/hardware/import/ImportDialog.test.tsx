/** The whole way through an import: a file, its columns, the ticks, the run. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

import { EventsProvider } from "@/hooks/useEvents";
import "@/i18n";
import { ImportDialog } from "./ImportDialog";

const server = vi.hoisted(() => ({
  row: null as Record<string, unknown> | null,
  sent: [] as [string, unknown][],
  uploads: [] as string[],
  refuse: "",
}));

const base = {
  id: 7,
  filename: "list.csv",
  pack: null,
  counts: { new: 50000, adds: 1, differs: 1, same: 1, refused: 0 },
  stock_only: 1,
  guessed: null,
  picked: 0,
  total: null,
  done: 0,
  error: null,
  notes: [],
  columns: { Artikel: null, Qty: "quantity" },
  samples: { Artikel: ["M3 screw"], Qty: ["5"] },
  mapping: null,
  kinds: { screw: 4 },
  by_ai: false,
  created_at: "2026-12-28T10:00:00Z",
};

const entry = (n: number, status: string, more: object = {}) => ({
  n,
  table: "list",
  line: n,
  status,
  reason: null,
  kind: "screw",
  name: `Screw ${n}`,
  spec: null,
  maker: null,
  notes: null,
  quantity: 5,
  files: [],
  adds: [],
  differences: {},
  blocked: {},
  taken: [],
  picked: false,
  applied: false,
  hardware_id: null,
  stocks: false,
  ...more,
});

const rows = [
  entry(1, "new"),
  entry(2, "adds", { adds: ["maker"] }),
  entry(3, "differs", { differences: { notes: ["mine", "theirs"] } }),
  entry(4, "same", { stocks: true }),
];

vi.mock("@/api/client", async (importOriginal) => {
  const set = (more: object) => (server.row = { ...server.row, ...more });
  return {
    ...(await importOriginal<typeof import("@/api/client")>()),
    api: {
      get: async (url: string) => {
        if (url === "/hardware/packs") return { enabled: false, packs: [] };
        if (url === "/hardware/imports") return server.row ? [server.row] : [];
        if (url.includes("/entries")) return { items: rows, total: rows.length, next_cursor: null };
        if (url === "/hardware/pack-kinds") return [{ id: "screw", title: "Screw", fields: [{ name: "length", title: "Length" }] }];
        if (url === "/hardware/mappings") return [];
        return server.row;
      },
      put: async (url: string, body: { columns: object }) => {
        server.sent.push([url, body]);
        return set({ columns: body.columns, mapping: body });
      },
      post: async (url: string, body: { dry_run?: boolean; take?: number[]; exclude?: number[]; stock?: boolean }) => {
        if (body?.dry_run) {
          // The server's count: new and adds but those taken out, ticked differences, stock.
          const changes = 50001 - (body.exclude?.length ?? 0) + (body.take?.length ?? 0) + (body.stock ? 1 : 0);
          return { ...server.row, changes };
        }
        server.sent.push([url, body]);
        const action = url.split("/").at(-1);
        if (action === "apply") return set({ state: "applying", picked: 4, total: 4, done: 0 });
        if (action === "cancel") return set({ state: "cancelled" });
        if (action === "resume") return set({ state: "applying" });
        return set({ state: "undoing" });
      },
    },
  };
});
vi.mock("@/api/auth", () => ({ useAuth: () => ({ can: () => true, data: { id: 1, username: "sam" } }) }));

class Events {
  static last: Events;
  onmessage: ((e: MessageEvent<string>) => void) | null = null;
  onopen = null;
  onerror = null;
  constructor() {
    Events.last = this;
  }
  close() {}
}

class Upload {
  upload = { onprogress: null };
  status = 202;
  responseText = "";
  withCredentials = false;
  onload = () => {};
  onerror = () => {};
  private url = "";
  open(_method: string, url: string) {
    this.url = url;
  }
  send() {
    server.uploads.push(this.url);
    if (server.refuse) {
      this.status = 413;
      this.responseText = JSON.stringify({ detail: server.refuse });
    } else {
      server.row = { ...base, state: "reading", columns: null };
      this.responseText = JSON.stringify(server.row);
    }
    setTimeout(() => this.onload());
  }
}

/** The worker moved on: the row changes and says so. */
function moved(more: object) {
  server.row = { ...server.row, ...more };
  const { id, state, done, total } = server.row as Record<string, unknown>;
  act(() =>
    Events.last.onmessage?.({ data: JSON.stringify({ type: "hardware_import.updated", id, user_id: 1, state, done, total }) } as MessageEvent<string>),
  );
}

const open = () => {
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <EventsProvider>
        <ImportDialog open onClose={() => {}} />
      </EventsProvider>
    </QueryClientProvider>,
  );
  return within(screen.getByRole("dialog"));
};

const drop = async (name: string) => {
  const hint = await screen.findByText("or drop it here");
  fireEvent.drop(hint.parentElement!, { dataTransfer: { files: [new File(["x"], name)] } });
};

const press = async (name: string | RegExp) => fireEvent.click(await screen.findByRole("button", { name }));
const tick = async (name: string) => screen.findByRole("checkbox", { name });

describe("import dialog", () => {
  // jsdom lays nothing out: give the list a size so that it draws its rows.
  beforeAll(() => {
    for (const name of ["offsetHeight", "offsetWidth", "clientHeight", "clientWidth"])
      Object.defineProperty(HTMLElement.prototype, name, { configurable: true, value: 600 });
  });
  beforeEach(() => {
    Object.assign(server, { row: null, sent: [], uploads: [], refuse: "" });
    vi.stubGlobal("EventSource", Events);
    vi.stubGlobal("XMLHttpRequest", Upload);
    vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
  });

  it("goes from a dropped file over columns and ticks to stop, go on and undo", async () => {
    const dialog = open();
    await drop("list.csv");
    expect(await dialog.findByText("Reading", { selector: "p" })).toBeTruthy();
    expect(server.uploads).toEqual(["/api/hardware/imports?filename=list.csv"]);

    moved({ state: "ready", columns: base.columns });
    expect(await screen.findByRole("button", { name: "Import 50,001" })).toBeTruthy();
    expect(dialog.getByText("Nothing is added until you say so.")).toBeTruthy();

    // The column that wasn't recognised is named, and can be matched.
    expect(dialog.getByText(/1 column not recognised, kept as extra: Artikel/)).toBeTruthy();
    await press("Match it");
    expect(dialog.getByText("M3 screw")).toBeTruthy();
    fireEvent.change(dialog.getByLabelText("Read Artikel as"), { target: { value: "text" } });
    await press("Read again");
    await waitFor(() => expect(server.sent.at(-1)).toEqual(["/hardware/imports/7/mapping", { columns: { Artikel: "text", Qty: "quantity" }, units: {}, set: {} }]));
    fireEvent.mouseDown(dialog.getByRole("tab", { name: "Parts" }), { button: 0 });

    // A difference is not ticked until asked; what changes nothing can't be.
    const differs = await tick("Take the pack's values for Screw 3");
    expect(differs.getAttribute("aria-checked")).toBe("false");
    expect((await tick("Import Screw 4")).hasAttribute("disabled")).toBe(true);
    fireEvent.click(differs);
    fireEvent.click(await tick("Import Screw 1"));
    expect(await screen.findByRole("button", { name: "Import 50,001" })).toBeTruthy();
    fireEvent.click(dialog.getByRole("checkbox", { name: "Add quantities to your stock (sam)" }));
    expect((await tick("Import Screw 4")).getAttribute("aria-checked")).toBe("true");

    await press("Import 50,002");
    await waitFor(() =>
      expect(server.sent.at(-1)).toEqual([
        "/hardware/imports/7/apply",
        { status: ["new", "adds"], exclude: [1], take: [3], stock: true },
      ]),
    );
    expect(await dialog.findByText("Adding what you ticked.")).toBeTruthy();
    moved({ done: 2 });
    expect(await dialog.findByText("2 of 4 rows")).toBeTruthy();

    await press("Stop");
    expect(await dialog.findByText("Stopped", { selector: "p" })).toBeTruthy();
    expect(dialog.getByText("What was added stays.")).toBeTruthy();
    await press("Go on");
    expect(await dialog.findByText("Importing", { selector: "p" })).toBeTruthy();
    moved({ state: "done", done: 4 });
    expect(await dialog.findByText("Added to the catalogue.")).toBeTruthy();

    await press("Undo");
    expect(await dialog.findByText("Removing what was added.")).toBeTruthy();
    moved({ state: "undone", done: 0 });
    expect(await dialog.findByText("Undone", { selector: "p" })).toBeTruthy();
    expect(server.sent.map(([url]) => url.split("/").at(-1))).toEqual(["mapping", "apply", "cancel", "resume", "undo"]);
  });

  it("imports only after the guessed columns are confirmed", async () => {
    open();
    await drop("list.csv");
    await screen.findByText("Reading", { selector: "p" });
    moved({ state: "ready", columns: base.columns, guessed: { Qty: "quantity" } });
    const button = await screen.findByRole("button", { name: "Import 50,001" });
    expect(button.hasAttribute("disabled")).toBe(true);
    fireEvent.click(screen.getByRole("checkbox", { name: "That's right" }));
    fireEvent.click(button);
    await waitFor(() =>
      expect(server.sent.at(-1)).toEqual([
        "/hardware/imports/7/apply",
        { status: ["new", "adds"], exclude: [], confirm_guesses: true },
      ]),
    );
  });

  it("says why a file was refused, and why one could not be read", async () => {
    server.refuse = "the file is too large: at most 200 MB";
    const dialog = open();
    await drop("big.zip");
    expect((await dialog.findByRole("alert")).textContent).toBe("the file is too large: at most 200 MB");

    server.refuse = "";
    await drop("broken.zip");
    await dialog.findByText("Reading", { selector: "p" });
    moved({ state: "failed", error: "the zip cannot be read" });
    expect((await dialog.findByRole("alert")).textContent).toBe("the zip cannot be read");
    expect(dialog.getByText("Nothing was added.")).toBeTruthy();
    expect(dialog.getByRole("button", { name: "Try again" })).toBeTruthy();
  });
});
