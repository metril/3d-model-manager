import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { emptyStep, summaryOf } from "@/components/guide-editor/draft";
import { GuideEditorPage } from "./GuideEditorPage";

const { uploadFile } = vi.hoisted(() => ({ uploadFile: vi.fn() }));
vi.mock("@/api/upload", () => ({ uploadFile, DuplicateUploadError: class extends Error {} }));
vi.mock("@tanstack/react-router", () => ({
  getRouteApi: () => ({ useParams: () => ({ slug: "lamp" }), useNavigate: () => vi.fn() }),
  Link: ({ children }: { children: ReactNode }) => <a>{children}</a>,
  useBlocker: () => ({ status: "idle" }),
}));
vi.mock("@/components/model-detail/dock/ViewerStateContext", () => ({
  ViewerStateProvider: ({ children }: { children: ReactNode }) => children,
}));
vi.mock("@/components/model-detail/dock/viewerState", () => {
  const snapshot = { actionId: null, selected: [] };
  const playback = {
    subscribe: () => () => {},
    getSnapshot: () => snapshot,
    setDraft: () => {},
    setRetry: () => {},
    stop: () => {},
    show: () => {},
    select: () => {},
  };
  return { useViewerState: () => ({ assembly: null, playback, actions: new Map() }) };
});
vi.mock("@/components/guide-editor/EditorStage", () => ({ EditorStage: () => null }));

const one = { ...emptyStep("s1", "One"), actions: [{ id: "a1", text: "do", adds: [], moves: [] }] };

/** A server with one step, on version 3 of the model until `replace`d by 4. */
let server: ReturnType<typeof serve>;
function serve() {
  const state = {
    current: 3,
    guides: { 3: { version: 1, step: one } } as Record<number, { version: number; step: typeof one } | undefined>,
    patches: [] as { revision: number; headers: Record<string, string>; operations: { op: string; step?: typeof one }[] }[],
  };
  const fetch = vi.fn((url: string, init?: RequestInit) => {
    const json = (body: unknown, status = 200) => Promise.resolve(new Response(JSON.stringify(body), { status }));
    if (url.endsWith("/auth/me")) return json({ id: 1, role: "member", permissions: ["library:write"] });
    if (url.endsWith("/models/lamp"))
      return json({ id: 1, slug: "lamp", name: "Lamp", created_by_user_id: 1, current_revision: { id: state.current, files: [] } });
    const found = /revisions\/(\d+)\/guide(\/\w+)?/.exec(url);
    if (!found) return json({ actions: [], pages: [], items: [], components: [] });
    const revision = Number(found[1]);
    const guide = state.guides[revision];
    if (init?.method === "PATCH") {
      const sent = JSON.parse(init.body as string);
      state.patches.push({ revision, headers: init.headers as Record<string, string>, operations: sent.operations });
      if (revision !== state.current) return json({ code: "not_current", detail: "not current" }, 409);
      const step = sent.operations.find((o: { op: string }) => o.op === "put_step")?.step ?? guide!.step;
      const version = (guide?.version ?? 0) + 1;
      state.guides[revision] = { version, step };
      return json({ version, revision_id: revision, removed: [], warnings: [], steps: [{ ...summaryOf(step), section: "s", version }] });
    }
    if (!guide) return json({ code: "no_guide", detail: "none" }, 404);
    const step = { ...guide.step, section: "s", version: guide.version };
    if (found[2] === "/outline")
      return json({
        version: guide.version,
        revision_id: revision,
        can_edit: true,
        warning_count: 0,
        notes: [],
        parts: [],
        items: [],
        tools: [],
        sections: [{ id: "s", title: "Frame", steps: [{ ...summaryOf(guide.step), version: guide.version }] }],
      });
    if (found[2] === "/steps") return json({ version: guide.version, steps: [step], next_cursor: null });
    return json({ version: guide.version, actions: [], next_cursor: null });
  });
  return Object.assign(state, { fetch });
}

beforeEach(() => {
  server = serve();
  vi.stubGlobal("fetch", server.fetch);
});
afterEach(() => vi.unstubAllGlobals());

async function open() {
  const view = render(
    <QueryClientProvider client={new QueryClient()}>
      <GuideEditorPage />
    </QueryClientProvider>,
  );
  await screen.findByDisplayValue("One");
  return view;
}
const title = () => screen.getByRole("textbox", { name: "Title" });
const rename = (to: string) => fireEvent.change(title(), { target: { value: to } });
const save = () => fireEvent.click(screen.getByRole("button", { name: "Save" }));

it("adds a photo to the step as it is when the upload ends, not as it was", async () => {
  let done!: () => void;
  uploadFile.mockImplementationOnce(() => new Promise<void>((resolve) => (done = resolve)));
  const { container } = await open();
  const file = new File(["x"], "a.jpg", { type: "image/jpeg" });
  fireEvent.change(container.querySelector('input[type="file"]')!, { target: { files: [file] } });
  rename("Newer");
  save();
  await waitFor(() => expect(screen.getByRole("button", { name: "Save" })).toBeDisabled());
  done();
  expect(await screen.findByRole("textbox", { name: "Caption of guide/a.jpg" })).toBeInTheDocument();
  expect(title()).toHaveValue("Newer");
});

it("saves onto the guide of a model version uploaded meanwhile", async () => {
  await open();
  rename("Mine");
  server.current = 4;
  server.guides[4] = { version: 1, step: one };
  save();
  await waitFor(() => expect(server.patches.map((p) => p.revision)).toEqual([3, 4]));
  expect(server.patches[1].headers["If-Match"]).toBe('"v1"');
  await waitFor(() => expect(screen.getByRole("button", { name: "Save" })).toBeDisabled());
  expect(title()).toHaveValue("Mine");
});

it("asks when the newer version's step differs too", async () => {
  await open();
  rename("Mine");
  server.current = 4;
  server.guides[4] = { version: 1, step: { ...one, title: "Theirs" } };
  save();
  const dialog = await screen.findByRole("dialog");
  expect(within(dialog).getAllByText("Theirs").length).toBeGreaterThan(0);
  fireEvent.click(within(dialog).getByRole("button", { name: "Keep mine" }));
  fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));
  await waitFor(() => expect(server.patches.map((p) => p.revision)).toEqual([3, 4]));
  expect(server.patches[1].operations.find((o) => o.op === "put_step")?.step?.title).toBe("Mine");
});

it("offers to make the newer version's guide from the draft when it has none", async () => {
  await open();
  rename("Mine");
  server.current = 4;
  save();
  fireEvent.click(await screen.findByRole("button", { name: "Create guide" }));
  await waitFor(() => expect(server.patches.map((p) => p.revision)).toEqual([3, 4]));
  expect(server.patches[1].headers["If-None-Match"]).toBe("*");
  const put = server.patches[1].operations.filter((o) => o.op.startsWith("put_"));
  expect(put.map((o) => o.op)).toEqual(["put_section", "put_step"]);
  expect(put[1].step?.title).toBe("Mine");
});

it("keeps the direction while 0.5 is typed", async () => {
  const moving = { component: "c", path: [[5, 0, 0], [0, 0, 0]] };
  server.guides[3] = { version: 1, step: { ...one, actions: [{ ...one.actions[0], moves: [moving as never] }] } };
  await open();
  const distance = () => screen.getByRole("textbox", { name: "Distance" });
  for (const value of ["", "0", "0.", "0.5"]) fireEvent.change(distance(), { target: { value } });
  expect(distance()).toHaveValue("0.5");
  expect(screen.getByRole("combobox", { name: "Direction" })).toHaveValue("left");
});
