import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import "@/i18n";
import { ExportDialog } from "./ExportDialog";

const server = vi.hoisted(() => ({ counted: [] as unknown[], posted: [] as unknown[], hold: false }));

vi.mock("@/api/client", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/api/client")>()),
  api: {
    post: async (_url: string, body: { files: string }) => {
      server.counted.push(body);
      if (server.hold) await new Promise(() => {});
      return { parts: 3, files: 2, bytes: 10 };
    },
  },
}));

const selected = { ids: [1], groups: [], exclude: [] };
const match = { q: "m3" };
const open = () =>
  render(
    <QueryClientProvider client={new QueryClient()}>
      <ExportDialog selected={selected} match={match} onClose={() => {}} />
    </QueryClientProvider>,
  );

describe("export dialog", () => {
  beforeEach(() => {
    Object.assign(server, { counted: [], posted: [], hold: false });
    vi.stubGlobal("fetch", async (_url: string, init: { body: string }) => {
      server.posted.push(JSON.parse(init.body));
      return new Response(new Blob(["PK"]));
    });
    URL.createObjectURL = () => "blob:x";
    URL.revokeObjectURL = () => {};
    HTMLAnchorElement.prototype.click = vi.fn();
  });

  it.each([
    ["selected", selected],
    ["matching", { match }],
  ])("sends the %s parts", async (what, choice) => {
    open();
    fireEvent.change(screen.getByLabelText("Parts"), { target: { value: what } });
    fireEvent.change(screen.getByLabelText("Files"), { target: { value: "cad" } });
    fireEvent.click(screen.getByRole("button", { name: "Export" }));
    await waitFor(() => expect(server.posted).toEqual([{ ...choice, files: "cad" }]));
    expect(server.counted).toContainEqual({ ...choice, files: "cad", count: true });
  });

  it("downloads the whole catalogue by its address", async () => {
    const clicked: string[] = [];
    HTMLAnchorElement.prototype.click = function (this: HTMLAnchorElement) {
      clicked.push(this.getAttribute("href") ?? "");
    };
    open();
    fireEvent.change(screen.getByLabelText("Parts"), { target: { value: "all" } });
    fireEvent.click(screen.getByRole("button", { name: "Export" }));
    expect(clicked).toEqual(["/api/hardware/export?files=all"]);
    expect(server.posted).toEqual([]);
  });

  it("says counting, not the counts of the choice before", async () => {
    open();
    expect(await screen.findByText(/3 parts/)).toBeTruthy();
    server.hold = true;
    fireEvent.change(screen.getByLabelText("Files"), { target: { value: "none" } });
    await waitFor(() => expect(screen.getByRole("status").textContent).toBe("Counting..."));
  });
});
