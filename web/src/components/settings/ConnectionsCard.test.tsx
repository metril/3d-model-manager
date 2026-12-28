import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ConnectionsCard } from "@/components/settings/ConnectionsCard";
import { McpSignInCard } from "@/components/settings/McpSignInCard";
import { fakeServer } from "@/components/settings/server/fixtures";

const { getMock, deleteMock, putMock } = vi.hoisted(() => ({ getMock: vi.fn(), deleteMock: vi.fn(), putMock: vi.fn() }));
vi.mock("@/api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/client")>();
  return { ...actual, api: { ...actual.api, get: getMock, delete: deleteMock, put: putMock } };
});

vi.mock("@tanstack/react-router", () => ({
  Link: ({ children, search }: { children: React.ReactNode; search: { tab: string } }) => (
    <a href={`/settings?tab=${search.tab}`}>{children}</a>
  ),
}));

const base = {
  client_name: "Tool",
  scopes: ["library", "slice"],
  created_at: "2026-10-01T00:00:00Z",
  last_used_at: null,
  expires_at: null,
};
const MINE = { ...base, id: 1, client_host: "mine.example.com", username: "admin", mine: true };
const THEIRS = { ...base, id: 2, client_host: "theirs.example.com", username: "kim", mine: false };

function renderIn(node: React.ReactNode) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={qc}>{node}</QueryClientProvider>);
}

beforeEach(() => {
  getMock.mockReset();
  deleteMock.mockReset().mockResolvedValue(undefined);
  putMock.mockReset();
});

describe("ConnectionsCard", () => {
  it("lists tools with areas and names only other people", async () => {
    getMock.mockResolvedValue([MINE, THEIRS]);
    renderIn(<ConnectionsCard />);
    expect(await screen.findByText("mine.example.com")).toBeInTheDocument();
    const lists = screen.getAllByRole("list", { name: / scopes$/ });
    expect(lists).toHaveLength(2);
    expect(lists[0]).toHaveTextContent("ModelslibrarySlicingslice");
    expect(screen.getByText(/User kim/)).toBeInTheDocument();
    expect(screen.queryByText(/User admin/)).not.toBeInTheDocument();
  });

  it("marks only the newest of one person's same tool, with full times on hover", async () => {
    const at = (id: number, created_at: string, over = {}) => ({ ...MINE, id, created_at, ...over });
    getMock.mockResolvedValue([
      at(1, "2026-10-01T08:00:00Z"),
      at(3, "2026-10-01T09:00:00Z"),
      at(4, "2026-10-02T09:00:00Z", { mine: false, username: "kim" }),
    ]);
    renderIn(<ConnectionsCard />);
    const badge = await screen.findByText("Newest");
    expect(screen.getAllByText("Newest")).toHaveLength(1);
    const times = badge.closest("li")!.querySelectorAll("time");
    expect(times[0]).toHaveAttribute("datetime", "2026-10-01T09:00:00Z");
    expect(times[0].title).toMatch(/2026.*\d:\d\d/);
  });

  it("removes only after confirming", async () => {
    getMock.mockResolvedValue([THEIRS]);
    renderIn(<ConnectionsCard />);
    fireEvent.click(await screen.findByRole("button", { name: /^Remove theirs\.example\.com, connected / }));
    expect(deleteMock).not.toHaveBeenCalled();
    const dialog = screen.getByRole("dialog");
    expect(dialog).toHaveTextContent("for kim");
    fireEvent.click(within(dialog).getByRole("button", { name: "Remove" }));
    await waitFor(() => expect(deleteMock).toHaveBeenCalledWith("/settings/connections/2"));
  });

  it("says when there are none", async () => {
    getMock.mockResolvedValue([]);
    renderIn(<ConnectionsCard />);
    expect(await screen.findByText("No connected tools.")).toBeInTheDocument();
  });
});

describe("McpSignInCard", () => {
  it("shows what is missing and saves the switch", async () => {
    const data = fakeServer({}, { mcp_oauth_status: "needs_https_public_url" });
    getMock.mockResolvedValue(data);
    putMock.mockResolvedValue({ ...data, mcp_oauth_status: "off", config: { ...data.config, mcp_oauth_enabled: false } });
    renderIn(<McpSignInCard />);
    expect(await screen.findByText(/needs an https:\/\/ Public URL/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Set the Public URL" })).toHaveAttribute("href", "/settings?tab=server");
    fireEvent.click(screen.getByRole("switch", { name: "Allow sign-in" }));
    await waitFor(() => expect(screen.getByRole("switch", { name: "Allow sign-in" })).not.toBeChecked());
    expect(putMock).toHaveBeenCalledWith("/settings/server", expect.objectContaining({ mcp_oauth_enabled: false }));
    expect(screen.getByText(/^Off\./)).toBeInTheDocument();
  });
});
