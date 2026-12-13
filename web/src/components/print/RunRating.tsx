/** A print's rating in one fixed-size slot: Good/Bad buttons while unrated, a chip with a change/clear menu once rated. */
import { useEffect, useRef } from "react";
import { CheckIcon, ChevronDownIcon, ThumbsDownIcon, ThumbsUpIcon } from "lucide-react";
import { useTranslation } from "react-i18next";

import { useAuth } from "@/api/auth";
import type { ArchiveOut, ArchiveVerdict } from "@/api/types";
import { useRateArchive } from "@/components/print/useRateArchive";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from "@/components/ui/tooltip";
import { canRateArchive } from "@/lib/permissions";
import { archiveRating } from "@/lib/rating";
import { cn } from "@/lib/utils";

/** Slot width for lists: icons in a narrow list (`@container/files`), labels from `md` up. */
export const RATING_SLOT = "w-[3.75rem] @md/files:w-[7.5rem]";

const TONE: Record<ArchiveVerdict, string> = {
  good: "border-state-finished/50 bg-state-finished/10 text-state-finished hover:bg-state-finished/20 hover:text-state-finished",
  bad: "border-destructive/50 bg-destructive/10 text-destructive hover:bg-destructive/20 hover:text-destructive",
};
const ICON = { good: ThumbsUpIcon, bad: ThumbsDownIcon } as const;
const TEXT_TONE: Record<ArchiveVerdict, string> = { good: "text-state-finished", bad: "text-destructive" };

/** `wide`: always show text labels (the detail sheet); otherwise they follow the list's width. */
export function RunRating({ archive, source = "card", wide = false, className }: { archive: ArchiveOut; source?: "card" | "dialog"; wide?: boolean; className?: string }) {
  const { t } = useTranslation();
  const { data: me } = useAuth();
  const { rate: send, pending } = useRateArchive(source);
  const box = useRef<HTMLDivElement>(null);
  const refocus = useRef(false);
  const rating = archiveRating(archive);
  // Buttons and chip replace each other, so hand keyboard focus to the new control.
  useEffect(() => {
    if (refocus.current) {
      refocus.current = false;
      box.current?.querySelector("button")?.focus();
    }
  }, [rating]);
  const rate = async (a: ArchiveOut, v: ArchiveVerdict | null) => {
    refocus.current = true;
    if (!(await send(a, v))) refocus.current = false;
  };
  const label = (v: ArchiveVerdict) => t(v === "good" ? "archiveX.verdict.goodBtn" : "archiveX.verdict.badBtn");
  const iconOnly = wide ? "hidden" : "@md/files:hidden";
  const textOnly = wide ? "" : "hidden @md/files:inline";
  const root = cn("flex shrink-0 items-center justify-end", wide ? "w-28" : "w-full", className);

  if (!canRateArchive(me, archive)) {
    return (
      <div className={cn(root, "text-xs")} onClick={(e) => e.stopPropagation()}>
        {rating ? <span className={TEXT_TONE[rating]}>{label(rating)}</span> : null}
      </div>
    );
  }

  if (rating) {
    const RatingIcon = ICON[rating];
    return (
      <div ref={box} className={root} onClick={(e) => e.stopPropagation()}>
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <Button
              variant="outline"
              size="sm"
              disabled={pending}
              aria-label={t("archiveX.verdict.change", { rating: label(rating) })}
              className={cn("w-full justify-between px-1.5", TONE[rating])}
            >
              <span className="flex min-w-0 items-center gap-1">
                <RatingIcon aria-hidden />
                <span className={textOnly}>{label(rating)}</span>
              </span>
              <ChevronDownIcon aria-hidden />
            </Button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end">
            {(["good", "bad"] as const).map((v) => {
              const I = ICON[v];
              return (
                <DropdownMenuItem key={v} onSelect={() => v !== rating && void rate(archive, v)}>
                  <I aria-hidden /> {label(v)} {v === rating ? <CheckIcon aria-hidden className="ml-auto" /> : null}
                </DropdownMenuItem>
              );
            })}
            <DropdownMenuSeparator />
            <DropdownMenuItem onSelect={() => void rate(archive, null)}>{t("archiveX.verdict.clear")}</DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>
      </div>
    );
  }

  const button = (v: ArchiveVerdict) => {
    const I = ICON[v];
    return (
      <Tooltip key={v}>
        <TooltipTrigger asChild>
          <Button
            variant="outline"
            size="sm"
            disabled={pending}
            aria-label={label(v)}
            onClick={() => void rate(archive, v)}
            className={cn("px-0", wide ? "px-2.5" : "w-7 @md/files:w-auto @md/files:px-2.5")}
          >
            <I aria-hidden className={iconOnly} />
            <span className={cn(wide ? "" : "hidden @md/files:inline")}>{label(v)}</span>
          </Button>
        </TooltipTrigger>
        <TooltipContent>{v === "bad" ? t("archiveX.verdict.badHint") : label(v)}</TooltipContent>
      </Tooltip>
    );
  };

  return (
    <TooltipProvider>
      <div ref={box} className={cn(root, "gap-1")} onClick={(e) => e.stopPropagation()}>
        {button("good")}
        {button("bad")}
      </div>
    </TooltipProvider>
  );
}
