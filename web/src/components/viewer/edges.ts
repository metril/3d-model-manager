/** Edge lines of the parts' geometries, worked out off the main thread (it takes
 * seconds on a large model) and kept until the geometry is evicted. */
import * as THREE from "three";

import { edgeLines } from "@/components/viewer/edgeLines";

interface Entry {
  lines?: THREE.BufferGeometry;
  done: Promise<THREE.BufferGeometry | null>;
  dropped?: boolean;
}

const cache = new WeakMap<THREE.BufferGeometry, Entry>();
/** `null`: none to be had. */
let worker: Worker | null | undefined;
/** By job id; `undefined` asks the caller to do the work itself. */
const jobs = new Map<number, (lines: Float32Array | null | undefined) => void>();
let lastJob = 0;

function getWorker(): Worker | null {
  if (worker !== undefined) return worker;
  try {
    worker = new Worker(new URL("./edges.worker.ts", import.meta.url), { type: "module" });
  } catch {
    return (worker = null);
  }
  worker.onmessage = (event: MessageEvent<{ id: number; lines: Float32Array | null }>) => {
    jobs.get(event.data.id)?.(event.data.lines);
    jobs.delete(event.data.id);
  };
  worker.onerror = () => {
    worker?.terminate();
    worker = null;
    jobs.forEach((answer) => answer(undefined));
    jobs.clear();
  };
  return worker;
}

/** Plain copies, whatever the layout of the attribute (they are transferred). */
function input(geometry: THREE.BufferGeometry) {
  const attribute = geometry.getAttribute("position");
  const positions = new Float32Array(attribute.count * 3);
  if (attribute instanceof THREE.BufferAttribute && attribute.array instanceof Float32Array && attribute.itemSize === 3) {
    positions.set(attribute.array.subarray(0, positions.length));
  } else {
    for (let i = 0; i < attribute.count; i++) {
      positions.set([attribute.getX(i), attribute.getY(i), attribute.getZ(i)], i * 3);
    }
  }
  return { positions, index: geometry.index ? Uint32Array.from(geometry.index.array) : null };
}

/** Here and now, after a tick so the parts are drawn first. */
const here = (geometry: THREE.BufferGeometry) =>
  new Promise<Float32Array | null>((resolve) =>
    setTimeout(() => {
      const { positions, index } = input(geometry);
      resolve(edgeLines(positions, index));
    }, 0),
  );

async function work(geometry: THREE.BufferGeometry): Promise<Float32Array | null> {
  const active = getWorker();
  if (!active) return here(geometry);
  const { positions, index } = input(geometry);
  const lines = await new Promise<Float32Array | null | undefined>((resolve) => {
    const id = ++lastJob;
    jobs.set(id, resolve);
    active.postMessage(
      { id, positions, index },
      index ? [positions.buffer, index.buffer] : [positions.buffer],
    );
  });
  return lines === undefined ? here(geometry) : lines;
}

export function cachedEdges(geometry: THREE.BufferGeometry): THREE.BufferGeometry | undefined {
  return cache.get(geometry)?.lines;
}

/** `null`: no lines, or the geometry was dropped meanwhile. */
export function requestEdges(geometry: THREE.BufferGeometry): Promise<THREE.BufferGeometry | null> {
  let entry = cache.get(geometry);
  if (entry) return entry.done;
  const made: Entry = { done: Promise.resolve(null) };
  cache.set(geometry, (entry = made));
  made.done = work(geometry)
    .catch(() => null)
    .then((positions) => {
      if (!positions || made.dropped) return null;
      made.lines = new THREE.BufferGeometry().setAttribute("position", new THREE.BufferAttribute(positions, 3));
      return made.lines;
    });
  return made.done;
}

export function disposeEdges(geometry: THREE.BufferGeometry): void {
  const entry = cache.get(geometry);
  if (!entry) return;
  entry.dropped = true;
  entry.lines?.dispose();
  cache.delete(geometry);
}
