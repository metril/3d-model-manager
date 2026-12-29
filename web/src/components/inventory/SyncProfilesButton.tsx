/**
 * "Sync Bambu system profiles" (P6 sidecar profile sync): pulls the slicer
 * sidecar's bundled presets via `useImportProfiles({ fromSidecar })`. By
 * default only the configured printers' models are synced; the button's menu
 * widens it to every Bambu printer. Synced rows are refreshed on re-sync but
 * imported / user-edited profiles are never overwritten (reported as
 * "kept"). Shared by the Profiles page and the Slicer integration card.
 */
import { useState } from "react";
import { toast } from "sonner";
import { useTranslation } from "react-i18next";
import { RefreshCwIcon } from "lucide-react";

import { ApiError } from "@/api/client";
import { useImportProfiles } from "@/api/slicing";
import { SplitButton } from "@/components/ui/split-button";
import { withSkipped } from "@/lib/permissions";
import { cn } from "@/lib/utils";

export function SyncProfilesButton({ inline }: { /** In a toolbar: the result is a toast, so nothing moves. */ inline?: boolean }) {
  const { t } = useTranslation();
  const sync = useImportProfiles();
  const [result, setResult] = useState<string | null>(null);

  function run(all: boolean) {
    setResult(null);
    sync.mutate(
      { fromSidecar: true, all },
      {
        onSuccess: (r) => {
          const names = r.not_owner ?? [];
          const kept = (r.skipped ?? 0) - names.length;
          const base =
            t("syncProfiles.result", { created: r.created, updated: r.updated }) +
            (kept > 0 ? t("syncProfiles.kept", { n: kept }) : ".");
          const text = names.length ? `${withSkipped(t, base, names.length)} ${names.join(", ")}` : base;
          if (inline) toast.success(text);
          else setResult(text);
        },
      },
    );
  }

  return (
    <div className={inline ? "contents" : "flex flex-col gap-1.5"}>
      <SplitButton
        size="default"
        className={inline ? "col-span-2 sm:w-auto" : "self-start"}
        fill={inline}
        primaryLabel={sync.isPending ? t("syncProfiles.syncing") : t("syncProfiles.sync")}
        primaryIcon={RefreshCwIcon}
        onPrimary={() => run(false)}
        primaryDisabled={sync.isPending}
        menuAriaLabel={t("syncProfiles.choose")}
        groups={[{ items: [
          { id: "mine", label: t("syncProfiles.mine"), onSelect: () => run(false) },
          { id: "all", label: t("syncProfiles.all"), onSelect: () => run(true) },
        ] }]}
      />
      {result ? <p className="text-xs text-muted-foreground">{result}</p> : null}
      {sync.isError ? (
        <p role="alert" className={cn("text-xs text-destructive", inline && "col-span-2 sm:basis-full")}>
          {sync.error instanceof ApiError
            ? sync.error.detail
            : (sync.error as Error).message || t("syncProfiles.failed")}
        </p>
      ) : null}
    </div>
  );
}
