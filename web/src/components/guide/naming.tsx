/** Naming a bought part (pointer, focus or a press) marks its pieces in 3D. */
import { useSyncExternalStore, type ReactNode } from "react";
import { LocateFixedIcon } from "lucide-react";

import { naming } from "@/components/guide/namingProps";
import { cn } from "@/lib/utils";
import type { GuidePlayback } from "@/components/viewer/guide/playback";

/** The part's name as a button: a press keeps it marked, the sign says so. */
export function NamedPart({
  playback,
  item,
  className,
  children,
}: {
  playback: GuidePlayback;
  item: string;
  className?: string;
  children: ReactNode;
}) {
  const key = `item:${item}`;
  const pinned = useSyncExternalStore(playback.subscribe, () => playback.getSnapshot().pinned.includes(key));
  return (
    <button
      type="button"
      aria-pressed={pinned}
      onClick={() => playback.pin([key])}
      {...naming(playback, [key])}
      className={cn("flex w-full items-start gap-1.5 rounded-sm text-left outline-none focus-visible:ring-2 focus-visible:ring-ring/50", className)}
    >
      <span className="min-w-0 flex-1">{children}</span>
      {/* Its room is always there. */}
      <LocateFixedIcon aria-hidden className={cn("mt-0.5 size-3.5 shrink-0", !pinned && "text-muted-foreground opacity-40", pinned && "rounded-full ring-2 ring-foreground")} />
    </button>
  );
}
