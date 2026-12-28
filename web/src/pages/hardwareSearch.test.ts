import { defaultParseSearch, defaultStringifySearch } from "@tanstack/react-router";
import { describe, expect, it } from "vitest";

import { parseHardwareSearch, parseLength, type HardwareSearch } from "./hardwareSearch";

const back = (search: HardwareSearch) => parseHardwareSearch(defaultParseSearch(defaultStringifySearch(search)));

describe("the catalogue's address", () => {
  it("comes back as it was written, numbers and words alike", () => {
    const search: HardwareSearch = { tab: "catalogue", part: 7, q: "608", kind: "custom:Clip: A", thread: "M3", head: "heat_set", from: "8", to: "12mm", mine: true };
    expect(back(search)).toEqual(search);
    expect(back({ q: "true" })).toMatchObject({ q: "true" });
    expect(back({ tab: "catalogue" })).toEqual(parseHardwareSearch({ tab: "catalogue" }));
  });

  it("reads numbers typed into the address as text", () => {
    expect(parseHardwareSearch(defaultParseSearch("?q=608&from=8&mine=1"))).toMatchObject({ q: "608", from: "8" });
  });

  it("reads a length, with or without mm", () => {
    expect([" 8 ", "8mm", "8.5 MM", ".5", "2."].map(parseLength)).toEqual([8, 8, 8.5, 0.5, 2]);
    expect(["", undefined].map(parseLength)).toEqual([undefined, undefined]);
    expect(["abc", "10cm", "-1", "1e3", "mm"].map(parseLength)).toEqual([null, null, null, null, null]);
  });
});
