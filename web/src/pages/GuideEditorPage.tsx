/** The assembly guide editor: a draft of the whole document, saved at once. */
import { useCallback, useEffect, useMemo, useReducer, useRef, useState, useSyncExternalStore } from "react";
import { Link, getRouteApi, useBlocker } from "@tanstack/react-router";
import { useQueryClient } from "@tanstack/react-query";
import { Loader2Icon, PlayIcon, TriangleAlertIcon } from "lucide-react";
import { useTranslation } from "react-i18next";
import { toast } from "sonner";

import { useAssembly } from "@/api/assemblies";
import { useAuth } from "@/api/auth";
import { ApiError } from "@/api/client";
import { fetchGuide, useGuide, useSaveGuide } from "@/api/guides";
import { useModel } from "@/api/library";
import type { GuideOut, ModelDetail } from "@/api/types";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { applyCount, draftProblems, draftWarnings, type Warning, type Where } from "@/components/guide-editor/checks";
import { EditorContext, type EditorValue } from "@/components/guide-editor/context";
import { fromGuide, historyReducer, newHistory, stepsOf, toGuideIn, toPreview, type Draft } from "@/components/guide-editor/draft";
import { EditorStage } from "@/components/guide-editor/EditorStage";
import { Inspector } from "@/components/guide-editor/Inspector";
import { NotesTab } from "@/components/guide-editor/NotesTab";
import { PartsTab } from "@/components/guide-editor/PartsTab";
import { StepExtras } from "@/components/guide-editor/StepExtras";
import { StepList } from "@/components/guide-editor/StepList";
import { ViewerStateProvider } from "@/components/model-detail/dock/ViewerStateContext";
import { useViewerState } from "@/components/model-detail/dock/viewerState";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { Skeleton } from "@/components/ui/skeleton";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { glbFiles } from "@/components/viewer/viewable";
import { useDocumentTitle } from "@/hooks/useDocumentTitle";
import { can, isOwnerOrAdmin } from "@/lib/permissions";
import { cn } from "@/lib/utils";

const routeApi = getRouteApi("/models/$slug/guide/edit");

export function GuideEditorPage() {
  const { slug } = routeApi.useParams();
  const { t } = useTranslation();
  const auth = useAuth();
  const modelQuery = useModel(slug);
  const model = modelQuery.data;
  // Held: a new version uploaded meanwhile must not swap the draft away.
  const [held, setHeld] = useState<{ model: number; revision: number }>();
  const current = model?.current_revision?.id;
  if (model && current !== undefined && held?.model !== model.id) setHeld({ model: model.id, revision: current });
  const revisionId = held && held.model === model?.id ? held.revision : current;
  const guideQuery = useGuide(revisionId);
  const glbable = useMemo(() => (model ? glbFiles(model) : []), [model]);

  if (modelQuery.isLoading || guideQuery.isLoading || auth.isLoading) {
    return <Skeleton className="m-4 h-64" />;
  }
  const guide = guideQuery.data;
  const allowed =
    guide?.can_edit ?? (can(auth.data, "library:write") && isOwnerOrAdmin(auth.data, model?.created_by_user_id));
  // A failed refetch keeps the editor and its draft.
  if (!model || revisionId === undefined || guide === undefined || !allowed) {
    return (
      <div className="flex flex-col items-start gap-3 p-4 text-sm">
        <p className="text-muted-foreground">
          {modelQuery.isError || guideQuery.isError ? t("guidePage.loadError") : t("guideEditor.notAllowed")}
        </p>
        <Button asChild variant="outline">
          <Link to="/models/$slug" params={{ slug }}>
            {t("guidePage.back")}
          </Link>
        </Button>
      </div>
    );
  }

  return (
    <ViewerStateProvider key={model.id} model={model} glbable={glbable}>
      <Editor key={model.id} model={model} revision={revisionId} guide={guide} />
    </ViewerStateProvider>
  );
}

