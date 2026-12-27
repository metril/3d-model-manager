import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { ServicesCard } from "@/components/settings/server/ServicesCard";

const { getMock } = vi.hoisted(() => ({ getMock: vi.fn() }));
vi.mock("@/api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/client")>();
  return { ...actual, api: { ...actual.api, get: getMock } };
});

const db = { state: "ok", ok: true, detail: "up" };
const DETAIL = "Local and Mirror share folders.";

async function show(services: object) {
  getMock.mockResolvedValue({ overall: "warn", checked_at: 0, services });
  render(
    <QueryClientProvider client={new QueryClient()}>
      <ServicesCard />
    </QueryClientProvider>,
  );
  await screen.findByTestId("svc-db");
}

describe("storage service row", () => {
  it("shows the whole overlap detail", async () => {
    await show({ db, storage: { state: "warn", ok: false, detail: DETAIL } });
    expect(screen.getByTestId("svc-storage")).toHaveTextContent("Storage locations");
    expect(screen.getByText(DETAIL)).not.toHaveClass("truncate");
    expect(screen.getByText("up")).toHaveClass("truncate");
  });

  it("is absent when nothing overlaps", async () => {
    await show({ db });
    expect(screen.queryByTestId("svc-storage")).not.toBeInTheDocument();
  });
});
