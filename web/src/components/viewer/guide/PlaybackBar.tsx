import { useEffect, useMemo, useRef, useSyncExternalStore, type KeyboardEvent, type PointerEvent } from "react";
import { ChevronLeftIcon, ChevronRightIcon, LoaderCircleIcon, PauseIcon, PlayIcon, RotateCcwIcon, XIcon } from "lucide-react";
import { useTranslation } from "react-i18next";

import { Button } from "@/components/ui/button";
import { nativeSelectClass } from "@/components/ui/native-select";
import type { FlatAction } from "@/components/viewer/guide/guideMath";
import { SPEEDS, type GuidePlayback } from "@/components/viewer/guide/playback";
import { cn } from "@/lib/utils";

/** Play, step through and scrub the actions of the current step. Every piece
 * keeps its size, so no state moves anything. `large`: touch-sized, scrubber on
 * its own row, no close button (the full page). */
export function PlaybackBar({
  playback,
  actions,
  large = false,
  editor = false,
}: {
  playback: GuidePlayback;
  actions: FlatAction[];
  large?: boolean;
  /** The editor's: play, a wide scrubber and the count. */
  editor?: boolean;
}) {
  const { t } = useTranslation();
  const { actionId, playing, speed, loadFailed } = useSyncExternalStore(playback.subscribe, playback.getSnapshot);
  const positions = useMemo(() => new Map(actions.map((a, i) => [a.action.id, i])), [actions]);
  const current = actions[positions.get(actionId ?? "") ?? -1];
  const inStep = useMemo(() => {
    if (!current) return [];
    const from = current.index - current.inStep;
    let to = current.index + 1;
    while (actions[to]?.step === current.step) to++;
    return actions.slice(from, to);
  }, [actions, current]);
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
    <Button
      type="button"
      variant="outline"
      size="icon-sm"
      className={large ? "h-11 w-full min-w-0 flex-1" : undefined}
      aria-label={label}
      title={label}
      disabled={disabled}
      onClick={onClick}
    >
      {icon}
    </Button>
  );
  const speedPicker = (
    <select
      aria-label={t("viewer.guide.speed")}
      title={t("viewer.guide.speed")}
      className={cn(nativeSelectClass, "shrink-0 tabular-nums", large ? "h-11 min-w-0 flex-1 text-center" : "h-7 w-17 px-1 text-xs")}
      value={speed}
      onChange={(event) => playback.setSpeed(Number(event.target.value))}
    >
      {SPEEDS.map((s) => (
        <option key={s} value={s}>
          {t("viewer.guide.speedValue", { speed: s })}
        </option>
      ))}
    </select>
  );
  const previous = actions[current.index - 1];
  const next = actions[current.index + 1];

  return (
    <div
      data-testid="playback-bar"
      className={cn(
        "pointer-events-auto flex max-w-full flex-wrap items-center justify-center gap-x-2 gap-y-1 rounded-lg border border-border bg-card/95 px-2 py-1 text-xs shadow-sm backdrop-blur-sm",
        large && "w-full",
        editor && "w-full flex-nowrap gap-x-3 py-1.5",
      )}
      onKeyDown={(event) => event.stopPropagation()}
    >
      {editor &&
        (playing
          ? button(t("viewer.guide.pause"), <PauseIcon />, playback.pause)
          : button(t("viewer.guide.play"), <PlayIcon />, playback.play))}
      <div className={cn("flex items-center gap-1", large && "min-w-0 flex-1", editor && "hidden")}>
        {button(t("viewer.guide.previous"), <ChevronLeftIcon />, () => playback.show(previous.action.id), !previous)}
        {playing
          ? button(t("viewer.guide.pause"), <PauseIcon />, playback.pause)
          : button(t("viewer.guide.play"), <PlayIcon />, playback.play)}
        {button(t("viewer.guide.replay"), <RotateCcwIcon />, playback.replay)}
        {button(t("viewer.guide.next"), <ChevronRightIcon />, () => playback.show(next.action.id), !next)}
        {speedPicker}
      </div>
      <div
        ref={track}
        role="slider"
        tabIndex={0}
        aria-label={t("viewer.guide.scrub")}
        aria-valuemin={0}
        aria-valuemax={inStep.length}
        className={cn(
          "flex cursor-pointer touch-none items-center gap-0.5 rounded-sm outline-none focus-visible:ring-2 focus-visible:ring-ring/50",
          editor ? "h-7 min-w-0 flex-1" : large ? "-order-1 h-9 w-full" : "h-7 w-40 max-sm:w-28",
        )}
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
      {editor && speedPicker}
      <span className={cn("text-center tabular-nums", large ? "w-20" : "w-24")} aria-live="polite">
        {loadFailed ? (
          <button type="button" className="min-h-7 text-destructive underline" onClick={playback.retryLoad}>
            {t("common.retry")}
          </button>
        ) : (
          <>
            {current.pending && (
              <LoaderCircleIcon role="status" aria-label={t("guidePage.loading")} className="mr-1 inline size-3 animate-spin" />
            )}
            {t("viewer.guide.action", { n: at + 1, total: inStep.length })}
          </>
        )}
      </span>
      {!large && !editor && button(t("viewer.guide.close"), <XIcon />, playback.stop)}
    </div>
  );
}
