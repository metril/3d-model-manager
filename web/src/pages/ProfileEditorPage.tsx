/**
 * Profile editor (E2): OrcaSlicer-style tabs of aligned setting cards over the resolved
 * (inheritance-flattened) settings of one profile, with a Compare table, dependencies
 * switches and a dirty guard. System profiles open read-only with "Save as new".
 */
import { useRef, useState } from "react";
import { Link, useBlocker, useNavigate, useParams } from "@tanstack/react-router";
import { ArrowLeftIcon, Columns2Icon, HistoryIcon, Loader2Icon, SearchIcon } from "lucide-react";
import { AiBadge, HistoryDialog } from "@/components/inventory/SlicerHistory";
import { useTranslation } from "react-i18next";
import { toast } from "sonner";

import { useAuth } from "@/api/auth";
import { ApiError } from "@/api/client";
import { useProfileSettings, useSaveProfileAs, useUpdateProfileSettings } from "@/api/slicing";
import type { ProfileSetting, ProfileSettings, SettingValue } from "@/api/types";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { CompareTable } from "@/components/profile-editor/CompareTable";
import { DependenciesCards, type DepsStates } from "@/components/profile-editor/DependenciesCards";
import { CardRows, type EditorCtx } from "@/components/profile-editor/SettingFields";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { SettingsCard } from "@/components/ui/settings-card";
import { Switch } from "@/components/ui/switch";
import { TooltipProvider } from "@/components/ui/tooltip";
import {
  buildPatch,
  cardsOf,
  changedKeys,
  depsValue,
  draftCount,
  editKey,
  emptyDraft,
  initDeps,
  isNotesKey,
  matchesQuery,
  resetKey,
  tabsOf,
  type Draft,
} from "@/lib/profileEditor";
import { canEditItem, readOnlyText } from "@/lib/permissions";
import { cn } from "@/lib/utils";

const KIND_CHIP: Record<string, string> = {
  filament: "bg-emerald-500/15 text-emerald-500",
  process: "bg-sky-500/15 text-sky-500",
  printer: "bg-violet-500/15 text-violet-500",
};

function savedOf(settings: Record<string, ProfileSetting>, key: string): ProfileSetting {
  return (
    settings[key] ?? {
      value: key === "compatible_printers" || key === "compatible_prints" ? [] : "",
      parent_value: null,
      inherited: false,
      changed: false,
      tab: "Dependencies",
      group: "",
    }
  );
}

function initialDeps(data: ProfileSettings): DepsStates {
  return {
    printers: initDeps(data.settings.compatible_printers?.value),
    prints: initDeps(data.settings.compatible_prints?.value),
  };
}

export function ProfileEditorPage() {
  const { id } = useParams({ strict: false }) as { id: string };
  const { t } = useTranslation();
  const query = useProfileSettings(Number(id));
  // A restore starts the editor over with the restored values.
  const [restores, setRestores] = useState(0);
  if (query.isLoading) return <Skeleton className="mx-auto h-96 w-full max-w-6xl rounded-xl" />;
  if (query.isError || !query.data) {
    return (
      <p role="alert" className="text-sm text-destructive">
        {query.error instanceof ApiError ? query.error.detail : t("profileEditor.loadFailed")}
      </p>
    );
  }
  return (
    <Editor
      key={`${query.data.id}:${restores}`}
      data={query.data}
      onRestored={() => setRestores((n) => n + 1)}
    />
  );
}

