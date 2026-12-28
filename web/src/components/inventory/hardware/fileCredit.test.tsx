import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen } from "@testing-library/react";
import type { ReactNode } from "react";
import { describe, expect, it, vi } from "vitest";

import type { HardwareOut } from "@/api/types";
import "@/i18n";
import { HardwareFiles } from "./HardwareFiles";
import { ExportDialog } from "./import/ExportDialog";
import { useUploads } from "./uploads";

const posted = vi.hoisted(() => [] as unknown[]);
vi.mock("@/api/client", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/api/client")>()),
  api: {
    get: async () => [],
    post: async (_url: string, body: { ids?: number[] }) => {
      posted.push(body);
      return { parts: 1, files: 3, bytes: 1, sourced: body.ids ? 1 : 3 };
    },
  },
}));
vi.mock("@/api/auth", () => ({ useAuth: () => ({ can: () => false, data: { id: 2 } }) }));

const wrap = (node: ReactNode) => render(<QueryClientProvider client={new QueryClient()}>{node}</QueryClientProvider>);

function Files({ hardware }: { hardware: HardwareOut }) {
  return <HardwareFiles hardware={hardware} uploads={useUploads()} onView={() => {}} />;
}

const file = { kind: "cad" as const, size: 10, source_id: null, cad_state: null, cad_error: null };

describe("file credit", () => {
  it("shows where a file came from and its licence, linking only web addresses", () => {
    const files = [
      { ...file, id: 1, name: "a.step", source_url: "https://cad.example.com/a", license: "CC-BY-4.0" },
      { ...file, id: 2, name: "b.step", source_url: "javascript:alert(1)", license: null, licenses: [{ name: "CC0-1.0" }] },
    ];
    wrap(<Files hardware={{ id: 1, files, sources: [], shape: { solids: [] } } as unknown as HardwareOut} />);
    const link = screen.getByRole("link", { name: "cad.example.com" });
    expect(link.getAttribute("href")).toBe("https://cad.example.com/a");
    expect(link.getAttribute("rel")).toBe("noopener noreferrer");
    const [a, b] = screen.getAllByRole("listitem").map((li) => li.textContent);
    expect(a).toContain("CC-BY-4.0");
    expect(b).toContain("CC0-1.0");
    expect(document.querySelector('a[href^="javascript"]')).toBeNull();
    expect(screen.getByRole("link", { name: "Shape STEP" }).getAttribute("href")).toBe("/api/hardware/1/shape.step");
    expect(screen.getByRole("link", { name: "Shape STL" }).getAttribute("href")).toBe("/api/hardware/1/shape.stl");
  });

  it("says how many exported files came from another site", async () => {
    wrap(<ExportDialog selected={{ ids: [4] }} onClose={() => {}} />);
    expect(await screen.findByText("1 file came from another site.")).toBeTruthy();
    fireEvent.change(screen.getByLabelText("Parts"), { target: { value: "all" } });
    expect(await screen.findByText("3 files came from another site.")).toBeTruthy();
    expect(posted).toEqual([
      { ids: [4], files: "all", count: true },
      { files: "all", count: true },
    ]);
  });
});

describe("bad stored licences", () => {
  it("still shows the files", () => {
    const files = [
      { ...file, id: 1, name: "a.step", license: null, licenses: [null] },
      { ...file, id: 2, name: "b.step", license: null, licenses: [null, 5, { name: 7 }, { name: "MIT" }] },
      { ...file, id: 3, name: "c.step", license: null, licenses: "MIT" },
    ];
    wrap(<Files hardware={{ id: 1, files, sources: [] } as unknown as HardwareOut} />);
    const [a, b, c] = screen.getAllByRole("listitem").map((li) => li.textContent);
    expect(a).toContain("a.step");
    expect(b).toContain("MIT");
    expect(b).not.toContain("7");
    expect(c).toContain("c.step");
  });
});
