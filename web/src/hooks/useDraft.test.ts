import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { useDraft } from "@/hooks/useDraft";

describe("useDraft", () => {
  beforeEach(() => void vi.useFakeTimers());
  afterEach(() => void vi.useRealTimers());
  const draft = (commit: (v: string | undefined) => void) =>
    renderHook(({ value }: { value?: string }) => useDraft(value, commit), { initialProps: {} });

  it("writes once typing stops, and keeps what is typed past its own echo", () => {
    const commit = vi.fn();
    const hook = draft(commit);
    expect(hook.result.current[2]).toBe(false);
    act(() => hook.result.current[1]("m"));
    expect(hook.result.current[2]).toBe(true);
    act(() => hook.result.current[1]("m3 "));
    act(() => void vi.advanceTimersByTime(299));
    expect(commit).not.toHaveBeenCalled();
    act(() => void vi.advanceTimersByTime(1));
    expect(commit).toHaveBeenCalledExactlyOnceWith("m3");
    act(() => hook.result.current[1]("m3 x"));
    hook.rerender({ value: "m3" });
    expect(hook.result.current[0]).toBe("m3 x");
    act(() => void vi.advanceTimersByTime(300));
    expect(commit).toHaveBeenLastCalledWith("m3 x");
  });

  it("shows a change from outside, and drops what was waiting to be written", () => {
    const commit = vi.fn();
    const hook = draft(commit);
    act(() => hook.result.current[1]("m3"));
    hook.rerender({ value: "608" });
    expect(hook.result.current[0]).toBe("608");
    expect(hook.result.current[2]).toBe(false);
    act(() => void vi.advanceTimersByTime(300));
    expect(commit).not.toHaveBeenCalled();
  });
});