function Editor({ data, onRestored }: { data: ProfileSettings; onRestored: () => void }) {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const { can } = useAuth();
  const canWrite = can("inventory:write");
  const theirs = !data.read_only && canWrite && !canEditItem(data);
  const readOnly = data.read_only || !canWrite || !canEditItem(data);
  const hasParent = data.parent != null;

  const [draft, setDraft] = useState<Draft>(emptyDraft);
  const [deps, setDeps] = useState<DepsStates>(() => initialDeps(data));
  const [tab, setTab] = useState<string | null>(null);
  const [q, setQ] = useState("");
  const [modifiedOnly, setModifiedOnly] = useState(false);
  const [compare, setCompare] = useState(false);
  const [historyOpen, setHistoryOpen] = useState(false);
  const [saveAsOpen, setSaveAsOpen] = useState(false);
  const [saveAsName, setSaveAsName] = useState("");
  const [saveAsError, setSaveAsError] = useState<string | null>(null);

  const update = useUpdateProfileSettings(data.id);
  const saveAs = useSaveProfileAs(data.id);

  const dirty = draftCount(draft) > 0;
  const dirtyRef = useRef(false);
  dirtyRef.current = dirty;
  const blocker = useBlocker({
    shouldBlockFn: () => dirtyRef.current,
    enableBeforeUnload: () => dirtyRef.current,
    withResolver: true,
  });

  const changed = changedKeys(data.settings, draft, hasParent);
  const tabs = tabsOf(data.sections, data.settings);
  const active = tab && tabs.includes(tab) ? tab : (tabs[0] ?? "");
  const counts = new Map<string, number>();
  for (const k of changed) counts.set(data.settings[k].tab, (counts.get(data.settings[k].tab) ?? 0) + 1);

  const ctx: EditorCtx = {
    settings: data.settings,
    draft,
    hasParent,
    readOnly,
    edit: (key, value: SettingValue) => setDraft((d) => editKey(d, key, value, savedOf(data.settings, key))),
    reset: (key) => setDraft((d) => resetKey(d, key, savedOf(data.settings, key))),
  };

  function discard() {
    setDraft(emptyDraft);
    setDeps(initialDeps(data));
  }

  function changeDeps(which: "printers" | "prints", next: DepsStates["printers"]) {
    setDeps((d) => ({ ...d, [which]: next }));
    ctx.edit(which === "printers" ? "compatible_printers" : "compatible_prints", depsValue(next));
  }

  function save() {
    update.mutate(buildPatch(draft), {
      onSuccess: (fresh) => {
        setDraft(emptyDraft);
        setDeps(initialDeps(fresh));
        toast.success(t("profileEditor.saved"));
      },
      onError: (e) => toast.error(e instanceof ApiError ? e.detail : t("profileEditor.saveFailed")),
    });
  }

  function submitSaveAs() {
    setSaveAsError(null);
    saveAs.mutate(
      { name: saveAsName.trim(), ...buildPatch(draft) },
      {
        onSuccess: (created) => {
          dirtyRef.current = false;
          setSaveAsOpen(false);
          toast.success(t("profileEditor.createdCopy", { name: created.name }));
          void navigate({ to: "/profiles/$id/edit", params: { id: String(created.id) } });
        },
        onError: (e) => setSaveAsError(e instanceof ApiError ? e.detail : t("profileEditor.saveFailed")),
      },
    );
  }

  const searching = q.trim() !== "";
  const visibleTabs = searching ? tabs : [active];
  type Item = { tab: string; custom: true } | { tab: string; custom: false; group: string; keys: string[] };
  const cards = visibleTabs.flatMap((tb): Item[] => {
    if (tb === "Dependencies" && data.kind !== "printer") return searching ? [] : [{ tab: tb, custom: true }];
    return cardsOf(tb, data.sections, data.settings)
      .map((c): Item => ({
        tab: tb,
        custom: false,
        group: c.group,
        keys: c.keys.filter((k) => matchesQuery(k, q) && (!modifiedOnly || changed.has(k))),
      }))
      .filter((c) => !c.custom && c.keys.length > 0);
  });

  const chip = KIND_CHIP[data.kind];
  return (
    <TooltipProvider>
      <div className="mx-auto flex w-full max-w-[1280px] flex-col gap-4">
        <header className="flex flex-wrap items-center gap-3">
          <Button asChild variant="ghost" size="icon-sm" aria-label={t("profileEditor.back")}>
            <Link to="/inventory/profiles">
              <ArrowLeftIcon className="size-4" />
            </Link>
          </Button>
          <div className="flex min-w-[260px] flex-1 flex-col gap-1">
            <div className="flex items-center gap-2">
              <h1 className="min-w-0 truncate text-base font-semibold" title={data.name}>
                {data.name}
              </h1>
              <Badge variant="outline" className={cn("border-transparent font-mono text-[10px] uppercase", chip)}>
                {t(`profileEditor.kind.${data.kind}`)}
              </Badge>
              <AiBadge row={data} />
            </div>
            <p className="text-xs text-muted-foreground">
              {data.read_only ? t("profileEditor.systemProfile") : t("profileEditor.userProfile")}
              {data.parent ? (
                <>
                  {" · "}
                  {t("profileEditor.inherits")}{" "}
                  <Link to="/profiles/$id/edit" params={{ id: String(data.parent.id) }} className="text-primary hover:underline">
                    {data.parent.name}
                  </Link>
                  {" · "}
                  <span className="text-primary">{t("profileEditor.changedFromParent", { count: changed.size })}</span>
                </>
              ) : null}
            </p>
          </div>
          <label className="flex h-8 w-60 items-center gap-1.5 rounded-lg border px-2.5">
            <SearchIcon className="size-3.5 text-muted-foreground" aria-hidden />
            <input
              value={q}
              onChange={(e) => setQ(e.target.value)}
              placeholder={t("profileEditor.search")}
              aria-label={t("profileEditor.search")}
              className="w-full bg-transparent text-sm outline-none"
            />
          </label>
          <label className="flex items-center gap-2 text-sm">
            {t("profileEditor.modifiedOnly")}
            <Switch checked={modifiedOnly} onCheckedChange={setModifiedOnly} aria-label={t("profileEditor.modifiedOnly")} />
          </label>
          {data.changed_by ? (
            <Button type="button" size="sm" variant="outline" disabled={dirty} onClick={() => setHistoryOpen(true)}>
              <HistoryIcon className="size-3.5" />
              {t("slicerHistory.button")}
            </Button>
          ) : null}
          <Button type="button" size="sm" variant={compare ? "secondary" : "outline"} aria-pressed={compare} onClick={() => setCompare((c) => !c)}>
            <Columns2Icon className="size-3.5" />
            {t("profileEditor.compare")}
          </Button>
          {canWrite ? (
            <>
              {!readOnly ? (
                <Button type="button" size="sm" variant="ghost" disabled={!dirty || update.isPending} onClick={discard}>
                  {t("profileEditor.discard")}
                </Button>
              ) : null}
              <Button
                type="button"
                size="sm"
                variant="outline"
                onClick={() => {
                  setSaveAsName(`${data.name} copy`);
                  setSaveAsError(null);
                  setSaveAsOpen(true);
                }}
              >
                {theirs ? t("ownership.makeCopy") : t("profileEditor.saveAsNew")}
              </Button>
              {!readOnly ? (
                <Button type="button" size="sm" disabled={!dirty || update.isPending} onClick={save}>
                  {update.isPending ? <Loader2Icon className="size-3.5 animate-spin" /> : null}
                  {t("profileEditor.save")}
                </Button>
              ) : null}
            </>
          ) : null}
        </header>

        <HistoryDialog
          owner="profiles"
          id={data.id}
          name={data.name}
          canEdit={!readOnly}
          open={historyOpen}
          onOpenChange={setHistoryOpen}
          onRestored={onRestored}
        />

        {readOnly ? (
          <p className="rounded-lg border bg-muted/40 px-3 py-2 text-xs text-muted-foreground">
            {data.read_only
              ? t("profileEditor.readOnlyNote")
              : theirs
                ? readOnlyText(t, data.created_by_username)
                : t("profileEditor.noPermission")}
          </p>
        ) : null}

        {compare ? (
          <CompareTable
            profileId={data.id}
            profileName={data.name}
            kind={data.kind}
            parent={data.parent}
            query={q}
            ctx={ctx}
          />
        ) : (
          <>
            <nav role="tablist" aria-label={t("profileEditor.groups")} className="flex flex-wrap border-b">
              {tabs.map((tb) => (
                <button
                  key={tb}
                  type="button"
                  role="tab"
                  aria-selected={tb === active && !searching}
                  onClick={() => {
                    setTab(tb);
                    setQ("");
                  }}
                  className={cn(
                    "-mb-px mr-5 inline-flex h-10 items-center gap-1.5 border-b-2 border-transparent text-sm font-medium text-muted-foreground hover:text-foreground",
                    tb === active && !searching && "border-primary text-foreground",
                  )}
                >
                  {tb}
                  {counts.get(tb) ? (
                    <span className="inline-flex h-4 min-w-4 items-center justify-center rounded-full bg-primary/15 px-1 text-[10px] font-bold text-primary">
                      {counts.get(tb)}
                    </span>
                  ) : null}
                </button>
              ))}
            </nav>

            {active === "Setting overrides" && !searching ? (
              <p className="text-xs text-muted-foreground">{t("profileEditor.overridesNote")}</p>
            ) : null}

            <div className="grid grid-cols-1 items-stretch gap-4 lg:grid-cols-2">
              {cards.length === 0 ? (
                <p className="col-span-full rounded-xl border p-8 text-center text-sm text-muted-foreground">
                  {t("profileEditor.noMatches")}
                </p>
              ) : null}
              {cards.map((c) =>
                c.custom ? (
                  <DependenciesCards key="deps" kind={data.kind} profileName={data.name} states={deps} onChange={changeDeps} ctx={ctx} />
                ) : (
                  <SettingsCard
                    key={`${c.tab}/${c.group}`}
                    title={searching ? `${c.tab} · ${c.group}` : c.group}
                    className={cn("h-full", c.keys.every(isNotesKey) && "lg:col-span-2")}
                  >
                    <CardRows keys={c.keys} ctx={ctx} override={c.tab === "Setting overrides"} />
                  </SettingsCard>
                ),
              )}
            </div>
          </>
        )}
      </div>

      <Dialog open={saveAsOpen} onOpenChange={(o) => !saveAs.isPending && setSaveAsOpen(o)}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>{t("profileEditor.saveAsNew")}</DialogTitle>
          </DialogHeader>
          <form
            className="flex flex-col gap-3"
            onSubmit={(e) => {
              e.preventDefault();
              if (saveAsName.trim()) submitSaveAs();
            }}
          >
            <Input value={saveAsName} aria-label={t("profileEditor.newName")} onChange={(e) => setSaveAsName(e.target.value)} />
            {saveAsError ? (
              <p role="alert" className="text-xs text-destructive">
                {saveAsError}
              </p>
            ) : null}
            <DialogFooter>
              <Button type="button" variant="ghost" onClick={() => setSaveAsOpen(false)} disabled={saveAs.isPending}>
                {t("profileEditor.cancel")}
              </Button>
              <Button type="submit" disabled={!saveAsName.trim() || saveAs.isPending}>
                {saveAs.isPending ? <Loader2Icon className="size-3.5 animate-spin" /> : null}
                {t("profileEditor.create")}
              </Button>
            </DialogFooter>
          </form>
        </DialogContent>
      </Dialog>

      <ConfirmDialog
        open={blocker.status === "blocked"}
        onOpenChange={(o) => {
          if (!o) blocker.reset?.();
        }}
        title={t("formDialog.discardTitle")}
        description={t("formDialog.discardDesc")}
        confirmLabel={t("formDialog.discard")}
        cancelLabel={t("formDialog.keepEditing")}
        destructive
        onConfirm={() => blocker.proceed?.()}
      />
    </TooltipProvider>
  );
}
