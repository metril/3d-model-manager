import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen } from "@testing-library/react";
import { expect, test, vi } from "vitest";

import "@/i18n";
import { HardwarePicker } from "./HardwarePicker";

vi.mock("@/api/auth", () => ({ useAuth: () => ({ can: () => true }) }));

test("Enter on the picker's own buttons is left to the button", () => {
  vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ items: [] }))));
  vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
  Element.prototype.scrollIntoView = vi.fn();
  const pick = vi.fn();
  render(
    <QueryClientProvider client={new QueryClient()}>
      <HardwarePicker onPick={vi.fn()} onCustom={vi.fn()} extra={[{ id: "a", name: "Base", onPick: pick }]} />
    </QueryClientProvider>,
  );
  fireEvent.click(screen.getByRole("button", { name: "Add" }));
  for (const name of [/New catalogue item/, /Custom item/])
    expect(fireEvent.keyDown(screen.getByRole("button", { name }), { key: "Enter" })).toBe(true);
  expect(pick).not.toHaveBeenCalled();
});
