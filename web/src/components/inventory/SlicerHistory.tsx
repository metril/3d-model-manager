/** "Changed by AI" badge and the history dialog of a profile or recipe. */
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { toast } from "sonner";

import { ApiError } from "@/api/client";
import {
  useRestoreVersion,
  useSlicerHistory,
  type HistoryEntry,
  type HistoryOwner,
} from "@/api/slicerHistory";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Skeleton } from "@/components/ui/skeleton";
import { formatDateTime } from "@/lib/format";

export function AiBadge({ row }: { row: { changed_by_ai?: boolean; changed_by?: string | null } }) {
  const { t } = useTranslation();
  if (!row.changed_by_ai) return null;
  return (
    <Badge variant="secondary" title={row.changed_by ?? undefined}>
      {t("slicerHistory.byAi")}
    </Badge>
  );
}

const SHOWN = 8;
const CUT = 120;

function text(value: unknown): string {
  if (value == null || value === "") return "—";
  if (Array.isArray(value)) return value.map(text).join(", ");
  return typeof value === "object" ? JSON.stringify(value) : String(value);
}

function Changes({ changes }: { changes: HistoryEntry["changes"] }) {
  const { t } = useTranslation();
  const [all, setAll] = useState(false);
  const long = changes.length > SHOWN || changes.some((c) => Math.max(text(c.before).length, text(c.after).length) > CUT);
  const value = (v: unknown) => {
    const out = text(v);
    return !all && out.length > CUT ? `${out.slice(0, CUT)}…` : out;
  };
  return (
    <>
      <ul className="text-xs break-all whitespace-pre-wrap text-muted-foreground">
        {(all ? changes : changes.slice(0, SHOWN)).map((c) => (
          <li key={c.key}>
            <span className="font-mono text-foreground">{c.key}</span>: {value(c.before)} → {value(c.after)}
          </li>
        ))}
      </ul>
      {long ? (
        <Button type="button" size="xs" variant="ghost" className="self-start" onClick={() => setAll(!all)}>
          {all ? t("slicerHistory.showLess") : t("slicerHistory.showAll")}
        </Button>
      ) : null}
    </>
  );
}

const KEYS_SHOWN = 6;

function CopiedFrom({ source }: { source: NonNullable<HistoryEntry["copied_from"]> }) {
  const { t } = useTranslation();
  const [all, setAll] = useState(false);
  const owner = source.system ? t("slicerHistory.systemPreset") : (source.owner ?? t("slicerHistory.someone"));
  const lists = [
    { label: "slicerHistory.cameGcode", keys: source.gcode ?? [], more: 0 },
    { label: "slicerHistory.cameOutside", keys: source.outside_limits ?? [], more: 0 },
    { label: "slicerHistory.cameNoLimit", keys: source.no_limit ?? [], more: source.no_limit_more ?? 0 },
  ].filter((l) => l.keys.length);
  return (
    <div className="flex flex-col gap-1 text-xs break-words text-muted-foreground">
      <span>{t("slicerHistory.copiedFrom", { name: source.name, owner })}</span>
      {source.no_preset ? <span>{t("slicerHistory.noPreset")}</span> : null}
      {lists.length ? <span className="font-medium text-foreground">{t("slicerHistory.checkFirst")}</span> : null}
      {lists.map((l) => (
        <span key={l.label}>
          {t(l.label, { keys: (all ? l.keys : l.keys.slice(0, KEYS_SHOWN)).join(", ") })}
          {!all && l.keys.length > KEYS_SHOWN ? "…" : null}
          {l.more && all ? ` ${t("slicerHistory.more", { n: l.more })}` : null}
        </span>
      ))}
      {lists.some((l) => l.keys.length > KEYS_SHOWN) ? (
        <Button type="button" size="xs" variant="ghost" className="self-start" onClick={() => setAll(!all)}>
          {all ? t("slicerHistory.showLess") : t("slicerHistory.showAll")}
        </Button>
      ) : null}
    </div>
  );
}

export function HistoryDialog({
  owner,
  id,
  name,
  canEdit,
  open,
  onOpenChange,
  onRestored,
}: {
  owner: HistoryOwner;
  id: number;
  name: string;
  canEdit: boolean;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onRestored?: () => void;
}) {
  const { t } = useTranslation();
  const history = useSlicerHistory(owner, id, open);
  const restore = useRestoreVersion(owner, id);

  function undo(version: number) {
    restore.mutate(version, {
      onSuccess: () => {
        toast.success(t("slicerHistory.restored"));
        onRestored?.();
      },
      onError: (e) => toast.error(e instanceof ApiError ? e.detail : t("slicerHistory.restoreFailed")),
    });
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[85vh] overflow-y-auto sm:max-w-lg">
        <DialogHeader>
          <DialogTitle className="pr-6 break-words">{t("slicerHistory.title", { name })}</DialogTitle>
        </DialogHeader>
        {history.isLoading ? (
          <Skeleton className="h-24 w-full" />
        ) : history.isError ? (
          <p role="alert" className="text-sm text-destructive">
            {history.error instanceof ApiError ? history.error.detail : t("slicerHistory.loadFailed")}
          </p>
        ) : (history.data ?? []).length === 0 ? (
          <p className="text-sm text-muted-foreground">{t("slicerHistory.empty")}</p>
        ) : (
          <ul className="flex min-w-0 flex-col divide-y">
            {(history.data ?? []).map((entry, i) => (
              <li key={entry.version} className="flex min-w-0 flex-col gap-1 py-2 text-sm">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="font-medium">
                    {entry.gap ? t("slicerHistory.severalEdits") : (entry.by ?? t("slicerHistory.someone"))}
                  </span>
                  <span className="text-xs text-muted-foreground">{formatDateTime(entry.at)}</span>
                  {entry.by_ai ? (
                    <Badge variant="secondary" title={entry.via_label ?? undefined}>
                      {t("slicerHistory.byAi")}
                    </Badge>
                  ) : null}
                  {canEdit && !entry.created ? (
                    <Button
                      type="button"
                      size="xs"
                      variant="outline"
                      className="ml-auto"
                      disabled={restore.isPending}
                      onClick={() => undo(entry.version)}
                    >
                      {i === 0 ? t("slicerHistory.undo") : t("slicerHistory.restoreBefore")}
                    </Button>
                  ) : null}
                </div>
                {entry.gap ? (
                  <span className="text-xs text-muted-foreground">{t("slicerHistory.gap")}</span>
                ) : null}
                {!entry.created ? (
                  <Changes changes={entry.changes} />
                ) : entry.copied_from ? (
                  <CopiedFrom source={entry.copied_from} />
                ) : (
                  <span className="text-muted-foreground">{t("slicerHistory.created")}</span>
                )}
              </li>
            ))}
          </ul>
        )}
      </DialogContent>
    </Dialog>
  );
}
