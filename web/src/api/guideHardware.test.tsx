import { QueryClient, QueryObserver } from "@tanstack/react-query";
import { expect, it, vi } from "vitest";

import { guideKey, hardwareChanged, outlineKey, warningsKey } from "@/api/guides";

const uses = (id: number) => ({ items: [{ id: "s", hardware_id: id }] });

it("rereads only the guides that show a changed entry", async () => {
  const client = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity } } });
  client.setQueryData(outlineKey(1), uses(7)); // on screen
  client.setQueryData(warningsKey(1), {});
  client.setQueryData(outlineKey(2), uses(7)); // opened before
  client.setQueryData(guideKey(3), uses(8));
  client.setQueryData(outlineKey(4), null); // no guide
  const read = vi.fn().mockResolvedValue(uses(7));
  const stop = new QueryObserver(client, { queryKey: outlineKey(1), queryFn: read }).subscribe(() => {});

  await hardwareChanged(client, [7]);

  const stale = (key: readonly unknown[]) => client.getQueryState(key)!.isInvalidated;
  expect(read).toHaveBeenCalledTimes(1);
  expect([stale(warningsKey(1)), stale(outlineKey(2))]).toEqual([true, true]);
  expect([stale(guideKey(3)), stale(outlineKey(4))]).toEqual([false, false]);
  stop();
});

it("reads again a guide that was on its way", async () => {
  const client = new QueryClient();
  const read = vi
    .fn()
    .mockImplementationOnce(() => new Promise(() => {}))
    .mockResolvedValue(uses(7));
  const stop = new QueryObserver(client, { queryKey: outlineKey(1), queryFn: read }).subscribe(() => {});

  await hardwareChanged(client, [7]);

  expect(read).toHaveBeenCalledTimes(2);
  expect(client.getQueryData(outlineKey(1))).toEqual(uses(7));
  stop();
});
