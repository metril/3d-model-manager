import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { TrashRetentionCard } from "@/components/settings/TrashRetentionCard";

const m = vi.hoisted(() => ({ get: vi.fn(), put: vi.fn() }));
vi.mock("@/api/client", async (orig) => ({ ...(await orig<typeof import("@/api/client")>()), api: { get: m.get, put: m.put } }));

const app = (days: number) => ({ printer_enabled: true, trash_retention_days: days, sensor_history_days: 30 });

beforeEach(() => {
  m.get.mockReset().mockResolvedValue(app(30));
  m.put.mockReset().mockResolvedValue(app(9));
});

function mount() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={qc}><TrashRetentionCard /></QueryClientProvider>);
  return qc;
}

describe("TrashRetentionCard", () => {
  it("saves only its own field", async () => {
    mount();
    fireEvent.change(await screen.findByLabelText("Retention (days)"), { target: { value: "9" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(m.put).toHaveBeenCalledWith("/settings/app", { trash_retention_days: 9 }));
  });

  it("adopts a changed server value while untouched, but never overwrites an edit", async () => {
    const qc = mount();
    const input = (await screen.findByLabelText("Retention (days)")) as HTMLInputElement;
    expect(input.value).toBe("30");
    await act(async () => { qc.setQueryData(["settings", "app"], app(7)); });
    await waitFor(() => expect(input.value).toBe("7"));
    fireEvent.change(input, { target: { value: "12" } });
    await act(async () => { qc.setQueryData(["settings", "app"], app(3)); });
    expect(input.value).toBe("12");
  });
});
