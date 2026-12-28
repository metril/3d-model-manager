import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import { api, ApiError } from "@/api/client";
import { NO_PROGRESS, useGuideProgress, useGuideTick, useResetGuideProgress } from "@/api/guides";

afterEach(() => vi.restoreAllMocks());

function setup() {
  const client = new QueryClient();
  return renderHook(
    () => ({ progress: useGuideProgress(1), tick: useGuideTick(1), reset: useResetGuideProgress(1) }),
    { wrapper: ({ children }) => <QueryClientProvider client={client}>{children}</QueryClientProvider> },
  );
}

it("shows a tick at once and takes it back when refused", async () => {
  vi.spyOn(api, "get").mockResolvedValue({ ...NO_PROGRESS, part: ["a"] });
  let refuse!: (error: Error) => void;
  vi.spyOn(api, "put").mockReturnValue(new Promise((_, reject) => (refuse = reject)));
  const { result } = setup();
  await waitFor(() => expect(result.current.progress.data?.part).toEqual(["a"]));
  act(() => result.current.tick.mutate({ kind: "step", id: "s", done: true }));
  await waitFor(() => expect(result.current.progress.data?.step).toEqual(["s"]));
  await act(async () => refuse(new ApiError(500, "no")));
  await waitFor(() => expect(result.current.progress.data).toEqual({ ...NO_PROGRESS, part: ["a"] }));
});

it("clears everything on start over, and restores it on failure", async () => {
  vi.spyOn(api, "get").mockResolvedValue({ ...NO_PROGRESS, part: ["a"] });
  let refuse!: (error: Error) => void;
  vi.spyOn(api, "delete").mockReturnValue(new Promise((_, reject) => (refuse = reject)));
  const { result } = setup();
  await waitFor(() => expect(result.current.progress.data?.part).toEqual(["a"]));
  act(() => result.current.reset.mutate());
  await waitFor(() => expect(result.current.progress.data).toEqual(NO_PROGRESS));
  await act(async () => refuse(new ApiError(500, "no")));
  await waitFor(() => expect(result.current.progress.data?.part).toEqual(["a"]));
});

it("sends a tick and its undo in order, and keeps the undo on screen", async () => {
  vi.spyOn(api, "get").mockResolvedValue(NO_PROGRESS);
  const sent: boolean[] = [];
  const answer: (() => void)[] = [];
  vi.spyOn(api, "put").mockImplementation((_url, body) => {
    sent.push((body as { done: boolean }).done);
    return new Promise((resolve) => answer.push(() => resolve(NO_PROGRESS)));
  });
  const { result } = setup();
  await waitFor(() => expect(result.current.progress.data).toBeDefined());
  act(() => result.current.tick.mutate({ kind: "step", id: "s", done: true }));
  act(() => result.current.tick.mutate({ kind: "step", id: "s", done: false }));
  await waitFor(() => expect(sent).toEqual([true]));
  await act(async () => answer[0]());
  await waitFor(() => expect(sent).toEqual([true, false]));
  expect(result.current.progress.data?.step).toEqual([]);
  // Only the last one refetches.
  expect(api.get).toHaveBeenCalledTimes(1);
  await act(async () => answer[1]());
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
});
