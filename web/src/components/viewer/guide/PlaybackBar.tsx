import { useEffect, useRef, useSyncExternalStore, type KeyboardEvent, type PointerEvent } from "react";
import { ChevronLeftIcon, ChevronRightIcon, PauseIcon, PlayIcon, RotateCcwIcon, XIcon } from "lucide-react";
import { useTranslation } from "react-i18next";

import { Button } from "@/components/ui/button";
import type { FlatAction } from "@/components/viewer/guide/guideMath";
import type { GuidePlayback } from "@/components/viewer/guide/playback";

/** Play, step through and scrub the actions of the current step. Every piece
 * keeps its size, so no state moves anything. */
export function PlaybackBar({ playback, actions }: { playback: GuidePlayback; actions: FlatAction[] }) {
  const { t } = useTranslation();
  const { actionId, playing } = useSyncExternalStore(playback.subscribe, playback.getSnapshot);
  const current = actions.find((a) => a.action.id === actionId);
  const inStep = current ? actions.filter((a) => a.step === current.step) : [];
  const at = current?.inStep ?? 0;
  const track = useRef<HTMLDivElement>(null);

  // Progress changes every frame: written straight to the DOM.
  useEffect(() => {
    function paint(progress: number) {
      const el = track.current;
      if (!el) return;
      el.querySelectorAll<HTMLElement>("[data-fill]").forEach((fill, i) => {
        fill.style.width = `${(i < at ? 1 : i > at ? 0 : progress) * 100}%`;
      });
      el.setAttribute("aria-valuenow", (at + progress).toFixed(2));
    }
    paint(playback.getProgress());
    return playback.onProgress(paint);
  }, [playback, at, actionId, inStep.length]);

  if (!current) return null;

  function scrub(event: PointerEvent<HTMLDivElement>) {
    const rect = event.currentTarget.getBoundingClientRect();
    const position = Math.min(1, Math.max(0, (event.clientX - rect.left) / rect.width || 0)) * inStep.length;
    const i = Math.min(inStep.length - 1, Math.floor(position));
    const id = inStep[i].action.id;
    if (id === actionId) playback.seek(position - i);
    else playback.show(id, { play: false, progress: position - i });
  }

  function onKey(event: KeyboardEvent) {
    const to = { ArrowLeft: -0.1, ArrowRight: 0.1, Home: -1, End: 1 }[event.key];
    if (to === undefined) return;
    event.preventDefault();
    playback.seek(playback.getProgress() + to);
  }

  const button = (label: string, icon: React.ReactNode, onClick: () => void, disabled = false) => (
    <Button type="button" variant="outline" size="icon-sm" aria-label={label} title={label} disabled={disabled} onClick={onClick}>
      {icon}
    </Button>
  );
  const previous = actions[current.index - 1];
  const next = actions[current.index + 1];

  return (
    <div
      data-testid="playback-bar"
      className="pointer-events-auto flex max-w-full flex-wrap items-center justify-center gap-x-2 gap-y-1 rounded-lg border border-border bg-card/95 px-2 py-1 text-xs shadow-sm backdrop-blur-sm"
      onKeyDown={(event) => event.stopPropagation()}
    >
      <div className="flex items-center gap-1">
        {button(t("viewer.guide.previous"), <ChevronLeftIcon />, () => playback.show(previous.action.id), !previous)}
        {playing
          ? button(t("viewer.guide.pause"), <PauseIcon />, playback.pause)
          : button(t("viewer.guide.play"), <PlayIcon />, playback.play)}
        {button(t("viewer.guide.replay"), <RotateCcwIcon />, playback.replay)}
        {button(t("viewer.guide.next"), <ChevronRightIcon />, () => playback.show(next.action.id), !next)}
      </div>
      <div
        ref={track}
        role="slider"
        tabIndex={0}
        aria-label={t("viewer.guide.scrub")}
        aria-valuemin={0}
        aria-valuemax={inStep.length}
        className="flex h-7 w-40 cursor-pointer touch-none items-center gap-0.5 rounded-sm outline-none focus-visible:ring-2 focus-visible:ring-ring/50 max-sm:w-28"
        onPointerDown={(event) => {
          event.currentTarget.setPointerCapture?.(event.pointerId);
          scrub(event);
        }}
        onPointerMove={(event) => {
          if (event.buttons & 1) scrub(event);
        }}
        onKeyDown={onKey}
      >
        {inStep.map((a) => (
          <span key={a.action.id} className="h-1.5 min-w-0 flex-1 overflow-hidden rounded-full bg-muted">
            <span data-fill className="block h-full bg-primary" />
          </span>
        ))}
      </div>
      <span className="w-24 text-center tabular-nums" aria-live="polite">
        {t("viewer.guide.action", { n: at + 1, total: inStep.length })}
      </span>
      {button(t("viewer.guide.close"), <XIcon />, playback.stop)}
    </div>
  );
}
