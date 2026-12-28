import type { GuidePlayback } from "@/components/viewer/guide/playback";

/** For whatever names bought parts: marks them while pointed at or focused. */
export function naming(playback: GuidePlayback, keys: readonly string[]) {
  const on = () => playback.hover(keys);
  const off = () => playback.hover([]);
  return { onPointerEnter: on, onPointerLeave: off, onFocus: on, onBlur: off };
}
