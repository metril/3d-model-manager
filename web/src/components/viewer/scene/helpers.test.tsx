import { render } from "@testing-library/react";
import type { ViewerApi } from "@/components/viewer/tools";
import { expect, it, vi } from "vitest";

const { state } = vi.hoisted(() => ({ state: {} as Record<string, unknown> }));
vi.mock("@react-three/fiber", () => ({
  useThree: (select: (s: unknown) => unknown) => select(state),
  useFrame: () => {},
}));

import { CaptureBridge } from "./helpers";

it("captures without the on-canvas overlay and shows it again", async () => {
  const overlay = { visible: true };
  let drawn: boolean | null = null;
  state.gl = { domElement: { toBlob: (cb: (b: Blob) => void) => cb(new Blob()) } };
  state.advance = () => (drawn = overlay.visible);
  state.invalidate = () => {};
  const apiRef: { current: ViewerApi | null } = { current: null };
  render(<CaptureBridge apiRef={apiRef} overlayRef={{ current: overlay as never }} />);
  await apiRef.current!.screenshot();
  expect(drawn).toBe(false);
  expect(overlay.visible).toBe(true);
});
