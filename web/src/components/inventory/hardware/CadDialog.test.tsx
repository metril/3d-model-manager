import { isValidElement, type ReactElement, type ReactNode } from "react";
import { describe, expect, it } from "vitest";

import type { HardwareShape } from "@/api/types";
import { shapeGeometry } from "@/components/viewer/guide/hardwareGeometry";
import { Ghost } from "./CadDialog";

/** Every geometry handed to a mesh. */
function geometries(node: ReactNode): unknown[] {
  if (Array.isArray(node)) return node.flatMap(geometries);
  if (!isValidElement(node)) return [];
  const props = (node as ReactElement<{ geometry?: unknown; children?: ReactNode }>).props;
  return [...(props.geometry ? [props.geometry] : []), ...geometries(props.children)];
}

describe("the plain shape around a part's file", () => {
  it("is the very mesh the guide draws, so corners point the same way", () => {
    const hex: HardwareShape = { length: 4, tone: "steel", solids: [{ kind: "lathe", sides: 6, profile: [[0, 0], [5, 0], [5, 4], [0, 4]] }] };
    expect(geometries(Ghost({ shape: hex }))).toContain(shapeGeometry(hex));
  });
});
