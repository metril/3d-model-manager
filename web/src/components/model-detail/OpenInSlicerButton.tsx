/**
 * "Open in slicer" split button (R10-C, plan item 11): posts
 * `POST /files/{id}/slicer-link` for a signed, short-lived download URL and
 * hands it to a desktop slicer via its `<scheme>://open?file=<url>` deep
 * link -- the slicer fetches the URL itself, with no session cookie, so the
 * link has to carry its own (signed, expiring) auth (`app.services.signed_urls`
 * on the backend).
 *
 * Only offered for files whose format a desktop slicer actually opens raw
 * geometry from (stl/3mf/step/obj) -- not sliced outputs (gcode/gcode_3mf),
 * which already have their own "Print" action (`SendToPrinterButton`).
 *
 * Remembers the last-picked slicer in localStorage and promotes it to the
 * button's primary (non-dropdown) action next time.
 */
import { useTranslation } from "react-i18next";
import { useState } from "react";
import { ChevronDownIcon, ExternalLinkIcon, ScissorsIcon } from "lucide-react";

import type { FileOut } from "@/api/types";
import { useOpenInSlicer } from "@/components/model-detail/useOpenInSlicer";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { readLastSlicer, SLICER_OPTIONS, type SlicerOption } from "@/lib/slicers";

export function OpenInSlicerButton({
  file,
  size = "icon-sm",
  onSlice,
}: {
  file: FileOut;
  size?: "icon-sm" | "default";
  /** When set (header only), the primary segment becomes "Slice..." and the
   * slicers move into the dropdown as "Open in <slicer>" items -- one split
   * button for both actions. */
  onSlice?: () => void;
}) {
  const [lastSlicer, setLastSlicer] = useState<SlicerOption>(readLastSlicer);
  const { t } = useTranslation();
  const { openIn: open, pending } = useOpenInSlicer(file);

  async function openIn(slicer: SlicerOption) {
    setLastSlicer(slicer);
    await open(slicer);
  }

  // The built-in OrcaSlicer also says "Open in OrcaSlicer", so the desktop one says where it opens.
  const local = (slicer: SlicerOption) => slicer.id === "orcaslicer";
  const openLabel = (slicer: SlicerOption) =>
    t(local(slicer) ? "mdSlicer.openInLocal" : "mdSlicer.openIn", { slicer: slicer.label });

  const main = (
    <Button
      type="button"
      variant="outline"
      size={size}
      className="rounded-r-none"
      disabled={pending}
      aria-label={
        onSlice
          ? t("mdSlicer.slice")
          : t(local(lastSlicer) ? "mdSlicer.openAriaLocal" : "mdSlicer.openAria", { path: file.rel_path, slicer: lastSlicer.label })
      }
      onClick={() => (onSlice ? onSlice() : void openIn(lastSlicer))}
    >
      {onSlice ? (
        <>
          <ScissorsIcon className="size-4" />
          {t("mdSlicer.sliceEllipsis")}
        </>
      ) : size === "icon-sm" ? (
        <ExternalLinkIcon className="size-4" />
      ) : (
        openLabel(lastSlicer)
      )}
    </Button>
  );

  return (
    <div className="inline-flex">
      {size === "icon-sm" ? (
        <Tooltip>
          <TooltipTrigger asChild>{main}</TooltipTrigger>
          <TooltipContent>{openLabel(lastSlicer)}</TooltipContent>
        </Tooltip>
      ) : (
        main
      )}
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <Button
            type="button"
            variant="outline"
            size={size}
            className="rounded-l-none border-l-0 px-1.5"
            disabled={pending}
            aria-label={t("mdSlicer.choose")}
          >
            <ChevronDownIcon className="size-3.5" />
          </Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end">
          {SLICER_OPTIONS.map((slicer) => (
            <DropdownMenuItem key={slicer.id} onSelect={() => void openIn(slicer)}>
              {onSlice ? openLabel(slicer) : slicer.label}
            </DropdownMenuItem>
          ))}
        </DropdownMenuContent>
      </DropdownMenu>
    </div>
  );
}
