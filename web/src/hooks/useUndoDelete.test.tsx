import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { useUndoDelete } from "@/hooks/useUndoDelete";

const toastMock = vi.hoisted(() => {
  const fn = vi.fn((..._args: unknown[]) => "toast-1") as ReturnType<typeof vi.fn> & { dismiss: ReturnType<typeof vi.fn> };
  fn.dismiss = vi.fn();
  return fn;
});
vi.mock("sonner", () => ({ toast: toastMock }));

describe("useUndoDelete", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    toastMock.mockClear();
    toastMock.dismiss.mockClear();
  });
  afterEach(() => vi.useRealTimers());

  function setup(commit = vi.fn().mockResolvedValue(undefined), onError = vi.fn()) {
    const hook = renderHook(() => useUndoDelete<number>({ commit, undoLabel: "Undo", onError }));
    return { ...hook, commit, onError };
  }

  it("hides the rows at once and only commits after the 6s window", async () => {
    const { result, commit } = setup();
    act(() => result.current.remove([1, 2], "Deleted 2"));
    expect(result.current.hidden).toEqual(new Set([1, 2]));
    expect(toastMock).toHaveBeenCalledWith("Deleted 2", expect.objectContaining({ action: expect.objectContaining({ label: "Undo" }) }));

    act(() => void vi.advanceTimersByTime(5999));
    expect(commit).not.toHaveBeenCalled();
    await act(async () => void vi.advanceTimersByTime(1));
    expect(commit).toHaveBeenCalledWith([1, 2]);
    // Stays hidden after a successful commit (the refetch removes the row for good).
    expect(result.current.hidden.has(1)).toBe(true);
  });

  it("Undo restores the rows and never commits", () => {
    const { result, commit } = setup();
    act(() => result.current.remove([7], "Deleted"));
    const { action } = toastMock.mock.calls[0][1] as { action: { onClick: () => void } };
    act(() => action.onClick());
    expect(result.current.hidden.size).toBe(0);
    act(() => void vi.advanceTimersByTime(10_000));
    expect(commit).not.toHaveBeenCalled();
  });

  it("flushes pending deletes on unmount instead of dropping them", () => {
    const { result, commit, unmount } = setup();
    act(() => result.current.remove([3], "Deleted"));
    unmount();
    expect(commit).toHaveBeenCalledWith([3]);
  });

  it("restores the rows and reports when the commit fails", async () => {
    const boom = new Error("nope");
    const { result, onError } = setup(vi.fn().mockRejectedValue(boom));
    act(() => result.current.remove([4], "Deleted"));
    await act(async () => void vi.advanceTimersByTime(6000));
    expect(onError).toHaveBeenCalledWith(boom, [4]);
    expect(result.current.hidden.has(4)).toBe(false);
  });
});
