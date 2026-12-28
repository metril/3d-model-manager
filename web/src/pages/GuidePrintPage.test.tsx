import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, expect, it, vi } from "vitest";

import { GuidePrintPage } from "./GuidePrintPage";

vi.mock("@tanstack/react-router", () => ({
  getRouteApi: () => ({ useParams: () => ({ slug: "lamp" }) }),
  Link: ({ children }: { children: ReactNode }) => <a>{children}</a>,
}));
const { files } = vi.hoisted(() => ({ files: [] as object[] }));
vi.mock("@/api/library", () => ({
  useModel: () => ({ data: { slug: "lamp", name: "Lamp", current_revision: { id: 3, files } } }),
}));

afterEach(() => vi.unstubAllGlobals());

const step = (id: string, title: string) => ({
  id,
  section: "s",
  version: 1,
  title,
  text: null,
  parts: [],
  hardware: [],
  warnings: [],
  photos: [],
  actions: [{ id: `a-${id}`, text: `do ${title}`, adds: [], moves: [] }],
});
const outline = {
  revision_id: 3,
  version: 1,
  can_edit: false,
  notes: [],
  parts: [],
  items: [],
  tools: [],
  sections: [{ id: "s", title: "Frame", steps: [step("1", "One"), step("2", "Two")] }],
};

it("offers the print dialog once every step and picture is in or has failed", async () => {
  const print = vi.fn();
  vi.stubGlobal("print", print);
  URL.createObjectURL = () => "blob:picture";
  URL.revokeObjectURL = () => {};
  // jsdom loads no images: the load event is fired by hand.
  vi.spyOn(HTMLImageElement.prototype, "complete", "get").mockReturnValue(true);
  vi.stubGlobal(
    "fetch",
    vi.fn((url: string) => {
      const json = (body: unknown) => Promise.resolve(new Response(JSON.stringify(body)));
      if (url.endsWith("/outline")) return json(outline);
      if (url.includes("cursor=next")) return json({ version: 1, next_cursor: null, steps: [step("2", "Two")] });
      if (url.includes("/guide/steps")) return json({ version: 1, next_cursor: "next", steps: [step("1", "One")] });
      if (url.includes("a-1/image")) return Promise.resolve(new Response("png"));
      if (url.includes("a-2/image")) return Promise.resolve(new Response(null, { status: 409 }));
      return json({ public_url: "https://models.example" });
    }),
  );
  render(
    <QueryClientProvider client={new QueryClient()}>
      <GuidePrintPage />
    </QueryClientProvider>,
  );

  const picture = await screen.findByAltText("do One");
  await screen.findByText("do Two");
  expect(await screen.findByLabelText("QR code to this guide")).toBeInTheDocument();
  const button = screen.getByRole("button", { name: /Print/ });
  await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent("1/2"));
  expect(button).toBeDisabled();
  expect(print).not.toHaveBeenCalled();

  fireEvent.load(picture);
  await waitFor(() => expect(button).toBeEnabled());
  expect(print).toHaveBeenCalledTimes(1);
  // The one that failed is left out, its text kept.
  expect(screen.queryByAltText("do Two")).toBeNull();
  expect(screen.getByText("do Two")).toBeInTheDocument();
});

it("prints a step that lists one photo twice", async () => {
  const print = vi.fn();
  vi.stubGlobal("print", print);
  URL.createObjectURL = () => "blob:picture";
  URL.revokeObjectURL = () => {};
  vi.spyOn(HTMLImageElement.prototype, "complete", "get").mockReturnValue(true);
  files.push({ id: 7, rel_path: "a.jpg", kind: "image" });
  const twice = { ...step("1", "One"), actions: [], photos: [{ path: "a.jpg" }, { path: "a.jpg" }] };
  vi.stubGlobal(
    "fetch",
    vi.fn((url: string) => {
      const json = (body: unknown) => Promise.resolve(new Response(JSON.stringify(body)));
      if (url.endsWith("/outline")) return json({ ...outline, sections: [{ id: "s", title: "Frame", steps: [twice] }] });
      if (url.includes("/guide/steps")) return json({ version: 1, next_cursor: null, steps: [twice] });
      return json({});
    }),
  );
  render(
    <QueryClientProvider client={new QueryClient()}>
      <GuidePrintPage />
    </QueryClientProvider>,
  );
  await waitFor(() => expect(document.querySelectorAll("img")).toHaveLength(2));
  document.querySelectorAll("img").forEach((img) => fireEvent.load(img));
  await waitFor(() => expect(print).toHaveBeenCalledTimes(1));
  files.length = 0;
});
