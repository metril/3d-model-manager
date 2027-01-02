import { useId, useLayoutEffect, useMemo, useRef, useState } from "react";
import { ChevronDownIcon, ImageIcon, LayoutGridIcon, Pause } from "lucide-react";
import { useTranslation } from "react-i18next";

import { Button } from "@/components/ui/button";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { PlateSwatches } from "@/components/viewer/PlateFilaments";
import {
  ALL_FILES,
  hasPlateChoice,
  plateLabel,
  plateThumbUrl,
  plateTitle,
  plateTotal,
  plateTotals,
  preloadPlateGlb,
  selectablePlates,
  type ViewerPlateFile,
} from "@/components/viewer/plates";
import { useRovingRadioGroup } from "@/components/viewer/useRovingRadioGroup";
import { humanizeDuration } from "@/lib/format";
import { useRelocateCount } from "@/lib/windowRelocate";
import { cn } from "@/lib/utils";
import type { PlateOut } from "@/api/types";

/** "3. Left arm", or "Plate 3" for a plate without a name of its own. */
function useRowName() {
  const { t } = useTranslation();
  return (p: PlateOut) => {
    const name = p.name?.trim();
    return name && name.toLowerCase() !== `plate ${p.index}` ? t("profiles.plateRow", { index: p.index, name }) : t("profiles.plateN", { index: p.index });
  };
}

function Markers({ plate }: { plate: PlateOut }) {
  const { t } = useTranslation();
  const changes = plate.colour_changes?.length ?? 0;
  const pauses = plate.pauses?.length ?? 0;
  return (
    <>
      {changes > 0 ? (
        <>
          <span aria-hidden>⇄</span>
          <span className="sr-only">{t("profiles.colourChangeCount", { count: changes })}</span>
        </>
      ) : null}
      {pauses > 0 ? (
        <>
          <Pause aria-hidden data-testid="plate-pause" className="size-3 shrink-0" />
          <span className="sr-only">{t("profiles.pauseCount", { count: pauses })}</span>
        </>
      ) : null}
      {plate.fits === false ? (
        <>
          <span aria-hidden className="font-semibold text-destructive">!</span>
          <span className="sr-only">{t("profiles.tooFar")}</span>
        </>
      ) : null}
    </>
  );
}

// Selection swaps colours and adds an inset ring: the border is always there,
// so a row never changes size.
const rowClass = (on: boolean) =>
  cn(
    "relative flex h-12 w-full shrink-0 cursor-pointer items-center gap-2 rounded-lg border px-1.5 text-left text-sm outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-inset",
    on ? "border-primary bg-primary/15 ring-1 ring-primary ring-inset" : "border-transparent hover:bg-muted",
  );

const thumbClass = "grid size-9 shrink-0 place-items-center rounded-md bg-muted object-cover text-muted-foreground";

