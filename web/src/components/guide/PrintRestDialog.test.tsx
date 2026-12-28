import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import type { GuideBuild, GuideBuildPart, GuideOutline, ModelDetail } from "@/api/types";
import { PrintRestDialog } from "@/components/guide/PrintRestDialog";
import "@/i18n";

vi.mock("@/api/auth", () => ({ useAuth: () => ({ can: () => true }) }));
vi.mock("@/api/features", () => ({ useFeatures: () => ({ data: undefined }) }));
vi.mock("@/components/print/PrintDialog", () => ({ PrintDialog: () => null }));

const part = (id: string): GuideBuildPart => ({
  id, needed: 2, done: 0, printing: 0, queued: 0, missing: 2, ticked: false,
  print: { file_id: 9, plate: 1, gives: 1, runs: 2 },
});
const line = (id: string, path: string) => ({ id, name: id, quantity: 2, ref: { path, part: null } });

describe("PrintRestDialog", () => {
  it("adds up what two lines of the same part miss", () => {
    render(
      <QueryClientProvider client={new QueryClient()}>
        <PrintRestDialog
          model={{ id: 1, current_revision: { files: [{ id: 9, rel_path: "a.gcode.3mf" }] } } as unknown as ModelDetail}
          guide={{ revision_id: 1, parts: [line("left", "leg.stl"), line("right", "leg.stl")] } as unknown as GuideOutline}
          build={{ parts: [part("left"), part("right")] } as GuideBuild}
          onClose={() => {}}
        />
      </QueryClientProvider>,
    );
    const row = screen.getByText("a.gcode.3mf").closest('[role="row"]')!;
    expect(row.querySelectorAll('[role="cell"]')[2].textContent).toBe("4");
  });
});
