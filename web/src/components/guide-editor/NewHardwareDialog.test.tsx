import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { HardwareOut } from "@/api/types";
import { NewHardwareDialog } from "./NewHardwareDialog";
import "@/i18n";

const sent = vi.hoisted(() => [] as { spec: unknown }[]);
vi.mock("@/api/client", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/api/client")>()),
  api: {
    get: async () => [],
    patch: async (_url: string, body: { spec: unknown }) => {
      sent.push(body);
      return { id: 1 };
    },
  },
}));
vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });

const edit = (category: string, spec: object) =>
  render(
    <QueryClientProvider client={new QueryClient()}>
      <NewHardwareDialog editing={{ id: 1, name: "x", category, spec: { category, ...spec }, notes: null } as unknown as HardwareOut} onClose={() => {}} />
    </QueryClientProvider>,
  );
const set = (label: string, value: string) => fireEvent.change(screen.getByLabelText(label), { target: { value } });
async function save() {
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  await waitFor(() => expect(sent).toHaveLength(1));
  return sent[0]!.spec;
}

describe("editing a catalogue entry", () => {
  beforeEach(() => {
    sent.length = 0;
  });

  it("clears what is emptied", async () => {
    edit("custom", { kind: "Clip", label: "cable", size: [1, 2, 3], fields: { holes: 1 }, finish: "black" });
    for (const label of ["Which", "Size X", "Size Y", "Size Z", "Details"]) set(label, "");
    expect(await save()).toEqual({ category: "custom", kind: "Clip", finish: "black" });
  });

  it("leaves a disc's diameter behind when it becomes a block", async () => {
    edit("magnet", { shape: "disc", diameter: 8, thickness: 2, grade: "N52" });
    set("Shape", "block");
    set("Length", "10");
    set("Width", "5");
    expect(await save()).toEqual({ category: "magnet", shape: "block", length: 10, width: 5, thickness: 2, grade: "N52" });
  });
});
