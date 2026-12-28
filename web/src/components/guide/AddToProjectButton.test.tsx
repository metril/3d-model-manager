import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, expect, it, vi } from "vitest";

import type { GuideOutline } from "@/api/types";
import { AddToProjectButton } from "./AddToProjectButton";

vi.mock("@tanstack/react-router", () => ({ Link: ({ children }: { children: ReactNode }) => <a>{children}</a> }));
afterEach(() => vi.unstubAllGlobals());

it("offers only my projects and says what was added", async () => {
  const sent: unknown[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn((url: string, init?: RequestInit) => {
      const json = (body: unknown) => Promise.resolve(new Response(JSON.stringify(body)));
      if (url.endsWith("/auth/me")) return json({ id: 1, role: "admin", permissions: [] });
      if (init?.method === "POST") {
        sent.push([url, JSON.parse(init.body as string)]);
        return json({ added: 2, updated: 0, unchanged: 1 });
      }
      return json([
        { id: 5, name: "Mine", status: "active", created_by_user_id: 1 },
        { id: 6, name: "Theirs", status: "active", created_by_user_id: 2 },
      ]);
    }),
  );
  render(
    <QueryClientProvider client={new QueryClient()}>
      <AddToProjectButton guide={{ revision_id: 3, parts: [{}], items: [] } as unknown as GuideOutline} />
    </QueryClientProvider>,
  );
  fireEvent.click(await screen.findByRole("button", { name: "Add to project" }));
  await screen.findByRole("option", { name: "Mine" });
  expect(screen.queryByRole("option", { name: "Theirs" })).toBeNull();
  fireEvent.change(screen.getByRole("combobox"), { target: { value: "5" } });
  fireEvent.click(screen.getByRole("button", { name: "Add" }));
  expect(await screen.findByText(/Added 2, updated 0, unchanged 1\./)).toBeInTheDocument();
  expect(sent).toEqual([["/api/projects/5/items/from-guide", { revision_id: 3, copies: 1 }]]);
});
