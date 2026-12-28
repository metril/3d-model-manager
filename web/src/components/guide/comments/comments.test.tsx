import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import { guideCommentsChanged } from "@/api/guideComments";
import { outlineKey } from "@/api/guides";
import { CommentsButton } from "./CommentsButton";

afterEach(() => vi.unstubAllGlobals());

const comment = (id: number, step_id: string | null, body: string, can = false) => ({
  id,
  step_id,
  body,
  author: { id: 2, name: "Sam" },
  created_at: "2026-12-27T10:00:00Z",
  resolved_at: null,
  resolved_by: null,
  can_edit: can,
  can_resolve: can,
  can_delete: can,
});

function serve() {
  const sent: { method: string; url: string; body?: unknown }[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn((url: string, init?: RequestInit) => {
      const method = init?.method ?? "GET";
      sent.push({ method, url, body: init?.body ? JSON.parse(init.body as string) : undefined });
      const json = (body: unknown) => Promise.resolve(new Response(JSON.stringify(body)));
      if (url.endsWith("/auth/me")) return json({ id: 1, role: "member", permissions: ["library:write"] });
      if (url.endsWith("/outline")) return json({ sections: [{ id: "s", title: "S", steps: [{ id: "a", title: "Frame" }] }] });
      if (method !== "GET") return json(comment(9, null, "x"));
      return json({
        items: [comment(1, "a", "<b>tight</b>", true), comment(2, "old", "lost one"), comment(3, null, "all of it")],
        next_cursor: null,
      });
    }),
  );
  return sent;
}

const show = () =>
  render(
    <QueryClientProvider client={new QueryClient()}>
      <CommentsButton revisionId={3} count={3} />
    </QueryClientProvider>,
  );

it("lists the guide's comments as plain text, the gone steps' apart, and writes and resolves", async () => {
  const sent = serve();
  show();
  fireEvent.click(screen.getByRole("button", { name: "All comments, 3 open" }));

  expect(await screen.findByText("<b>tight</b>")).toBeInTheDocument();
  expect(await screen.findByText("1. Frame")).toBeInTheDocument();
  expect(within(screen.getByRole("region", { name: "Earlier steps" })).getByText("lost one")).toBeInTheDocument();
  expect(screen.getAllByRole("button", { name: "Resolve" })).toHaveLength(1);

  fireEvent.click(screen.getByRole("button", { name: "Resolve" }));
  fireEvent.change(screen.getByRole("textbox", { name: "Add a comment" }), { target: { value: "  hello " } });
  fireEvent.click(screen.getByRole("button", { name: "Post" }));
  await waitFor(() => expect(sent.filter((r) => r.method !== "GET")).toHaveLength(2));
  expect(sent.find((r) => r.method === "PATCH")).toMatchObject({ url: "/api/guide-comments/1", body: { resolved: true } });
  expect(sent.find((r) => r.method === "POST")).toMatchObject({
    url: "/api/revisions/3/guide/comments",
    body: { body: "hello" },
  });
});

it("keeps a comment being edited through a switch of tab", async () => {
  serve();
  show();
  fireEvent.click(screen.getByRole("button", { name: "All comments, 3 open" }));
  fireEvent.click(await screen.findByRole("button", { name: "Edit" }));
  fireEvent.change(screen.getByRole("textbox", { name: "Comment" }), { target: { value: "longer screw" } });
  fireEvent.click(screen.getByRole("button", { name: "Resolved" }));
  await waitFor(() => expect(screen.queryByRole("button", { name: "Resolved", pressed: true })).not.toBeNull());
  fireEvent.click(screen.getByRole("button", { name: "Open" }));
  expect(await screen.findByDisplayValue("longer screw")).toBeInTheDocument();
});

it("gives the focus back to the button on Escape", async () => {
  serve();
  show();
  const button = screen.getByRole("button", { name: "All comments, 3 open" });
  button.focus();
  fireEvent.click(button);
  fireEvent.keyDown(await screen.findByRole("dialog"), { key: "Escape" });
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  await waitFor(() => expect(button).toHaveFocus());
});

it("puts an event's counts into the cached outline without reading it again", () => {
  const client = new QueryClient();
  const step = (id: string) => ({ id, open_comments: 0 });
  client.setQueryData(outlineKey(3), { open_comments: 0, sections: [{ id: "s", steps: [step("a"), step("b")] }] });
  const event = { type: "guide.comments_changed", revision_id: 3 } as const;
  void guideCommentsChanged(client, { ...event, open_comments: 2, step_id: "a", step_open_comments: 1 });
  expect(client.getQueryState(outlineKey(3))!.isInvalidated).toBe(false);
  expect(client.getQueryData(outlineKey(3))).toMatchObject({
    open_comments: 2,
    sections: [{ steps: [{ open_comments: 1 }, { open_comments: 0 }] }],
  });
});
