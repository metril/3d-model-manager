import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { StorageBackendsCard } from "@/components/settings/StorageBackendsCard";

const { getMock } = vi.hoisted(() => ({ getMock: vi.fn() }));
vi.mock("@/api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/client")>();
  return { ...actual, api: { ...actual.api, get: getMock } };
});
vi.mock("@/api/auth", () => ({ useAuth: () => ({ can: () => true }) }));

const row = (id: number, name: string, overlaps?: string[]) => ({
  id,
  name,
  scheme: "local",
  config: { root: `/data/${id}` },
  is_default: id === 1,
  enabled: true,
  file_count: 0,
  created_at: "2026-06-01T12:00:00Z",
  overlaps,
});

async function show(rows: unknown[]) {
  getMock.mockResolvedValue(rows);
  render(
    <QueryClientProvider client={new QueryClient()}>
      <StorageBackendsCard />
    </QueryClientProvider>,
  );
  await screen.findByText("Local");
}

describe("storage overlap warning", () => {
  it("names the backends that share folders", async () => {
    await show([row(1, "Local", ["Mirror"]), row(2, "Mirror", ["Local"])]);
    expect(screen.getAllByRole("alert").map((e) => e.textContent)).toEqual([
      "Shares folders with Mirror. Move one of them to its own folder, bucket or prefix.",
      "Shares folders with Local. Move one of them to its own folder, bucket or prefix.",
    ]);
  });

  it.each([[undefined], [[]]])("is absent without overlaps (%j)", async (overlaps) => {
    await show([row(1, "Local", overlaps)]);
    expect(screen.queryByText(/Shares folders/)).not.toBeInTheDocument();
  });
});
