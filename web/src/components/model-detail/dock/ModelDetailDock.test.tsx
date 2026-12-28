import { act, render, screen } from "@testing-library/react";
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

import type { ModelDetail } from "@/api/types";
import { ModelDetailProvider, type ModelDetailContextValue } from "./ModelDetailContext";
import { ModelDetailDock } from "./ModelDetailDock";
import { StackedPanels } from "./StackedPanels";
import { LAYOUT_KEY } from "./layoutStore";
import i18n from "i18next";
import { PANEL_TITLE_KEYS } from "./panelMeta";

// Card internals are covered elsewhere; here each is a single identifiable div.
const { stub } = vi.hoisted(() => ({ stub: (testId: string) => () => <div data-testid={testId} /> }));
vi.mock("@/components/model-detail/StudioWorkspace", () => ({ StudioWorkspace: stub("card-studio") }));
vi.mock("@/components/model-detail/RelatedModels", () => ({ RelatedModels: stub("card-related") }));
vi.mock("@/components/model-detail/cards/DescriptionCard", () => ({ DescriptionCard: stub("card-description") }));
vi.mock("@/components/model-detail/cards/TagsLinksCard", () => ({ TagsLinksCard: stub("card-tags-links") }));
vi.mock("@/components/model-detail/cards/GcodeProfilesCard", () => ({ GcodeProfilesCard: stub("card-gcode") }));
vi.mock("@/components/model-detail/cards/PrintHistoryCard", () => ({ PrintHistoryCard: stub("card-history") }));
vi.mock("@/components/model-detail/cards/FilesDocsCard", () => ({
  FilesDocsCard: ({ fill }: { fill?: boolean }) => <div data-testid="card-files" data-fill={String(!!fill)} />,
}));
vi.mock("@/components/model-detail/cards/RevisionsCard", () => ({ RevisionsCard: stub("card-revisions") }));
vi.mock("@/components/model-detail/cards/NotesCard", () => ({ NotesCard: stub("card-notes") }));
vi.mock("@/components/model-detail/cards/PrintTipsCard", () => ({ PrintTipsCard: stub("card-tips") }));
vi.mock("@/components/model-detail/cards/SpecsCard", () => ({ SpecsCard: stub("card-specs") }));
vi.mock("@/components/model-detail/cards/AssemblyGuideCard", () => ({ AssemblyGuideCard: stub("card-guide") }));
vi.mock("@/components/model-detail/cards/BillOfMaterialsCard", () => ({ BillOfMaterialsCard: stub("card-bom") }));

const value = {
  model: { id: 1, slug: "m", name: "M" } as ModelDetail,
  editMode: false,
  setEditMode: vi.fn(),
  relocateOpen: false,
  setRelocateOpen: vi.fn(),
  studio: { selection: undefined, glbable: [], others: [], onSelectAssembly: vi.fn(), onSelectSaved: vi.fn(), chosen: false,
      onSelectFile: vi.fn(), onViewIn3D: vi.fn() },
} as ModelDetailContextValue;

beforeAll(() => {
  vi.stubGlobal(
    "ResizeObserver",
    class {
      observe() {}
      unobserve() {}
      disconnect() {}
    },
  );
  // dockview sizes itself from layout metrics jsdom doesn't compute.
  vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockReturnValue({
    x: 0, y: 0, top: 0, left: 0, right: 1200, bottom: 800, width: 1200, height: 800, toJSON: () => ({}),
  });
  Object.defineProperty(HTMLElement.prototype, "clientWidth", { configurable: true, value: 1200 });
  Object.defineProperty(HTMLElement.prototype, "clientHeight", { configurable: true, value: 800 });
});

beforeEach(() => localStorage.clear());

describe("ModelDetailDock", () => {
  it("renders a tab for every registry panel in the default layout", async () => {
    render(
      <ModelDetailProvider value={value}>
        <ModelDetailDock />
      </ModelDetailProvider>,
    );
    for (const title of Object.values(PANEL_TITLE_KEYS).map((k) => i18n.t(k))) {
      expect(await screen.findByText(title)).toBeInTheDocument();
    }
  });

  it("falls back to the default layout when the saved one is corrupt", async () => {
    localStorage.setItem(LAYOUT_KEY, "{broken");
    render(
      <ModelDetailProvider value={value}>
        <ModelDetailDock />
      </ModelDetailProvider>,
    );
    expect(await screen.findByText(i18n.t(PANEL_TITLE_KEYS.notes))).toBeInTheDocument();
  });
});

describe("ModelDetailDock sizing", () => {
  it("fills the Files panel so the explorer list is the only scroller", async () => {
    render(
      <ModelDetailProvider value={value}>
        <ModelDetailDock />
      </ModelDetailProvider>,
    );
    expect((await screen.findByTestId("card-files")).getAttribute("data-fill")).toBe("true");
  });

  it("measures its height from <main>'s scroll offset, not window.scrollY", () => {
    const rect = HTMLElement.prototype.getBoundingClientRect as unknown as ReturnType<typeof vi.fn>;
    const orig = rect.getMockImplementation();
    // The dock sits 200px below <main>'s content top; <main> is scrolled 100px.
    rect.mockImplementation(function (this: HTMLElement) {
      const top = this.dataset.testid === "model-detail-dock" ? 100 : 0;
      return { x: 0, y: top, top, left: 0, right: 1200, bottom: top + 800, width: 1200, height: 800, toJSON: () => ({}) } as DOMRect;
    });
    const innerHeight = window.innerHeight;
    vi.stubGlobal("innerHeight", 1000);
    try {
      const { container } = render(
        <main>
          <ModelDetailProvider value={value}>
            <ModelDetailDock />
          </ModelDetailProvider>
        </main>,
      );
      // Scroll <main>, then re-measure on resize.
      const main = container.querySelector("main") as HTMLElement;
      Object.defineProperty(main, "scrollTop", { configurable: true, value: 100 });
      act(() => void window.dispatchEvent(new Event("resize")));
      expect(screen.getByTestId("model-detail-dock").style.height).toBe("776px");
    } finally {
      rect.mockImplementation(orig!);
      vi.stubGlobal("innerHeight", innerHeight);
    }
  });
});

describe("StackedPanels (<900px fallback)", () => {
  it("renders every panel body stacked, left column first, with no dock", () => {
    render(
      <ModelDetailProvider value={value}>
        <StackedPanels />
      </ModelDetailProvider>,
    );
    expect(screen.queryByTestId("model-detail-dock")).toBeNull();
    const ids = Array.from(document.querySelectorAll("[data-testid^='card-']")).map((el) => el.getAttribute("data-testid"));
    expect(ids).toEqual([
      "card-studio", "card-description", "card-tags-links", "card-related",
      "card-gcode", "card-history", "card-files", "card-revisions", "card-notes", "card-tips", "card-specs", "card-guide", "card-bom",
    ]);
  });
});
