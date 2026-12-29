/**
 * Library trash: models and old versions moved here stay restorable until purged
 * (manually, or automatically after the retention window in Settings).
 * Purges are count-confirm gated; the count only includes items the caller
 * may actually purge (owner or admin), so it never over-promises.
 */
import { useTranslation } from "react-i18next";
import { useState } from "react";
import { Link } from "@tanstack/react-router";
import { RotateCcwIcon, Trash2Icon } from "lucide-react";
import { toast } from "sonner";

import { ApiError } from "@/api/client";
import { useAuth } from "@/api/auth";
import { usePurgeRevisions, usePurgeTrash, useRestoreRevisions, useRestoreTrash, useTrash } from "@/api/trash";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { Button } from "@/components/ui/button";
import { EmptyState } from "@/components/ui/empty-state";
import { Card, CardContent } from "@/components/ui/card";
import { Checkbox } from "@/components/ui/checkbox";
import { PageContainer } from "@/components/ui/page-container";
import { Skeleton } from "@/components/ui/skeleton";
import { formatDateTime, humanizeBytes } from "@/lib/format";
import { cn } from "@/lib/utils";

// checkbox | name + details | restore: both end slots are reserved on rows the caller may not act on.
const ROW_GRID = "grid-cols-[1rem_minmax(0,1fr)_6.5rem]";

/** A trashed model or version, as one row. Keys keep their ids apart. */
interface Row {
  key: string;
  id: number;
  revision: boolean;
  name: string;
  /** `undefined` for versions: the server lists only those the caller may act on. */
  owner: number | null | undefined;
  deleted_at: string;
  deleted_by: string | null;
  purge_at: string | null;
  file_count: number | null;
  size_bytes: number;
}

const idsOf = (rows: Row[], revision: boolean) => rows.filter((r) => r.revision === revision).map((r) => r.id);

