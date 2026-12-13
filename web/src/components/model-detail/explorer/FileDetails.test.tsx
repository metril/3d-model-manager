import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { ExplorerContext, type ExplorerContextValue } from "@/components/model-detail/explorer/explorerContext";
import { FileDetails } from "@/components/model-detail/explorer/FileDetails";
import { fileStat } from "@/components/model-detail/explorer/fileMeta";
import type { FileOut, ModelDetail } from "@/api/types";

const base = { revision_id: 1, storage_path: "", blob_hash: "h", size: 1, mtime: null, verified_at: "2026-01-01", meta: null, thumb_ready: false, glb_status: null, glb_preview_ready: false };
const model = { id: 1 } as unknown as ModelDetail;
const part = (id: number, rel_path: string, extra: Partial<FileOut> = {}) => ({ ...base, id, rel_path, format: "stl", kind: "mesh", ...extra }) as FileOut;
const print = part(9, "pod + 2 more.gcode.3mf", {
  format: "gcode_3mf",
  kind: "sliced",
  parts: [
    { file_id: 1, name: "pod.stl", count: 1 },
    { file_id: null, name: "lid.stl", count: 1 },
    { file_id: 2, name: "foot.stl", count: 2 },
  ],
});

function renderDrawer(file: FileOut, files: FileOut[], revealFile = vi.fn()) {
  const ctx = { files, revealFile, reveal: null } as unknown as ExplorerContextValue;
  const qc = new QueryClient();
  render(
    <QueryClientProvider client={qc}>
      <ExplorerContext.Provider value={ctx}>
        <FileDetails file={file} model={model} />
      </ExplorerContext.Provider>
    </QueryClientProvider>,
  );
  return revealFile;
}

describe("FileDetails parts", () => {
  it("lists a print's parts; linked ones reveal their file, unlinked are plain text", () => {
    const reveal = renderDrawer(print, [part(1, "a/pod.stl"), part(2, "a/foot.stl"), print]);
    expect(screen.getByText("Contains")).toBeInTheDocument();
    expect(screen.getByText("lid")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Show lid in the file list" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Show foot in the file list" }));
    expect(reveal).toHaveBeenCalledWith(2);
    expect(screen.getByRole("button", { name: "Show foot in the file list" })).toHaveTextContent("foot ×2");
  });
  it("lists the prints a part is in", () => {
    const reveal = renderDrawer(part(1, "a/pod.stl", { printed_in: [9, 77] }), [print]);
    expect(screen.getByText("Printed in")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Show pod + 2 more.gcode.3mf in the file list" }));
    expect(reveal).toHaveBeenCalledWith(9);
  });
  it("shows nothing extra for ordinary files", () => {
    renderDrawer(part(5, "x.stl"), []);
    expect(screen.queryByText("Contains")).toBeNull();
    expect(screen.queryByText("Printed in")).toBeNull();
  });
  it("adds a short part count to a print's row stat", () => {
    const withMeta = { ...print, meta: { plate_count: null, print_time_s: null, filament_g: 12 } } as unknown as FileOut;
    expect(fileStat(withMeta)).toBe("12 g · 3 parts");
    expect(fileStat({ ...withMeta, parts: print.parts?.slice(0, 2) })).toBe("12 g");
  });
});