/** "All plates" and one row per plate (just the row for a single plate), scrolling. */
function PlateList({
  blobHash,
  plates,
  value,
  onChange,
  onPick,
  className,
}: {
  blobHash: string;
  plates: PlateOut[];
  value: number | null;
  onChange: (plate: number | null) => void;
  /** A row was clicked (not merely arrowed onto). */
  onPick?: () => void;
  className?: string;
}) {
  const { t } = useTranslation();
  const rowName = useRowName();
  // One plate is always the selected one: there is nothing to change.
  const only = plates.length === 1 ? plates[0].index : null;
  const selected = only ?? value;
  const options = useMemo(() => [...(only == null ? ["all"] : []), ...plates.map((p) => String(p.index))], [only, plates]);
  const { itemProps } = useRovingRadioGroup(options, selected == null ? "all" : String(selected), (o) => {
    if (only == null) onChange(o === "all" ? null : Number(o));
  });
  const ref = useRef<HTMLDivElement | null>(null);
  // Keeps the selected row in view by moving this list's own scroll only:
  // `scrollIntoView` would move the page too. Moving the dock panel to another
  // window resets the scroll and needs that window's observer, hence `moves`.
  const moves = useRelocateCount();
  useLayoutEffect(() => {
    const box = ref.current;
    if (!box) return;
    const reveal = () => {
      const row = box.querySelector<HTMLElement>('[aria-checked="true"]');
      if (!row) return;
      const bottom = row.offsetTop + row.offsetHeight;
      if (row.offsetTop < box.scrollTop) box.scrollTop = row.offsetTop;
      else if (bottom > box.scrollTop + box.clientHeight) box.scrollTop = bottom - box.clientHeight;
    };
    reveal();
    const Observer = box.ownerDocument.defaultView?.ResizeObserver;
    if (!Observer) return;
    const observer = new Observer(reveal);
    observer.observe(box);
    return () => observer.disconnect();
  }, [selected, plates, moves]);
  const props = (option: string) => {
    const item = itemProps(option);
    return {
      ...item,
      onClick: () => {
        item.onClick();
        onPick?.();
      },
    };
  };
  const preload = (p: PlateOut) => {
    if (p.has_glb) preloadPlateGlb(blobHash, p.index);
  };
  return (
    <div
      ref={ref}
      role="radiogroup"
      aria-label={t("profiles.plateGroup")}
      // The scrollbar is hidden so that rows keep the card's full width.
      className={cn("relative flex min-h-0 flex-col gap-1 overflow-y-auto overscroll-contain [scrollbar-width:none] [&::-webkit-scrollbar]:hidden", className)}
    >
      {only == null ? (
        <button type="button" {...props("all")} className={rowClass(selected == null)}>
          <span className={thumbClass}>
            <LayoutGridIcon aria-hidden className="size-4" />
          </span>
          <span className="flex min-w-0 flex-col">
            <span className="truncate leading-5">{t("profiles.allPlates")}</span>
            <span className="truncate text-xs leading-4 text-muted-foreground">{t("profiles.plateCount", { count: plates.length })}</span>
          </span>
        </button>
      ) : null}
      {plates.map((p) => {
        const name = rowName(p);
        const detail = plateTitle(p, t);
        return (
          <button
            key={p.index}
            type="button"
            {...props(String(p.index))}
            className={rowClass(selected === p.index)}
            title={detail ? `${name} · ${detail}` : name}
            onPointerEnter={() => preload(p)}
            onFocus={() => preload(p)}
          >
            {p.thumbnail_available ? (
              <img src={plateThumbUrl(blobHash, p.index)} alt="" loading="lazy" className={thumbClass} />
            ) : (
              <span className={thumbClass}>
                <ImageIcon aria-hidden className="size-4" />
              </span>
            )}
            <span className="flex min-w-0 flex-1 flex-col">
              <span className="truncate leading-5">{name}</span>
              <span className="flex h-4 items-center gap-1.5 overflow-hidden text-xs whitespace-nowrap text-muted-foreground">
                {p.prediction_s != null ? <span>{humanizeDuration(p.prediction_s)}</span> : null}
                <Markers plate={p} />
                <PlateSwatches plate={p} className="size-2" />
              </span>
            </span>
          </button>
        );
      })}
    </div>
  );
}

/** Viewer chooser beside the canvas: a print-profile dropdown (every profile
 * 3MF, plus "All files" when other meshes exist), a scrolling list of the
 * selected profile's plates and Print at the bottom. `narrow` is one row
 * instead: a button that opens the dropdown and list in a popover, and Print.
 * Where no profile has plates to choose (`hasPlateChoice`), it is the dropdown
 * and Print in one row at any width. */
