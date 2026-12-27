import { act, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ExpiryText } from "@/components/ExpiryText";
import { expiryAt } from "@/hooks/useExpiry";

const MIN = 60_000;
const HOUR = 60 * MIN;
const DAY = 24 * HOUR;
const NOW = new Date("2026-12-27T12:00:00Z").getTime();
const at = (ms: number) => new Date(NOW + ms).toISOString();

describe("expiry", () => {
  beforeEach(() => vi.useFakeTimers({ now: NOW }));
  afterEach(() => vi.useRealTimers());

  it.each([
    [7 * DAY + 1, "date", 0],
    [7 * DAY, "days", 7],
    [DAY + 1, "days", 2],
    [DAY, "hours", 24],
    [HOUR + 1, "hours", 2],
    [HOUR, "minutes", 60],
    [1, "minutes", 1],
    [0, "expired", 0],
  ])("%i ms left reads as %s %i", (left, kind, count) => {
    expect(expiryAt(at(left), NOW)).toMatchObject({ kind, count });
  });

  it("changes its text on time without an interval", () => {
    const spy = vi.spyOn(globalThis, "setInterval");
    render(<ExpiryText expiresAt={at(7 * DAY + MIN)} />);
    const text = () => screen.getByText(/Expire/).textContent;
    expect(text()).toContain("Expires Jan");
    act(() => vi.advanceTimersByTime(MIN));
    expect(text()).toContain("Expires in 7 days");
    act(() => vi.advanceTimersByTime(6 * DAY));
    expect(text()).toContain("Expires in 24 hours");
    act(() => vi.advanceTimersByTime(23 * HOUR));
    expect(text()).toContain("Expires in 60 minutes");
    act(() => vi.advanceTimersByTime(HOUR));
    expect(text()).toContain("Expired ");
    expect(spy).not.toHaveBeenCalled();
    spy.mockRestore();
  });

  it("survives a delay longer than setTimeout can hold", () => {
    render(<ExpiryText expiresAt={at(400 * DAY)} />);
    act(() => vi.advanceTimersByTime(2 ** 31));
    expect(screen.getByText(/Expires/)).toHaveTextContent("2028");
  });

  it("says when a key never expires", () => {
    render(<ExpiryText expiresAt={null} />);
    expect(screen.getByText("Never expires")).toBeInTheDocument();
  });
});
