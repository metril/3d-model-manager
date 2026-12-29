import { edgeLines } from "@/components/viewer/edgeLines";

self.onmessage = (event: MessageEvent<{ id: number; positions: Float32Array; index: Uint32Array | null }>) => {
  const { id, positions, index } = event.data;
  let lines: Float32Array | null = null;
  try {
    lines = edgeLines(positions, index);
  } catch {
    // Answered with none: the part is shown without lines.
  }
  self.postMessage({ id, lines }, { transfer: lines ? [lines.buffer as ArrayBuffer] : [] });
};