interface Base {
  revisionId: number;
  /** `null`: nothing written yet. */
  version: number | null;
  guide: GuideOut | null;
  /** The draft as last saved or loaded. */
  draft: Draft;
}

function baseOf(revisionId: number, guide: GuideOut | null): Base {
  return { revisionId, guide, version: guide?.version ?? null, draft: fromGuide(guide) };
}

type Tab = "steps" | "parts" | "notes";
type Pane = "list" | "actions" | "extras";

function Editor({ model, revision: initialRevision, guide }: { model: ModelDetail; revision: number; guide: GuideOut | null }) {
  const { t } = useTranslation();
  useDocumentTitle(`${model.name} · ${t("guideEditor.chip")}`);
  const navigate = routeApi.useNavigate();
  const queryClient = useQueryClient();
  const { assembly, playback } = useViewerState();
  // The draft belongs to the version it was opened on.
  const [base, setBase] = useState(() => baseOf(initialRevision, guide));
  const { revisionId } = base;
  const [history, dispatch] = useReducer(historyReducer, base.draft, newHistory);
  const draft = history.present;
  const dirty = draft !== base.draft;
  const save = useSaveGuide(revisionId);
  const [conflict, setConflict] = useState<GuideOut | null | undefined>(undefined);

  const saved = useAssembly(revisionId);
  const components = useMemo(() => saved.data?.components ?? [], [saved.data]);
  const files = useMemo(() => model.current_revision?.files ?? [], [model]);
  const edit = useCallback(
    (change: (draft: Draft) => Draft, merge?: string) => dispatch({ type: "edit", change, merge }),
    [],
  );
  const value: EditorValue = { model, revisionId, files, components, draft, edit };

  // Live preview.
  const preview = useMemo(() => toPreview(draft, base.guide, revisionId), [draft, base.guide, revisionId]);
  useEffect(() => playback.setDraft(preview), [playback, preview]);

  // Someone else's save replaces an untouched draft.
  if (!dirty && !save.isPending && guide && guide.version > (base.version ?? 0)) {
    const next = baseOf(revisionId, guide);
    setBase(next);
    dispatch({ type: "reset", draft: next.draft });
  }

  const [tab, setTab] = useState<Tab>("steps");
  const [pane, setPane] = useState<Pane>("actions");
  const [focus, setFocus] = useState<string | null>(null);
  const steps = stepsOf(draft);
  const [stepId, setStepId] = useState<string | null>(() => steps[0]?.id ?? null);
  const [openId, setOpenId] = useState<string | null>(() => steps[0]?.actions[0]?.id ?? null);
  const step = steps.find((s) => s.id === stepId) ?? steps[0];
  const open = step?.actions.find((a) => a.id === openId) ?? step?.actions[0];
  const shownId = open?.id;

  const selectStep = useCallback((id: string | null, actionId?: string) => {
    setStepId(id);
    setOpenId(actionId ?? null);
  }, []);

  // The stage holds the open action at its start.
  const hasStage = assembly !== null;
  useEffect(() => {
    if (!hasStage) return;
    if (!shownId) return playback.stop();
    if (playback.getSnapshot().actionId !== shownId) playback.show(shownId, { play: false });
  }, [hasStage, shownId, playback]);
  // Stepping on in the play bar opens that action.
  const { actionId } = useSyncExternalStore(playback.subscribe, playback.getSnapshot);
  const [seen, setSeen] = useState(actionId);
  if (seen !== actionId) {
    setSeen(actionId);
    if (actionId && step?.actions.some((a) => a.id === actionId)) setOpenId(actionId);
  }

  const openAction = useCallback(
    (id: string) => {
      setOpenId(id);
      playback.select([]);
      // Also when it is the one on stage: back to its start and camera.
      if (playback.getSnapshot().actionId !== null) playback.show(id, { play: false });
    },
    [playback],
  );

  const paths = useMemo(() => new Set(files.map((f) => f.rel_path)), [files]);
  const warnings = useMemo(() => draftWarnings(draft, components, paths, base.guide), [draft, components, paths, base.guide]);
  const problems = draftProblems(draft);
  const warnedSteps = new Set(
    steps
      .filter((s) =>
        [...warnings, ...problems].some(
          (w) =>
            w.where.step === s.id ||
            s.hardware.some((u) => u.item === w.where.item) ||
            s.parts.some((u) => u.part === w.where.part),
        ),
      )
      .map((s) => s.id),
  );

  function jump(where: Where) {
    setFocus(where.part ?? where.item ?? where.tool ?? null);
    if (where.part || where.item || where.tool) return setTab("parts");
    if (where.note) return setTab("notes");
    setTab("steps");
    const id = where.step ?? draft.sections.find((s) => s.id === where.section)?.steps[0]?.id;
    if (id) selectStep(id, where.action);
    setPane(where.action ? "actions" : where.step ? "extras" : "list");
  }

  function submit(version = base.version) {
    if (problems.length) {
      toast.error(t(`guideEditor.problem.${problems[0].code}`));
      jump(problems[0].where);
      return;
    }
    const sent = draft;
    save.mutate(
      { guide: toGuideIn(sent), version },
      {
        onSuccess: (out) => {
          setConflict(undefined);
          if (sent.accept_changed) {
            // The flag is spent: start again from what was saved.
            const next = baseOf(revisionId, out);
            setBase(next);
            dispatch({ type: "reset", draft: next.draft });
          } else setBase({ revisionId, guide: out, version: out.version, draft: sent });
          toast.success(t("guideEditor.saved"));
        },
        onError: async (error) => {
          if (error instanceof ApiError && error.status === 412) {
            try {
              setConflict(await fetchGuide(revisionId));
            } catch {
              toast.error(t("guideEditor.saveFailed"));
            }
          } else toast.error(error instanceof ApiError ? error.detail : t("guideEditor.saveFailed"));
        },
      },
    );
  }

  function reload(latest: GuideOut | null) {
    const next = baseOf(revisionId, latest);
    queryClient.setQueryData(["models", "guide", revisionId], latest);
    setBase(next);
    dispatch({ type: "reset", draft: next.draft });
    setConflict(undefined);
  }

  useEffect(() => {
    function onKey(event: KeyboardEvent) {
      const key = event.key.toLowerCase();
      if (!(event.ctrlKey || event.metaKey) || event.altKey || (key !== "z" && key !== "y")) return;
      // Fields and dialogs undo their own typing.
      if ((event.target as Element).closest?.('input,textarea,select,[contenteditable="true"],[role="dialog"]')) return;
      event.preventDefault();
      dispatch({ type: key === "y" || event.shiftKey ? "redo" : "undo" });
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  const dirtyRef = useRef(dirty);
  useEffect(() => {
    dirtyRef.current = dirty;
  });
  const blocker = useBlocker({
    shouldBlockFn: () => dirtyRef.current,
    enableBeforeUnload: () => dirtyRef.current,
    withResolver: true,
  });

  function previewStep() {
    const first = step?.actions[0]?.id;
    setTab("steps");
    if (!first) return;
    setOpenId(first);
    playback.show(first);
  }

  const toCheck = warnings.length + problems.length;

  return (
    <EditorContext.Provider value={value}>
      <Tabs
        value={tab}
        onValueChange={(next) => {
          setFocus(null);
          setTab(next as Tab);
        }}
        className="flex h-svh min-w-0 flex-col gap-0 overflow-hidden bg-background text-sm"
      >
        <header className="border-b border-border px-3 md:px-6">
          <div className="flex items-center gap-2 py-3">
            <h1 className="min-w-0 truncate text-lg font-semibold" title={model.name}>
              {model.name}
            </h1>
            <Badge variant="secondary" className="max-md:hidden">
              {t("guideEditor.chip")}
            </Badge>
            <span className={cn("shrink-0 text-xs text-primary", !dirty && "invisible")} role="status">
              <span className="max-sm:sr-only">{t("editorPage.unsaved")}</span>
              <span aria-hidden className="sm:hidden">
                ●
              </span>
            </span>
            <div className="ml-auto flex shrink-0 gap-2">
              <Button type="button" variant="outline" aria-label={t("guideEditor.preview")} disabled={!step?.actions.length || !assembly} onClick={previewStep}>
                <PlayIcon />
                <span className="max-sm:hidden">{t("guideEditor.preview")}</span>
              </Button>
              <Button type="button" variant="ghost" onClick={() => void navigate({ to: "/models/$slug", params: { slug: model.slug } })}>
                {t("saveBar.discard")}
              </Button>
              <Button type="button" disabled={save.isPending || (!dirty && base.version !== null)} onClick={() => submit()}>
                {save.isPending && <Loader2Icon className="animate-spin" />}
                {t("common.save")}
              </Button>
            </div>
          </div>
          <div className="flex items-center justify-between gap-2 pb-1">
            <TabsList variant="line" className="p-0">
              <TabsTrigger value="steps">{t("guidePage.steps")}</TabsTrigger>
              <TabsTrigger value="parts">{t("guideEditor.partsList")}</TabsTrigger>
              <TabsTrigger value="notes">{t("guidePage.notes")}</TabsTrigger>
            </TabsList>
            <ToCheck
              count={toCheck}
              warnings={warnings}
              problems={problems}
              onJump={jump}
              onFix={(w) => edit((d) => applyCount(d, w))}
              onAccept={() => edit((d) => ({ ...d, accept_changed: true }))}
              stepNumber={(id) => steps.findIndex((s) => s.id === id) + 1}
            />
          </div>
        </header>

        <TabsContent value="steps" forceMount className="min-h-0 data-[state=inactive]:hidden">
          <div className="flex h-full min-h-0 flex-col lg:grid lg:grid-cols-[220px_minmax(0,1fr)_340px] lg:grid-rows-[minmax(0,1fr)_minmax(0,310px)] xl:grid-cols-[260px_minmax(0,1fr)_400px]">
            <div className="h-[40svh] min-h-60 shrink-0 lg:col-start-2 lg:row-start-1 lg:h-auto lg:min-h-0">
              {tab === "steps" && <EditorStage onDrag={setOpenId} />}
            </div>
            <div role="tablist" aria-label={t("guideEditor.panes")} className="grid shrink-0 grid-cols-3 gap-1 border-y border-border p-1 lg:hidden">
              {(["list", "actions", "extras"] as const).map((p) => (
                <Button key={p} type="button" role="tab" aria-selected={pane === p} variant={pane === p ? "secondary" : "ghost"} onClick={() => setPane(p)}>
                  {t(`guideEditor.pane.${p}`)}
                </Button>
              ))}
            </div>
            <nav
              aria-label={t("guidePage.steps")}
              className={cn("min-h-0 overflow-y-auto border-border max-lg:flex-1 lg:col-start-1 lg:row-span-2 lg:row-start-1 lg:border-r", pane !== "list" && "max-lg:hidden")}
            >
              <StepList
                stepId={step?.id ?? null}
                warned={warnedSteps}
                onSelect={(id) => {
                  selectStep(id);
                  setPane("actions");
                }}
              />
            </nav>
            <div className={cn("@container min-h-0 overflow-y-auto border-border max-lg:flex-1 lg:col-start-2 lg:row-start-2 lg:border-t", pane !== "extras" && "max-lg:hidden")}>
              {step && <StepExtras key={step.id} step={step} />}
            </div>
            <div className={cn("min-h-0 overflow-y-auto border-border max-lg:flex-1 lg:col-start-3 lg:row-span-2 lg:row-start-1 lg:border-l", pane !== "actions" && "max-lg:hidden")}>
              {step ? (
                <Inspector
                  key={step.id}
                  step={step}
                  number={steps.indexOf(step) + 1}
                  openId={shownId ?? null}
                  onOpen={openAction}
                  onStep={selectStep}
                />
              ) : (
                <p className="p-4 text-muted-foreground">{t("guideEditor.noSteps")}</p>
              )}
            </div>
          </div>
        </TabsContent>
        <TabsContent value="parts" className="min-h-0 overflow-y-auto">
          <PartsTab warnings={warnings} focus={focus} />
        </TabsContent>
        <TabsContent value="notes" className="min-h-0 overflow-y-auto">
          <NotesTab />
        </TabsContent>
      </Tabs>

      <ConfirmDialog
        open={blocker.status === "blocked"}
        onOpenChange={(o) => !o && blocker.reset?.()}
        title={t("formDialog.discardTitle")}
        description={t("formDialog.discardDesc")}
        confirmLabel={t("formDialog.discard")}
        cancelLabel={t("formDialog.keepEditing")}
        destructive
        onConfirm={() => blocker.proceed?.()}
      />
      <Dialog open={conflict !== undefined} onOpenChange={(o) => !o && setConflict(undefined)}>
        <DialogContent className="sm:max-w-md">
          <DialogHeader>
            <DialogTitle>{t("guideEditor.conflictTitle")}</DialogTitle>
            <DialogDescription>
              {t("guideEditor.conflictBody", { saved: conflict?.version ?? 0, yours: base.version ?? 0 })}
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button type="button" variant="ghost" onClick={() => setConflict(undefined)}>
              {t("formDialog.keepEditing")}
            </Button>
            <Button type="button" variant="outline" onClick={() => reload(conflict ?? null)}>
              {t("guideEditor.reload")}
            </Button>
            <Button type="button" variant="destructive" disabled={save.isPending} onClick={() => submit(conflict?.version ?? null)}>
              {t("guideEditor.overwrite")}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </EditorContext.Provider>
  );
}

function ToCheck({
  count,
  warnings,
  problems,
  stepNumber,
  onJump,
  onFix,
  onAccept,
}: {
  count: number;
  warnings: Warning[];
  problems: ReturnType<typeof draftProblems>;
  stepNumber: (id: string) => number;
  onJump: (where: Where) => void;
  onFix: (warning: Warning) => void;
  onAccept: () => void;
}) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const go = (where: Where) => {
    setOpen(false);
    onJump(where);
  };
  const rows = [
    ...problems.map((p) => ({ where: p.where, text: t(`guideEditor.problem.${p.code}`), warning: null as Warning | null })),
    ...warnings.map((w) => ({
      where: w.where,
      text: t(`guideEditor.warning.${w.code}`, { name: w.name, listed: w.listed, used: w.used }),
      warning: w,
    })),
  ];
  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger asChild>
        <Button type="button" variant="ghost" size="sm" className={cn("text-amber-500 hover:text-amber-500", !count && "invisible")}>
          <TriangleAlertIcon />
          {t("guideEditor.thingsToCheck", { count })}
        </Button>
      </PopoverTrigger>
      <PopoverContent align="end" collisionPadding={8} className="max-h-[60svh] w-96 max-w-[calc(100vw-1rem)] gap-0 overflow-y-auto p-1">
        {rows.map((row, i) => (
          <div key={i} className="flex items-center gap-1">
            <button
              type="button"
              onClick={() => go(row.where)}
              className="min-h-9 min-w-0 flex-1 rounded-md px-2 py-1.5 text-left break-words outline-none hover:bg-muted focus-visible:ring-2 focus-visible:ring-ring/50"
            >
              {row.text}
              {row.where.step && (
                <span className="block text-xs text-muted-foreground">
                  {t("guideEditor.stepNumber", { n: stepNumber(row.where.step) })}
                </span>
              )}
            </button>
            {row.warning?.used !== undefined && row.warning.used > 0 && (
              <Button type="button" variant="outline" size="xs" onClick={() => onFix(row.warning!)}>
                {t("guideEditor.use", { n: row.warning.used })}
              </Button>
            )}
            {row.warning?.code === "file_changed" && (
              <Button type="button" variant="outline" size="xs" onClick={onAccept}>
                {t("guideEditor.accept")}
              </Button>
            )}
          </div>
        ))}
      </PopoverContent>
    </Popover>
  );
}
