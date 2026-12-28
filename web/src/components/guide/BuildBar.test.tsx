import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { GuideBuild, GuideOutline, ModelDetail } from "@/api/types";
import { BuildBar } from "@/components/guide/BuildBar";
import "@/i18n";

const { calls, server } = vi.hoisted(() => ({ calls: [] as [string, string, unknown][], server: { copies: 1, done: 1, steps: [] as string[], last: null as object | null } }));

const build = (): GuideBuild => ({
  id: null,
  copies: server.copies,
  started_at: "2026-01-02T03:04:05Z",
  reading: false,
  parts: [{ id: "a", needed: 2, done: server.done, printing: 0, queued: 0, missing: 1, ticked: false, print: null }],
  items: [],
  last_finished: server.last as never,
  cost: { print: 0, bought: 0, total: 0, complete: true, currency: "EUR", unpriced: [] },
});

vi.mock("@/api/client", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/api/client")>()),
  api: {
    get: async (url: string) => (url.endsWith("/progress") ? { step: server.steps, part: [], item: [], tool: [] } : build()),
    put: async (url: string, body: { copies: number }) => {
      calls.push(["put", url, body]);
      await new Promise((done) => setTimeout(done, 20));
      server.copies = body.copies;
      return build();
    },
    post: async (url: string, body: unknown) => {
      calls.push(["post", url, body]);
      return url.endsWith("/undo") ? build() : { id: 5, finished_at: "" };
    },
  },
}));
vi.mock("@/api/auth", () => ({ useAuth: () => ({ can: () => false }) }));

const guide = { revision_id: 1, parts: [{ id: "a" }] } as unknown as GuideOutline;

function show() {
  render(
    <QueryClientProvider client={new QueryClient()}>
      <BuildBar model={{ id: 1 } as ModelDetail} guide={guide} />
    </QueryClientProvider>,
  );
  return waitFor(() => expect((screen.getByLabelText("Copies") as HTMLInputElement).value).toBe("1"));
}

const confirm = () => within(screen.getByRole("dialog")).getByRole("button", { name: "Finish build" });

describe("BuildBar", () => {
  beforeEach(() => {
    calls.length = 0;
    server.copies = 1;
    server.done = 1;
    server.steps = [];
    server.last = null;
  });

  it("finishes and undoes once, however often it is clicked", async () => {
    await show();
    fireEvent.click(screen.getByRole("button", { name: "Finish build" }));
    const button = confirm();
    fireEvent.click(button);
    fireEvent.click(button);
    const undo = await screen.findByRole("button", { name: "Undo" });
    expect(calls.filter(([, url]) => url.endsWith("/finish"))).toHaveLength(1);
    fireEvent.click(undo);
    fireEvent.click(undo);
    await waitFor(() => expect(screen.queryByRole("button", { name: "Undo" })).toBeNull());
    expect(calls.filter(([, url]) => url.endsWith("/undo"))).toHaveLength(1);
  });

  it("saves the typed copies, then finishes, when Finish is clicked straight away", async () => {
    await show();
    const field = screen.getByLabelText("Copies");
    fireEvent.change(field, { target: { value: "3" } });
    fireEvent.blur(field);
    // As in a browser, where the blur renders before the click arrives.
    await new Promise((done) => setTimeout(done, 5));
    fireEvent.click(screen.getByRole("button", { name: "Finish build" }));
    fireEvent.click(confirm());
    await waitFor(() => expect(calls).toHaveLength(2));
    expect(calls.map(([method]) => method)).toEqual(["put", "post"]);
    expect(calls[1][2]).toEqual({ build: null, started_at: "2026-01-02T03:04:05Z", copies: 3, take: [] });
  });

  it("does not finish a build with nothing printed or ticked, and says why", async () => {
    server.done = 0;
    await show();
    const finish = screen.getByRole("button", { name: "Finish build" });
    expect(finish.getAttribute("aria-disabled")).toBe("true");
    fireEvent.click(finish);
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(screen.getByRole("status").textContent).toBe("Nothing printed or ticked yet.");
  });

  it("finishes a build with only steps ticked", async () => {
    server.done = 0;
    server.steps = ["s1"];
    await show();
    await waitFor(() => expect(screen.getByRole("button", { name: "Finish build" }).getAttribute("aria-disabled")).toBeNull());
  });

  it("offers Undo for the finished build after a reload, while it can be undone", async () => {
    server.done = 0;
    server.last = { id: 9, finished_at: "2026-01-03T00:00:00Z", can_undo: true };
    await show();
    fireEvent.click(await screen.findByRole("button", { name: "Undo" }));
    await waitFor(() => expect(calls.at(-1)?.[1]).toBe("/guide-builds/9/undo"));
  });

  it("offers no Undo once something new was started", async () => {
    server.last = { id: 9, finished_at: "2026-01-03T00:00:00Z", can_undo: true };
    await show();
    expect(screen.queryByRole("button", { name: "Undo" })).toBeNull();
  });
});
