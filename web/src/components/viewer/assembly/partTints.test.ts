import { expect, it } from "vitest";

import type { FileOut } from "@/api/types";
import { component } from "@/components/viewer/assembly/fixtures.test-util";
import { filamentColors, partTints } from "@/components/viewer/assembly/partTints";

const ref = (name: string) => ({ path: `parts/${name}.stl`, part: null });
const print = (names: string[], ...colors: string[]) =>
  ({
    parts: names.map((name) => ({ file_id: null, name: `${name}.stl`, count: 1 })),
    meta: { plates: [{ filaments: colors.map((color) => ({ color })) }] },
  }) as unknown as FileOut;

it("takes a filament colour only where there is nothing to guess", () => {
  const parts = ["one", "two", "three"].map((id) => component(id, { ref: ref(id) }));
  const colors = filamentColors(parts, [print(["one"], "#FF0000"), print(["two"], "#ff0000", "#00ff00"), print(["three"], "#111111"), print(["three"], "#222222")]);
  expect([...colors]).toEqual([["one", "#ff0000"]]);
});

it("puts the saved colour first, then the guide's, the filament's, the tint", () => {
  const parts = [
    component("saved", { ref: ref("saved"), color: "#010101" }),
    component("guide", { ref: ref("guide") }),
    component("print", { ref: ref("print") }),
    component("none", { ref: ref("none") }),
  ];
  const guide = ["saved", "guide"].map((name) => ({ ref: ref(name), color: "black" }));
  const filaments = new Map([["guide", "#020202"], ["print", "#030303"]]);
  const printed = partTints(parts, "printed", guide, filaments);
  const byPart = partTints(parts, "part", guide, filaments);
  expect([printed.get("saved"), printed.get("guide"), printed.get("print")]).toEqual(["#010101", "#4a4e55", "#030303"]);
  expect(printed.get("none")).toBe(byPart.get("none"));
  expect(byPart.get("saved")).toBe("#010101");
});
