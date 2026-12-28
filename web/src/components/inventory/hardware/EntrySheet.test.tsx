import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { createRef } from "react";
import { describe, expect, it, vi } from "vitest";

import { EntrySheet } from "./EntrySheet";
import "@/i18n";

vi.mock("@/api/client", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/api/client")>()),
  api: {
    get: async (url: string) =>
      url === "/hardware/kinds"
        ? []
        : { id: 1, name: "Clip", category: "custom", spec: { category: "custom", kind: "Clip" }, files: [], sources: [], can_edit: true, notes: null },
  },
}));
vi.mock("@/api/auth", () => ({ useAuth: () => ({ can: () => true, data: { id: 1 } }) }));
vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });

describe("an entry's sheet", () => {
  it("gives the focus back to what opened a form", async () => {
    render(
      <QueryClientProvider client={new QueryClient()}>
        <EntrySheet id={1} onClose={() => {}} opener={createRef<HTMLElement>()} />
      </QueryClientProvider>,
    );
    const edit = await screen.findByRole("button", { name: "Edit part" });
    edit.focus();
    fireEvent.click(edit);
    fireEvent.click(await screen.findByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(document.activeElement?.textContent).toBe("Edit part"));
  });
});
