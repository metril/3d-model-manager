import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { ApiError } from "@/api/client";
import { StorageBackendsCard } from "@/components/settings/StorageBackendsCard";

const { getMock, putMock } = vi.hoisted(() => ({ getMock: vi.fn(), putMock: vi.fn() }));
vi.mock("@/api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/client")>();
  return { ...actual, api: { ...actual.api, get: getMock, put: putMock } };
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

describe("moving a backend", () => {
  it("shows a folder that is not connected", async () => {
    await show([{ ...row(1, "Local"), connected: false }]);
    expect(screen.getByRole("alert")).toHaveTextContent(/Not connected/);
  });

  it("asks before saving an address with none of the files, then confirms", async () => {
    putMock
      .mockRejectedValueOnce(new ApiError(409, "None found", "files_not_found"))
      .mockResolvedValue(row(1, "Local"));
    await show([row(1, "Local")]);
    fireEvent.click(screen.getByRole("button", { name: "Edit" }));
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    expect(await screen.findByText("No files found there")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Save anyway" }));
    await waitFor(() =>
      expect(putMock).toHaveBeenLastCalledWith("/settings/storage/backends/1?confirm=true", expect.anything()),
    );
  });
});

describe("slow or unreachable storage", () => {
  it("says it is checking, not that the folder is down", async () => {
    await show([{ ...row(1, "Local"), connected: null }]);
    expect(screen.getByText("Checking the folder…")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("says it could not connect to an unreachable address", async () => {
    putMock.mockRejectedValueOnce(new ApiError(409, "Could not connect", "unreachable"));
    await show([row(1, "Local")]);
    fireEvent.click(screen.getByRole("button", { name: "Edit" }));
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    expect(await screen.findByRole("heading", { name: "Could not connect" })).toBeInTheDocument();
  });
});
