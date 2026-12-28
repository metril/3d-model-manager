import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "@/api/client";
import type { GuideBuild, GuideOutline, ModelDetail } from "@/api/types";
import { BuildBar } from "@/components/guide/BuildBar";
import "@/i18n";

const { calls, server } = vi.hoisted(() => ({
  calls: [] as [string, unknown][],
  server: { short: false, refuse: "", started: "2026-01-02T03:04:05Z", id: 3 as number | null, first: 6 },
}));

const screwSpec = { category: "screw", head: "socket", thread: "M3", length: 8, material: null, finish: null };
const maker = (id: number, brand: string) => ({ id, brand, part_number: null });
const part = (id: number, brand: string, quantity: number) => ({ id, source: maker(id, brand), quantity });

const build = (): GuideBuild =>
  ({
    id: server.id,
    copies: 2,
    started_at: server.started,
    reading: false,
    parts: [{ id: "a", needed: 2, done: 2, printing: 0, queued: 0, missing: 0, ticked: false, print: null }],
    items: [
      {
        id: "n",
        needed: 10,
        ticked: false,
        hardware_id: 7,
        source: null,
        assigned_stock: [
          { stock_id: 11, source: maker(11, "Acme"), material: null, quantity: server.first },
          { stock_id: 12, source: maker(12, "Bolt"), material: null, quantity: 2 },
        ],
      },
    ],
    cost: { print: 0, bought: 0, total: 0, complete: true, currency: "EUR", unpriced: [] },
  }) as unknown as GuideBuild;

vi.mock("@/api/client", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/api/client")>()),
  api: {
    get: async (url: string) =>
      url.startsWith("/hardware-stock")
        ? {
            items: [
              {
                hardware: { name: "Screw", spec: screwSpec },
                parts: [part(11, "Acme", server.short ? 1 : 6), part(12, "Bolt", 2), part(13, "Cog", 50)],
              },
            ],
            next_cursor: null,
          }
        : build(),
    post: async (url: string, body: unknown) => {
      calls.push([url, body]);
      if (url.endsWith("/finish") && server.refuse) throw new ApiError(409, "refused", server.refuse);
      if (url.endsWith("/finish") && server.short) throw new ApiError(409, "not enough", "not_enough");
      return url.endsWith("/undo") ? build() : { id: 5, finished_at: "", used: [{}] };
    },
  },
}));
vi.mock("@/api/auth", () => ({ useAuth: () => ({ can: () => false }) }));
vi.stubGlobal(
  "ResizeObserver",
  class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
);

const guide = {
  revision_id: 1,
  parts: [{ id: "a" }],
  items: [{ id: "n", name: "Screw", quantity: 5, hardware: { name: "Screw", spec: screwSpec } }],
} as unknown as GuideOutline;

let client: QueryClient;
async function open() {
  client = new QueryClient();
  render(
    <QueryClientProvider client={client}>
      <BuildBar model={{ id: 1 } as ModelDetail} guide={guide} />
    </QueryClientProvider>,
  );
  const finish = screen.getByRole("button", { name: "Finish build" });
  await waitFor(() => expect((finish as HTMLButtonElement).disabled).toBe(false));
  fireEvent.click(finish);
  const dialog = within(screen.getByRole("dialog"));
  await waitFor(() => expect(dialog.getAllByRole("option", { name: "Cog (50)" })).not.toHaveLength(0));
  return dialog;
}
const sent = () => calls.find(([url]) => url.endsWith("/finish"))?.[1];
const submit = (dialog: ReturnType<typeof within>) => fireEvent.click(dialog.getByRole("button", { name: "Finish build" }));
const amount = (dialog: ReturnType<typeof within>, name: string) =>
  dialog.getByLabelText(`Amount of Screw, ${name}`) as HTMLInputElement;

describe("FinishDialog", () => {
  beforeEach(() => {
    calls.length = 0;
    Object.assign(server, { short: false, refuse: "", started: "2026-01-02T03:04:05Z", id: 3, first: 6 });
  });

  it("sends the suggestion as changed, says it is short, and undo says it is put back", async () => {
    const dialog = await open();
    expect(dialog.getByText("Short by 2")).toBeTruthy();
    fireEvent.change(amount(dialog, "Acme"), { target: { value: "4" } });
    fireEvent.change(dialog.getAllByLabelText("Maker of Screw")[1]!, { target: { value: "13" } });
    fireEvent.change(amount(dialog, "Cog"), { target: { value: "6" } });
    expect(dialog.queryByText(/Short by/)).toBeNull();
    submit(dialog);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(sent()).toEqual({
      build: 3,
      copies: 2,
      started_at: "2026-01-02T03:04:05Z",
      take: [
        { item_id: "n", stock_id: 11, quantity: 4 },
        { item_id: "n", stock_id: 13, quantity: 6 },
      ],
    });
  });

  it("can take nothing", async () => {
    const dialog = await open();
    fireEvent.click(dialog.getByRole("switch", { name: "Take from stock" }));
    submit(dialog);
    await waitFor(() => expect(sent()).toMatchObject({ take: [] }));
  });

  it("does not send more than is there", async () => {
    const dialog = await open();
    fireEvent.change(amount(dialog, "Acme"), { target: { value: "7" } });
    expect(dialog.getByText("Only 6 there")).toBeTruthy();
    expect((dialog.getByRole("button", { name: "Finish build" }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("stays open when stock ran short, and marks the row with what is there", async () => {
    const dialog = await open();
    server.short = true;
    submit(dialog);
    await waitFor(() => expect(dialog.getByText("Only 1 there")).toBeTruthy());
    expect(screen.getByRole("dialog")).toBeTruthy();
  });

  it("suggests a part amount rounded up, as the server counts it", async () => {
    server.first = 0.125;
    const dialog = await open();
    expect(amount(dialog, "Acme").value).toBe("0.13");
    expect((dialog.getByRole("button", { name: "Finish build" }) as HTMLButtonElement).disabled).toBe(false);
    submit(dialog);
    await waitFor(() => expect(sent()).toMatchObject({ take: [{ quantity: 0.13 }, { quantity: 2 }] }));
  });

  const onlyClose = (dialog: ReturnType<typeof within>) => {
    expect(dialog.queryByRole("button", { name: "Finish build" })).toBeNull();
    expect(dialog.queryByRole("textbox")).toBeNull();
    expect(dialog.getAllByRole("button", { name: "Close" })).not.toHaveLength(0);
  };

  it("offers only Close once the build it was opened for is finished elsewhere", async () => {
    const dialog = await open();
    Object.assign(server, { id: null, started: "2026-01-03T00:00:00Z" });
    await client.invalidateQueries({ queryKey: ["guide-build"] });
    expect(await dialog.findByRole("alert")).toHaveTextContent("This build was finished elsewhere.");
    onlyClose(dialog);
    expect(sent()).toBeUndefined();
  });

  it("shows the server's refusal the same way, having sent the build it was opened for", async () => {
    const dialog = await open();
    server.refuse = "build_changed";
    submit(dialog);
    expect(await dialog.findByRole("alert")).toHaveTextContent("This build changed elsewhere.");
    onlyClose(dialog);
    expect(sent()).toMatchObject({ build: 3, started_at: "2026-01-02T03:04:05Z" });
  });
});
