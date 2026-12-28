import { afterEach, expect, it, vi } from "vitest";

import { createPictureQueue, createSettled } from "./loading";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

const drawing = () => new Response(null, { status: 202, headers: { "Retry-After": "5" } });
const signal = () => new AbortController().signal;

it("asks again after Retry-After until the picture is drawn", async () => {
  vi.useFakeTimers();
  const fetch = vi.fn().mockResolvedValueOnce(drawing()).mockResolvedValue(new Response("png"));
  vi.stubGlobal("fetch", fetch);
  const picture = createPictureQueue()("/a", signal());
  await vi.advanceTimersByTimeAsync(4_999);
  expect(fetch).toHaveBeenCalledTimes(1);
  await vi.advanceTimersByTimeAsync(1);
  expect(await picture).not.toBeNull();
});

it("gives up on a picture that can't be drawn, or never is", async () => {
  vi.useFakeTimers();
  vi.stubGlobal(
    "fetch",
    vi.fn((url: string) => Promise.resolve(url === "/cannot" ? new Response(null, { status: 409 }) : drawing())),
  );
  const queue = createPictureQueue();
  expect(await queue("/cannot", signal())).toBeNull();
  const never = queue("/never", signal());
  await vi.advanceTimersByTimeAsync(4 * 60_000);
  expect(await never).toBeNull();
});

it("loads a few at a time", async () => {
  const fetch = vi.fn(() => new Promise<Response>(() => {}));
  vi.stubGlobal("fetch", fetch);
  const queue = createPictureQueue(2);
  for (const url of ["/a", "/b", "/c"]) void queue(url, signal());
  expect(fetch).toHaveBeenCalledTimes(2);
});

it("counts each settled picture once", () => {
  const settled = createSettled();
  const listener = vi.fn();
  settled.subscribe(listener);
  settled.add("a");
  settled.add("a");
  expect(settled.count()).toBe(1);
  settled.delete("a");
  expect([settled.count(), listener.mock.calls.length]).toEqual([0, 2]);
});