export function TrashPage() {
  const { t } = useTranslation();
  const plural = (rows: Row[]) => {
    const models = idsOf(rows, false).length;
    const versions = idsOf(rows, true).length;
    return describe(models, versions);
  };
  const describe = (models: number, versions: number) => {
    const a = t("trashPage.models", { count: models });
    const b = t("trashPage.versions", { count: versions });
    if (models && versions) return t("trashPage.both", { a, b });
    return versions ? b : a;
  };
  const query = useTrash();
  const { data: me, can } = useAuth();
  const restore = useRestoreTrash();
  const purge = usePurgeTrash();
  const restoreVersions = useRestoreRevisions();
  const purgeVersions = usePurgeRevisions();
  const [selected, setSelected] = useState<Set<string>>(new Set());

  const items: Row[] = [
    ...(query.data?.items ?? []).map((i) => ({ ...i, key: `m${i.id}`, revision: false, owner: i.created_by_user_id })),
    ...(query.data?.revisions ?? []).map((r) => ({
      ...r,
      key: `r${r.id}`,
      revision: true,
      name: `${r.model_name} · #${r.number}${r.name ? ` ${r.name}` : ""}`,
      owner: undefined,
      file_count: null,
    })),
  ].sort((a, b) => b.deleted_at.localeCompare(a.deleted_at));
  const retention = query.data?.retention_days ?? 0;
  const isAdmin = can("admin");
  const canWrite = can("library:write");
  const mayAct = (owner: Row["owner"]) => isAdmin || owner === undefined || (owner !== null && owner === me?.id);
  const actionable = items.filter((i) => mayAct(i.owner));
  const chosen = actionable.filter((i) => selected.has(i.key));
  const busy = restore.isPending || purge.isPending || restoreVersions.isPending || purgeVersions.isPending;

  const toggle = (key: string) =>
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });

  /** Models and versions have their own endpoints; one toast for both. */
  async function act(rows: Row[], forModels: typeof restore, forVersions: typeof restore, done: string) {
    const models = idsOf(rows, false);
    const versions = idsOf(rows, true);
    const [m, v] = await Promise.allSettled([
      models.length ? forModels.mutateAsync(models) : Promise.resolve({ count: 0 }),
      versions.length ? forVersions.mutateAsync(versions) : Promise.resolve({ count: 0 }),
    ]);
    // Failures are toasted by the global MutationCache.onError.
    const counts = [m, v].map((r) => (r.status === "fulfilled" ? r.value.count : 0));
    if (counts[0] + counts[1] === 0) return;
    toast.success(t(done, { models: describe(counts[0], counts[1]) }));
    setSelected(new Set());
  }
  const doRestore = (rows: Row[]) => void act(rows, restore, restoreVersions, "trashPage.restored");
  const doPurge = (rows: Row[]) => void act(rows, purge, purgeVersions, "trashPage.purged");
  const purgeDesc = (rows: Row[], models: string) =>
    [
      idsOf(rows, false).length ? t(models) : null,
      idsOf(rows, true).length ? t("trashPage.purgeVersionsDesc") : null,
    ]
      .filter(Boolean)
      .join(" ");

  return (
    <PageContainer width="default">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight text-foreground">{t("trashPage.title")}</h1>
          <p className="text-sm text-muted-foreground">
            {retention > 0 ? t("trashPage.retention", { count: retention }) : t("trashPage.retentionForever")}
          </p>
        </div>
        {canWrite && actionable.length > 0 && (
          <div className="flex flex-wrap items-center gap-2">
            <Button
              type="button"
              variant="outline"
              disabled={busy || chosen.length === 0}
              onClick={() => doRestore(chosen)}
            >
              <RotateCcwIcon /> {t("trashPage.restore")}{chosen.length > 0 ? ` (${chosen.length})` : ""}
            </Button>
            <ConfirmDialog
              trigger={
                <Button type="button" variant="destructive" disabled={busy || chosen.length === 0}>
                  <Trash2Icon /> {t("trashPage.deletePermanently")}{chosen.length > 0 ? ` (${chosen.length})` : ""}
                </Button>
              }
              title={t("trashPage.purgeTitle", { models: plural(chosen) })}
              description={purgeDesc(chosen, "trashPage.purgeDesc")}
              confirmLabel={t("trashPage.deletePermanently")}
              destructive
              onConfirm={() => doPurge(chosen)}
            />
            <ConfirmDialog
              trigger={
                <Button type="button" variant="destructive" disabled={busy}>
                  {t("trashPage.empty")}
                </Button>
              }
              title={t("trashPage.purgeTitle", { models: plural(actionable) })}
              description={purgeDesc(actionable, "trashPage.emptyDesc")}
              confirmLabel={t("trashPage.empty")}
              destructive
              onConfirm={() => doPurge(actionable)}
            />
          </div>
        )}
      </div>

      {query.isLoading ? (
        <Skeleton className="h-32 w-full rounded-lg" />
      ) : query.isError ? (
        <p role="alert" className="text-sm text-destructive">
          {query.error instanceof ApiError ? query.error.detail : t("trashPage.loadError")}
        </p>
      ) : items.length === 0 ? (
        <EmptyState
          icon={Trash2Icon}
          title={t("trashPage.isEmpty")}
        />
      ) : (
        <div className="space-y-2">
          {canWrite && actionable.length > 0 && (
            <label className="flex items-center gap-3 px-[calc(1rem+1px)] text-sm text-muted-foreground">
              <Checkbox
                aria-label={t("trashPage.selectAll")}
                checked={chosen.length === actionable.length}
                onCheckedChange={(v) =>
                  setSelected(v === true ? new Set(actionable.map((i) => i.key)) : new Set())
                }
              />
              {t("trashPage.selectAll")}
            </label>
          )}
          {items.map((item) => {
            const may = canWrite && mayAct(item.owner);
            return (
              <Card key={item.key} className="py-3">
                <CardContent className={cn("grid items-center gap-3", ROW_GRID)}>
                  {may ? (
                    <Checkbox
                      aria-label={t("trashPage.selectItem", { name: item.name })}
                      checked={selected.has(item.key)}
                      onCheckedChange={() => toggle(item.key)}
                    />
                  ) : (
                    <span aria-hidden />
                  )}
                  <div className="min-w-0">
                    <div className="truncate font-medium">{item.name}</div>
                    <div className="text-xs text-muted-foreground">
                      {t("trashPage.deleted", { date: formatDateTime(item.deleted_at) })}
                      {item.deleted_by ? ` ${t("trashPage.by", { name: item.deleted_by })}` : ""}{item.file_count === null ? "" : ` · ${t("trashPage.files", { count: item.file_count })}`} · {humanizeBytes(item.size_bytes)}
                      {item.purge_at ? ` · ${t("trashPage.purgedOn", { date: formatDateTime(item.purge_at) })}` : ""}
                    </div>
                  </div>
                  {may ? (
                    <Button
                      type="button"
                      size="sm"
                      variant="outline"
                      className="w-full"
                      disabled={busy}
                      onClick={() => doRestore([item])}
                    >
                      <RotateCcwIcon /> {t("trashPage.restore")}
                    </Button>
                  ) : (
                    <span aria-hidden />
                  )}
                </CardContent>
              </Card>
            );
          })}
        </div>
      )}
      <p className="text-xs text-muted-foreground">
        <Link to="/library" className="underline">
          {t("trashPage.back")}
        </Link>
      </p>
    </PageContainer>
  );
}