export function PlateRail({
  blobHash,
  plates,
  value,
  onChange,
  files,
  hasAllFiles,
  onFileChange,
  onPrint,
  narrow = false,
}: {
  blobHash: string;
  plates: PlateOut[] | null | undefined;
  value: number | null;
  onChange: (plate: number | null) => void;
  /** All print profiles; the dropdown shows whenever there is at least one. */
  files?: ViewerPlateFile[];
  hasAllFiles?: boolean;
  onFileChange?: (blobHash: string) => void;
  /** "Print plate N" for a selected plate, or "Print all plates" (plate null) in the all-plates view. */
  onPrint?: (plate: number | null) => void;
  /** The viewer is too narrow for a side list. */
  narrow?: boolean;
}) {
  const { t } = useTranslation();
  const labelId = useId();
  const valueId = useId();
  const [open, setOpen] = useState(false);
  const list = useMemo(() => selectablePlates(plates), [plates]);
  const showPicker = !!files && files.length > 0 && !!onFileChange;
  const single = plates && plates.length === 1 ? plates[0].index : null;
  const printPlate = value ?? single;
  const canPrintHere = !!onPrint && (printPlate != null || list.length > 1);
  const side = hasPlateChoice({ plates, files });
  const rows = side && plates && plates.length === 1 ? plates : list;
  if (!showPicker && rows.length === 0 && !canPrintHere) return null;

  const optionLabel = (f: ViewerPlateFile) =>
    f.plates.length > 0 ? t("profiles.profileOption", { title: f.label, plates: t("profiles.plateCount", { count: f.plates.length }) }) : f.label;
  const current = files?.find((f) => f.blobHash === blobHash);
  const currentPlates = current && current.plates.length > 0 ? t("profiles.plateCount", { count: current.plates.length }) : null;
  const optionBody = (f: ViewerPlateFile) => {
    const first = f.plates[0];
    const { seconds, grams } = plateTotals(f.plates);
    const extra = [seconds != null ? humanizeDuration(seconds) : null, grams != null ? `${Math.round(grams)} g` : null].filter(Boolean).join(" · ");
    return (
      <span className="flex min-w-0 items-center gap-2">
        {first?.thumbnail_available ? <img src={plateThumbUrl(f.blobHash, first.index)} alt="" loading="lazy" className="size-6 shrink-0 rounded object-cover" /> : null}
        <span className="min-w-0 truncate">{optionLabel(f)}</span>
        <PlateSwatches plate={{ filaments: f.plates.flatMap((p) => p.filaments) }} className="size-2" />
        {extra ? <span className="shrink-0 text-xs text-muted-foreground">{extra}</span> : null}
      </span>
    );
  };

  const picker = showPicker ? (
    <Select value={blobHash} onValueChange={onFileChange}>
      <span id={labelId} className="sr-only">{t("profiles.plateFile")}</span>
      <SelectTrigger
        aria-labelledby={`${labelId} ${valueId}`}
        title={current ? optionLabel(current) : undefined}
        className={cn("w-full shrink-0 *:data-[slot=select-value]:min-w-0", !side && "bg-card dark:bg-card dark:hover:bg-muted")}
      >
        {current ? (
          <SelectValue>
            <span id={valueId} className="flex min-w-0 items-baseline gap-1">
              <span className="min-w-0 truncate">{current.label}</span>{" "}
              {/* Beside a list the count is already under "All plates". */}
              {currentPlates ? <span className={side ? "sr-only" : "shrink-0 whitespace-nowrap text-muted-foreground"}>· {currentPlates}</span> : null}
            </span>
          </SelectValue>
        ) : (
          <SelectValue />
        )}
      </SelectTrigger>
      <SelectContent className="max-w-96">
        {files.map((f) => (
          <SelectItem key={f.blobHash} value={f.blobHash} className="*:[span]:last:min-w-0">
            {optionBody(f)}
          </SelectItem>
        ))}
        {hasAllFiles ? <SelectItem value={ALL_FILES}>{t("profiles.allFiles")}</SelectItem> : null}
      </SelectContent>
    </Select>
  ) : null;

  const plateList = (className?: string, onPick?: () => void) =>
    rows.length > 0 ? (
      <PlateList blobHash={blobHash} plates={rows} value={value} onChange={onChange} onPick={onPick} className={className} />
    ) : null;

  const print =
    onPrint && canPrintHere ? (
      <Button type="button" className="w-full shrink-0" onClick={() => onPrint(printPlate)}>
        {printPlate != null ? t("profiles.printPlate", { n: printPlate }) : t("profiles.printAllPlates")}
      </Button>
    ) : null;

  if (!side) {
    return (
      <div className="flex justify-center gap-2 px-2">
        {picker ? <div className="pointer-events-auto w-52 min-w-0">{picker}</div> : null}
        {/* The slot stays when there is nothing to print, so the dropdown doesn't shift. */}
        {onPrint ? <div className="pointer-events-auto w-36 shrink-0">{print}</div> : null}
      </div>
    );
  }

  if (narrow) {
    const selected = rows.length === 1 ? rows[0] : list.find((p) => p.index === value);
    const buttonLabel = selected
      ? plateLabel(selected, t, plateTotal(rows))
      : list.length > 0
        ? t("profiles.allPlates")
        : (current?.label ?? t("profiles.allFiles"));
    return (
      <div className="mx-auto flex w-full max-w-sm justify-end gap-2 px-2">
        {picker || rows.length > 0 ? (
          <Popover open={open} onOpenChange={setOpen}>
            <PopoverTrigger asChild>
              <Button type="button" variant="outline" title={buttonLabel} className="pointer-events-auto min-w-0 flex-1 justify-between bg-card dark:bg-card">
                <span className="truncate">{buttonLabel}</span>
                <ChevronDownIcon aria-hidden />
              </Button>
            </PopoverTrigger>
            <PopoverContent
              align="start"
              collisionPadding={8}
              aria-label={t("profiles.plateGroup")}
              className="max-h-(--radix-popover-content-available-height) w-52 gap-2 p-2"
            >
              {picker}
              {plateList("max-h-64", () => setOpen(false))}
            </PopoverContent>
          </Popover>
        ) : null}
        {print ? <div className="pointer-events-auto w-36 shrink-0">{print}</div> : null}
      </div>
    );
  }

  return (
    <div className="flex min-h-0 w-56 shrink-0 flex-col p-2">
      {/* Fills the height whatever the profile, so Print stays put. */}
      <div data-testid="plate-rail" className="flex min-h-0 w-52 flex-1 flex-col gap-2 rounded-lg border border-border bg-background p-2">
        {picker}
        {plateList("flex-1")}
        <div className="mt-auto shrink-0">{print}</div>
      </div>
    </div>
  );
}
