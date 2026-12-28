/** The assembly guide editor: the guide's outline, the steps being looked at,
 * and a draft of what was changed, saved as operations. */
import { useCallback, useEffect, useLayoutEffect, useMemo, useReducer, useRef, useState, useSyncExternalStore } from "react";
import { Link, getRouteApi, useBlocker } from "@tanstack/react-router";
import { useQueryClient } from "@tanstack/react-query";
import { Loader2Icon, PlayIcon, TriangleAlertIcon } from "lucide-react";
import { useTranslation } from "react-i18next";
import { toast } from "sonner";

import { useAssembly } from "@/api/assemblies";
import { useAuth } from "@/api/auth";
import { api, ApiError } from "@/api/client";
import {
  emptiedGuideVersion,
  fetchGuideOutline,
  outlineKey,
  stepKey,
  useGuideMotion,
  useGuideOutline,
  useGuideSteps,
  useGuideWarnings,
  usePatchGuide,
} from "@/api/guides";
import { modelQueryOptions, useModel } from "@/api/library";
import type {
  GuideMotionAction,
  GuideOutline,
  GuideStep,
  GuideStepFull,
  GuideStepsPage,
  GuideWarning,
  ModelDetail,
} from "@/api/types";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { useFreshItems } from "@/components/guide-editor/freshItems";
import {
  applyCount,
  countWarnings,
  draftProblems,
  goneFiles,
  withoutGone,
  type Count,
  type Gone,
  type Where,
} from "@/components/guide-editor/checks";
import { EditorContext, type EditorValue, type Placing } from "@/components/guide-editor/context";
import {
  EMPTY_DRAFT,
  fromOutline,
  historyReducer,
  itemLabel,
  itemName,
  liveStep,
  newHistory,
  stepIn,
  summaries,
  viewOf,
  type Draft,
  type DraftSection,
  type ListKey,
} from "@/components/guide-editor/draft";
import { EditorStage } from "@/components/guide-editor/EditorStage";
import { Inspector } from "@/components/guide-editor/Inspector";
import { NotesTab } from "@/components/guide-editor/NotesTab";
import { PartsTab } from "@/components/guide-editor/PartsTab";
import { entryRows, guideRows, stepRows, type DiffRow, type Names } from "@/components/guide-editor/conflictDiff";
import {
  applied,
  buildOps,
  carryOver,
  carrySaved,
  conflicts,
  stepChanges,
  stepsToRewrite,
  type Base,
  type Choice,
  type Conflict,
} from "@/components/guide-editor/patch";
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
import { flattenOutline } from "@/components/viewer/guide/guideMath";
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
  const guideQuery = useGuideOutline(revisionId);
  const glbable = useMemo(() => (model ? glbFiles(model) : []), [model]);

  if (modelQuery.isLoading || guideQuery.isLoading || auth.isLoading) {
    return <Skeleton className="m-4 h-64" />;
  }
  const outline = guideQuery.data;
  const allowed =
    outline?.can_edit ?? (can(auth.data, "library:write") && isOwnerOrAdmin(auth.data, model?.created_by_user_id));
  // A failed refetch keeps the editor and its draft.
  if (!model || revisionId === undefined || outline === undefined || !allowed) {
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
      <Editor
        key={model.id}
        model={model}
        revision={revisionId}
        outline={outline}
        onRevision={(revision) => setHeld({ model: model.id, revision })}
      />
    </ViewerStateProvider>
  );
}

/** The guide the draft stands on, and the version it belongs to. */
type At = Base & { revision: number };
const baseOf = (revision: number, outline: GuideOutline | null): At => ({ revision, outline, draft: fromOutline(outline) });

/** Each draft is carried over once, so the same one stays the same. */
function memo(map: (draft: Draft) => Draft) {
  const done = new Map<Draft, Draft>();
  return (draft: Draft) => {
    let out = done.get(draft);
    if (!out) done.set(draft, (out = map(draft)));
    return out;
  };
}

const contentOf = ({ section: _section, version: _version, ...step }: GuideStepFull): GuideStep => step;

interface Clash {
  /** What differs, by conflict id. */
  rows: Record<string, DiffRow[]>;
  from: At;
  /** The version the save goes to. */
  to: number;
  theirs: GuideOutline | null;
  changed?: ReadonlySet<string>;
  list: Conflict[];
  choices: Record<string, Choice>;
}

/** Steps read before a save, in the server's largest batches. */
const STEPS_PER_REQUEST = 20;

type Tab = "steps" | "parts" | "notes";
type Pane = "list" | "actions" | "extras";

function Editor({
  model,
  revision,
  outline,
  onRevision,
}: {
  model: ModelDetail;
  revision: number;
  outline: GuideOutline | null;
  onRevision: (revision: number) => void;
}) {
  const { t } = useTranslation();
  useDocumentTitle(`${model.name} · ${t("guideEditor.chip")}`);
  const navigate = routeApi.useNavigate();
  const queryClient = useQueryClient();
  const { assembly, playback } = useViewerState();
  // The draft belongs to the version it was opened on, until a save finds a newer one.
  const [base, setBase] = useState(() => baseOf(revision, outline));
  const revisionId = base.revision;
  const [history, dispatch] = useReducer(historyReducer, base.draft, newHistory);
  const draft = history.present;
  const dirty = draft !== base.draft;
  const patch = usePatchGuide(revisionId);
  const [saving, setSaving] = useState(false);
  const [clash, setClash] = useState<Clash | null>(null);
  /** A new version without a guide, to be made from the draft. */
  const [unwritten, setUnwritten] = useState<number | null>(null);
  /** Files the draft names that the version lacks. */
  const [gone, setGone] = useState<Gone[] | null>(null);
  const saved = useAssembly(revisionId);
  const components = useMemo(() => saved.data?.components ?? [], [saved.data]);
  const files = useMemo(() => model.current_revision?.files ?? [], [model]);
  const edit = useCallback(
    (change: (draft: Draft) => Draft, merge?: string) => dispatch({ type: "edit", change, merge }),
    [],
  );
  const latest = useRef({ base, draft });
  useLayoutEffect(() => {
    latest.current = { base, draft };
  });

  /** The content of steps the draft never opened. */
  const readSteps = useCallback(async (from: At, ids: string[]) => {
    const out: GuideStepFull[] = [];
    for (let i = 0; i < ids.length; i += STEPS_PER_REQUEST) {
      const some = ids.slice(i, i + STEPS_PER_REQUEST).map(encodeURIComponent).join(",");
      const page = await api.get<GuideStepsPage>(`/revisions/${from.revision}/guide/steps?ids=${some}`);
      if (page.version !== from.outline?.version) throw new ApiError(412, "stale");
      out.push(...page.steps);
    }
    return out;
  }, []);
  const cachedStep = useCallback(
    (from: At, id: string) =>
      queryClient.getQueryData<GuideStepFull>(stepKey(from.revision, id, summaries(from.outline).get(id)?.version)),
    [queryClient],
  );
  const editStep = useCallback<EditorValue["editStep"]>(
    async (id, change) => {
      for (;;) {
        const { base: from, draft } = latest.current;
        let content: GuideStep | undefined = draft.steps[id];
        if (!content) {
          if (!summaries(from.outline).has(id)) return;
          const full = cachedStep(from, id) ?? (await readSteps(from, [id]))[0];
          if (latest.current.base !== from) continue;
          if (!full) return;
          content = contentOf(full);
        }
        const step = content;
        return edit((d) => change(d, d.steps[id] ?? step));
      }
    },
    [edit, cachedStep, readSteps],
  );

  const known = useMemo(() => summaries(base.outline), [base]);
  const view = useMemo(() => viewOf(draft, known), [draft, known]);
  const [placing, setPlacing] = useState<Placing | null>(null);
  /** The draft as it is shown: its bought items drawn as the catalogue has
   * them now, so a file that finishes converting appears by itself. */
  const items = useFreshItems(draft.items, outline);
  const shown = useMemo(() => (items === draft.items ? draft : { ...draft, items }), [draft, items]);
  const value: EditorValue = { model, revisionId, files, components, draft: shown, view, edit, editStep, placing, setPlacing };

  // Someone else's save replaces an untouched draft.
  if (!dirty && !saving && outline && outline.revision_id === revisionId && outline.version > (base.outline?.version ?? 0)) {
    const next = baseOf(revisionId, outline);
    setBase(next);
    dispatch({ type: "carry", map: memo((d) => carryOver(d, base, next)) });
  }
  /** The same version as the draft's, with its latest statuses and count. */
  const live = outline && outline.version === base.outline?.version ? outline : base.outline;

  // Live preview, across steps never opened: the movements, and the draft's.
  // Kept across versions, so the stage isn't emptied while pages load again.
  const motion = useGuideMotion(revisionId);
  const [moves, setMoves] = useState(() => ({ from: motion.actions, all: motion.actions }));
  if (moves.from !== motion.actions) setMoves({ from: motion.actions, all: new Map([...moves.all, ...motion.actions]) });
  // As text: only a change to what moves draws the preview again.
  const edits = JSON.stringify(
    Object.values(draft.steps).flatMap((s) => {
      const actions = s.actions.map(({ id, adds, moves, places, camera }) => ({
        id,
        adds,
        moves,
        places: places ?? [],
        camera,
      }));
      const was = known.get(s.id)?.actions;
      const same =
        was?.length === actions.length &&
        actions.every((a, i) => {
          const old = moves.all.get(a.id);
          return (
            a.id === was[i] &&
            old &&
            JSON.stringify([a.adds, a.moves, a.places, a.camera]) ===
              JSON.stringify([old.adds, old.moves, old.places ?? [], old.camera])
          );
        });
      return same ? [] : [[s.id, actions]];
    }),
  );
  const preview = useMemo(() => {
    const changed = new Map(JSON.parse(edits) as [string, Omit<GuideMotionAction, "step">[]][]);
    const all = new Map(moves.all);
    for (const [step, actions] of changed) for (const action of actions) all.set(action.id, { ...action, step });
    const sections = draft.sections.map((section) => ({
      id: section.id,
      title: section.title,
      steps: section.steps.flatMap((id) => {
        const actions = changed.get(id);
        if (!actions) return known.get(id) ?? [];
        return { id, title: "", version: 0, action_count: actions.length, actions: actions.map((a) => a.id), parts: [], hardware: [], photos: [], components: {} };
      }),
    }));
    return flattenOutline({ sections }, all);
  }, [draft.sections, edits, known, moves.all]);
  useEffect(() => playback.setDraft(preview, items), [playback, preview, items]);
  useEffect(() => playback.setRetry(motion.retry), [playback, motion.retry]);

  const [tab, setTab] = useState<Tab>("steps");
  const [pane, setPane] = useState<Pane>("actions");
  const [focus, setFocus] = useState<string | null>(null);
  const [stepId, setStepId] = useState<string | null>(() => view.steps[0]?.id ?? null);
  const [openId, setOpenId] = useState<string | null>(null);
  const numbers = useMemo(() => new Map(view.steps.map((s, i) => [s.id, i + 1])), [view]);
  const current = view.byId.get(stepId ?? "") ?? view.steps[0];
  const at = current ? numbers.get(current.id)! - 1 : -1;
  const shownId = openId && current?.actions.includes(openId) ? openId : current?.actions[0];
  // Placing belongs to the open action.
  if (placing && placing.actionId !== shownId) setPlacing(null);

  // The step being looked at and its neighbours.
  const around = [at, at + 1, at - 1]
    .flatMap((i) => view.steps[i]?.id ?? [])
    // Also when the draft holds it: the request stays put at its first edit.
    .filter((id) => known.has(id))
    .join();
  const wanted = useMemo(() => (around ? around.split(",") : []), [around]);
  const loaded = useGuideSteps(revisionId, wanted);
  const content = current && (draft.steps[current.id] ?? loaded.steps.get(current.id));
  const step = useMemo(() => content && liveStep(draft, content), [draft, content]);

  const selectStep = useCallback((id: string | null, actionId?: string) => {
    setStepId(id);
    setOpenId(actionId ?? null);
  }, []);

  const pickStep = useCallback(
    (id: string) => {
      selectStep(id);
      setPane("actions");
    },
    [selectStep],
  );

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
    if (actionId && current?.actions.includes(actionId)) setOpenId(actionId);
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

  const counts = useMemo(() => countWarnings(draft, view, components), [draft, view, components]);
  const savedCounts = useMemo(
    () => countWarnings(base.draft, viewOf(base.draft, known), components),
    [base, known, components],
  );
  const problems = draftProblems(draft);
  // The server's warnings are read once the list is opened.
  const [checking, setChecking] = useState(false);
  const pages = useGuideWarnings(revisionId, checking && base.outline !== null);
  const listed = useMemo(() => {
    const has = { part: new Set(draft.parts.map((p) => p.id)), item: new Set(draft.items.map((i) => i.id)) };
    return (pages.data?.pages.flatMap((p) => p.warnings) ?? []).filter(
      (w) =>
        w.code !== "part_count" &&
        w.code !== "item_count" &&
        !(w.code === "file_changed" && draft.accept_changed) &&
        (!w.where.part || has.part.has(w.where.part)) &&
        (!w.where.item || has.item.has(w.where.item)) &&
        (!w.where.step || view.byId.has(w.where.step)),
    );
  }, [pages.data, draft, view]);
  // Until every page is in, the outline's total less what was counted from it.
  const total = live?.warning_count;
  const others =
    pages.data && !pages.hasNextPage
      ? listed.length
      : Math.max(listed.length, total == null ? 0 : total - savedCounts.length);
  const toCheck = counts.length + problems.length + others;

  const warnedSteps = useMemo(() => {
    const items = new Set(counts.map((w) => w.where.item));
    const parts = new Set(counts.map((w) => w.where.part));
    const out = new Set<string>(listed.flatMap((w) => w.where.step ?? []));
    for (const s of view.steps)
      if (s.hardware.some((u) => items.has(u.item)) || s.parts.some((u) => parts.has(u.part))) out.add(s.id);
    return out;
  }, [counts, listed, view]);
  // As text, so that the list is only drawn again when a mark changes.
  const troubled = problems.flatMap((p) => p.where.step ?? []).join();
  const warned = useMemo(
    () => (troubled ? new Set([...warnedSteps, ...troubled.split(",")]) : warnedSteps),
    [warnedSteps, troubled],
  );

  function jump(where: Where) {
    setFocus(where.part ?? where.item ?? where.tool ?? null);
    if (where.part || where.item || where.tool) return setTab("parts");
    if (where.note) return setTab("notes");
    setTab("steps");
    const id = where.step ?? draft.sections.find((s) => s.id === where.section)?.steps[0];
    if (id) selectStep(id, where.action);
    setPane(where.action ? "actions" : where.step ? "extras" : "list");
  }

  function adopt(next: At, map: (draft: Draft) => Draft) {
    queryClient.setQueryData(outlineKey(next.revision), next.outline);
    setBase(next);
    dispatch({ type: "carry", map });
    if (next.revision !== revision) onRevision(next.revision);
  }

  async function write(from: At, sent: Draft) {
    const now = queryClient.getQueryData(modelQueryOptions(model.slug).queryKey) ?? model;
    if (now.current_revision?.id === from.revision) {
      const lacking = goneFiles(from.outline, sent, now.current_revision.files);
      if (lacking.length) return setGone(lacking);
    }
    const old = summaries(from.outline);
    const cached = (id: string) => cachedStep(from, id);
    const rewrite = stepsToRewrite(from.draft, sent, from.outline);
    // What the save replaces or deletes, so that it can still be undone.
    const replaced = [
      ...new Set([
        ...Object.keys(sent.steps).filter((id) => old.has(id)),
        ...rewrite,
        ...stepChanges(from.draft.sections, sent.sections).deleted,
      ]),
    ];
    const read = await readSteps(from, replaced.filter((id) => !cached(id)));
    const before = new Map([...replaced.flatMap((id) => cached(id) ?? []), ...read].map((s) => [s.id, contentOf(s)]));
    const others = rewrite.map((id) => before.get(id)!);
    const built = buildOps(from.draft, sent, others);
    const operations = from.over ? [{ op: "clear" } as const, ...built] : built;
    if (!operations.length) return adopt(from, (d) => (d === sent ? from.draft : d));
    const out = await patch.mutateAsync({
      patch: { operations, accept_changed: sent.accept_changed },
      version: from.over ?? from.outline?.version ?? emptiedGuideVersion(from.revision) ?? 0,
      revision: from.revision,
    });
    const next = baseOf(from.revision, applied(from.outline, sent, out, true));
    // What was written is what the server holds: nothing to read again.
    const written = new Map<string, GuideStep>();
    for (const { id, section, version } of out.steps) {
      const step = sent.steps[id] ?? others.find((s) => s.id === id);
      const moved = step ? undefined : cached(id);
      const content = step ? stepIn(sent, step) : moved && contentOf(moved);
      if (!content) continue;
      written.set(id, content);
      queryClient.setQueryData(stepKey(from.revision, id, version), { ...content, section, version });
    }
    setMoves((m) => {
      const all = new Map(m.all);
      for (const step of Object.values(sent.steps))
        for (const { id, adds, moves, places, camera } of step.actions)
          all.set(id, { id, step: step.id, adds, moves, places, camera });
      return { from: m.from, all };
    });
    // Also carries over anything done while the request was out.
    adopt(next, memo((d) => carrySaved(d, sent, next.draft, before, written)));
    toast.success(t("guideEditor.saved"));
  }

  /** Both versions of everything to choose between. */
  async function conflictRows(from: At, sent: Draft, theirs: GuideOutline | null, to: number, list: Conflict[]) {
    const next = baseOf(to, theirs);
    if (!from.outline && theirs) {
      const sides = (d: Draft, title: (id: string) => string) => ({
        sections: d.sections.map((s) => s.title),
        steps: d.sections.flatMap((s) => s.steps.map(title)),
        parts: d.parts.map((p) => p.name),
        items: d.items.map(itemName),
        tools: d.tools.map((x) => x.name),
        notes: d.notes.map((n) => n.title),
      });
      const titles = summaries(theirs);
      const mine = sides(sent, (id) => sent.steps[id]?.title ?? "");
      return { "": guideRows(mine, sides(next.draft, (id) => titles.get(id)?.title ?? ""), t) };
    }
    const entry = (id: string) => {
      const [key, own] = id.split("\n") as [ListKey | "sections", string];
      const find = (d: Draft) => (d[key] as { id: string }[]).find((x) => x.id === own);
      const bare = (x: ReturnType<typeof find>) =>
        key === "sections" && x ? { id: own, title: (x as DraftSection).title } : x;
      const rows = entryRows(bare(find(from.draft))!, bare(find(sent)), bare(find(next.draft)), t);
      // Their new steps in a section deleted here.
      const added = key === "sections" && !find(sent) ? (find(next.draft) as DraftSection | undefined)?.steps : undefined;
      const old = summaries(from.outline);
      const titles = summaries(theirs);
      const steps = added?.filter((x) => !old.has(x)).map((x) => titles.get(x)?.title ?? "");
      if (steps?.length)
        rows.push({ key: "steps", label: t("guidePage.steps"), mine: t("guideEditor.diff.deleted"), theirs: steps.join("\n") });
      return rows;
    };
    const changed = list.filter((c) => c.theirs === "edited" && !c.id.includes("\n")).map((c) => c.id);
    const read = new Map((await readSteps(next, changed)).map((s) => [s.id, contentOf(s)]));
    const namesOf = (d: Draft): Names => ({
      part: (id) => d.parts.find((p) => p.id === id)?.name ?? id,
      item: (id) => {
        const item = d.items.find((i) => i.id === id);
        return item ? itemLabel(item) : id;
      },
      component: (id) => components.find((c) => c.id === id)?.name ?? id,
    });
    const names = { mine: namesOf(sent), theirs: namesOf(next.draft) };
    return Object.fromEntries(
      list.map((c) => {
        if (c.id.includes("\n")) return [c.id, entry(c.id)];
        const mine = c.mine === "deleted" ? null : stepIn(sent, sent.steps[c.id]);
        const base = cachedStep(from, c.id);
        return [c.id, stepRows(mine, read.get(c.id) ?? null, base && contentOf(base), names, t)];
      }),
    );
  }

  async function submit(start: At = latest.current.base, sending = latest.current.draft) {
    const bad = draftProblems(sending)[0];
    if (bad) {
      toast.error(t(`guideEditor.problem.${bad.code}`));
      jump(bad.where);
      return;
    }
    setSaving(true);
    let from = start;
    let sent = sending;
    try {
      for (let tries = 0; ; tries++) {
        try {
          return await write(from, sent);
        } catch (error) {
          // A newer model version was uploaded: the draft goes onto its guide.
          if (error instanceof ApiError && error.code === "not_current") return await toCurrent(from, error);
          if (!(error instanceof ApiError && error.status === 412) || tries >= 2) throw error;
          const theirs = await fetchGuideOutline(from.revision);
          // With what was typed meanwhile.
          sent = latest.current.draft;
          const list = conflicts(from.outline, sent, theirs);
          if (list.length) return await ask({ from, to: from.revision, theirs }, sent, list);
          // Nothing of mine changed there: theirs is taken and mine saved again.
          const next = baseOf(from.revision, theirs);
          const before = from;
          const map = memo((d) => carryOver(d, before, next));
          sent = map(sent);
          from = next;
          adopt(from, map);
        }
      }
    } catch (error) {
      failed(error);
    } finally {
      setSaving(false);
    }
  }

  const failed = (error: unknown) =>
    void toast.error(error instanceof ApiError ? error.detail : t("guideEditor.saveFailed"));

  async function ask(
    at: Pick<Clash, "from" | "to" | "theirs" | "changed">,
    sent: Draft,
    list: Conflict[],
    choices: Clash["choices"] = {},
  ) {
    setClash({ ...at, list, choices, rows: await conflictRows(at.from, sent, at.theirs, at.to, list) });
  }

  /** Of the steps mine touches, those whose content differs in `theirs`, a
   * guide of another version. Every other counts as changed. */
  async function changedSteps(from: At, sent: Draft, next: At) {
    const was = summaries(from.outline);
    const now = summaries(next.outline);
    const changed = new Set(was.keys());
    const { deleted } = stepChanges(from.draft.sections, sent.sections);
    const touched = [...Object.keys(sent.steps), ...deleted].filter((id) => was.has(id) && now.has(id));
    const unread = touched.filter((id) => !cachedStep(from, id));
    // The old version's guide may itself have moved on: then nothing to compare.
    const old = await readSteps(from, unread).catch(() => []);
    const before = new Map(old.map((s) => [s.id, s]));
    for (const theirs of await readSteps(next, touched)) {
      const mine = before.get(theirs.id) ?? cachedStep(from, theirs.id);
      if (mine && JSON.stringify(contentOf(mine)) === JSON.stringify(contentOf(theirs))) changed.delete(theirs.id);
    }
    return changed;
  }

  async function currentVersion() {
    const fresh = await queryClient.fetchQuery({ ...modelQueryOptions(model.slug), staleTime: 0 });
    return fresh.current_revision?.id;
  }

  async function toCurrent(from: At, refused: ApiError): Promise<void> {
    const to = await currentVersion();
    if (to === undefined || to === from.revision) throw refused;
    const theirs = await fetchGuideOutline(to);
    if (!theirs) return setUnwritten(to);
    const sent = latest.current.draft;
    const next = baseOf(to, theirs);
    const changed = from.outline ? await changedSteps(from, sent, next) : undefined;
    const list = conflicts(from.outline, sent, theirs, changed);
    if (list.length) return ask({ from, to, theirs, changed }, sent, list);
    const map = memo((d) => carryOver(d, from, next, {}, changed));
    const carried = map(latest.current.draft);
    adopt(next, map);
    toast.message(t("guideEditor.movedVersion"));
    await write(next, carried);
  }

  /** The new version's guide, written from the whole draft. */
  async function create(to: number) {
    setUnwritten(null);
    setSaving(true);
    try {
      const { base: from, draft: sent } = latest.current;
      const drafts = [sent, ...history.past, ...history.future];
      const ids = [...new Set(drafts.flatMap((d) => d.sections.flatMap((s) => s.steps.filter((id) => !d.steps[id]))))];
      const content = new Map<string, GuideStep>(ids.flatMap((id) => {
        const full = cachedStep(from, id);
        return full ? [[id, contentOf(full)] as const] : [];
      }));
      // As the old version has them now.
      const unread = ids.filter((id) => !content.has(id) && summaries(from.outline).has(id));
      for (let i = 0; i < unread.length; i += STEPS_PER_REQUEST) {
        const some = unread.slice(i, i + STEPS_PER_REQUEST).map(encodeURIComponent).join(",");
        const page = await api.get<GuideStepsPage>(`/revisions/${from.revision}/guide/steps?ids=${some}`);
        for (const step of page.steps) content.set(step.id, contentOf(step));
      }
      if (sent.sections.some((s) => s.steps.some((id) => !sent.steps[id] && !content.has(id)))) {
        throw new ApiError(412, t("guideEditor.saveFailed"));
      }
      /** A draft that holds every step it lists. */
      const map = memo((d) => {
        const steps: Draft["steps"] = {};
        const sections = d.sections.map((section) => ({
          ...section,
          steps: section.steps.filter((id) => {
            const step = d.steps[id] ?? content.get(id);
            if (step) steps[id] = step;
            return !!step;
          }),
        }));
        return { ...d, sections, steps, reserved: new Set<string>(), accept_changed: undefined };
      });
      const next: At = { revision: to, outline: null, draft: EMPTY_DRAFT };
      const full = map(latest.current.draft);
      adopt(next, map);
      await write(next, full);
    } catch (error) {
      failed(error);
    } finally {
      setSaving(false);
    }
  }

  function saveWithout(lacking: Gone[]) {
    const map = (d: Draft) => withoutGone(d, lacking);
    const carried = map(latest.current.draft);
    edit(map);
    void submit(latest.current.base, carried);
  }

  async function resolve(clash: Clash) {
    const { from, to, theirs, changed, choices } = clash;
    setClash(null);
    const current = latest.current.draft;
    const next = baseOf(to, theirs);
    // Two first guides: mine in place of theirs, or theirs as it is.
    if (!from.outline && theirs) {
      if (choices[""] === "mine")
        return void submit({ revision: to, outline: null, draft: from.draft, over: theirs.version }, current);
      return adopt(next, () => next.draft);
    }
    // Something added since the question: ask that too.
    const list = conflicts(from.outline, current, theirs, changed);
    if (list.some((c) => !choices[c.id])) return void ask(clash, current, list, choices).catch(failed);
    const map = memo((d) => carryOver(d, from, next, choices, changed));
    const carried = map(current);
    adopt(next, map);
    void submit(next, carried);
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
    const first = current?.actions[0];
    setTab("steps");
    if (!first) return;
    setOpenId(first);
    playback.show(first);
  }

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
              <Button type="button" variant="outline" aria-label={t("guideEditor.preview")} disabled={!current?.actions.length || !assembly} onClick={previewStep}>
                <PlayIcon />
                <span className="max-sm:hidden">{t("guideEditor.preview")}</span>
              </Button>
              <Button type="button" variant="ghost" onClick={() => void navigate({ to: "/models/$slug", params: { slug: model.slug } })}>
                {t("saveBar.discard")}
              </Button>
              <Button type="button" disabled={saving || !dirty} onClick={() => void submit()}>
                {saving && <Loader2Icon className="animate-spin" />}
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
              open={checking}
              onOpenChange={setChecking}
              count={toCheck}
              counts={counts}
              problems={problems}
              listed={listed}
              loading={pages.isFetching}
              failed={pages.isError}
              more={pages.hasNextPage ? () => void pages.fetchNextPage() : null}
              onJump={jump}
              onFix={(w) => edit((d) => applyCount(d, w))}
              onAccept={() => edit((d) => ({ ...d, accept_changed: true }))}
              stepNumber={(id) => numbers.get(id) ?? 0}
            />
          </div>
        </header>

        <TabsContent value="steps" forceMount className="min-h-0 data-[state=inactive]:hidden">
          <div className="flex h-full min-h-0 flex-col lg:grid lg:grid-cols-[220px_minmax(0,1fr)_340px] lg:grid-rows-[minmax(0,1fr)_minmax(0,310px)] xl:grid-cols-[260px_minmax(0,1fr)_400px]">
            <div className="h-[40svh] min-h-72 shrink-0 lg:col-start-2 lg:row-start-1 lg:h-auto lg:min-h-0">
              {tab === "steps" && <EditorStage step={step} onDrag={setOpenId} />}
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
                stepId={current?.id ?? null}
                warned={warned}
                onSelect={pickStep}
              />
            </nav>
            <div className={cn("@container min-h-0 overflow-y-auto border-border max-lg:flex-1 lg:col-start-2 lg:row-start-2 lg:border-t", pane !== "extras" && "max-lg:hidden")}>
              {step ? (
                <StepExtras key={step.id} step={step} />
              ) : loaded.isError ? (
                <div className="flex items-center gap-3 p-4 text-muted-foreground">
                  {t("guidePage.loadError")}
                  <Button type="button" variant="outline" onClick={loaded.retry}>
                    {t("common.retry")}
                  </Button>
                </div>
              ) : (
                current && <Skeleton className="m-4 h-32" />
              )}
            </div>
            <div className={cn("min-h-0 overflow-y-auto border-border max-lg:flex-1 lg:col-start-3 lg:row-span-2 lg:row-start-1 lg:border-l", pane !== "actions" && "max-lg:hidden")}>
              {current ? (
                <Inspector
                  key={current.id}
                  id={current.id}
                  step={step}
                  number={at + 1}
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
          <PartsTab warnings={counts} focus={focus} />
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
      {clash && (
        <ConflictDialog
          clash={clash}
          onChoose={(id, choice) => setClash({ ...clash, choices: { ...clash.choices, [id]: choice } })}
          onClose={() => setClash(null)}
          onSave={() => void resolve(clash)}
        />
      )}
      <ConfirmDialog
        open={unwritten !== null}
        onOpenChange={(o) => !o && setUnwritten(null)}
        title={t("guideEditor.noGuideTitle")}
        description={t("guideEditor.noGuideBody")}
        confirmLabel={t("guideEditor.createIt")}
        cancelLabel={t("formDialog.keepEditing")}
        onConfirm={() => void create(unwritten!)}
      />
      <ConfirmDialog
        open={gone !== null}
        onOpenChange={(o) => !o && setGone(null)}
        title={t("guideEditor.goneTitle")}
        description={t("guideEditor.goneBody", { list: (gone ?? []).map((g) => `${g.name} (${g.path})`).join(", ") })}
        confirmLabel={t("guideEditor.saveWithout")}
        cancelLabel={t("formDialog.keepEditing")}
        onConfirm={() => saveWithout(gone!)}
      />
    </EditorContext.Provider>
  );
}

/** Label, mine, theirs: the lines and the buttons share the columns. */
const SIDES = "grid grid-cols-[4.75rem_minmax(0,1fr)_minmax(0,1fr)] gap-x-2";

function ConflictDialog({
  clash,
  onChoose,
  onClose,
  onSave,
}: {
  clash: Clash;
  onChoose: (id: string, choice: Choice) => void;
  onClose: () => void;
  onSave: () => void;
}) {
  const { t } = useTranslation();
  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="sm:max-w-xl">
        <DialogHeader>
          <DialogTitle>{t("guideEditor.conflictTitle")}</DialogTitle>
          <DialogDescription>{t("guideEditor.conflictBody")}</DialogDescription>
        </DialogHeader>
        <ul className="max-h-[55svh] min-w-0 divide-y divide-border overflow-y-auto">
          {clash.list.map((c) => {
            const what = c.theirs === "deleted" ? "theyDeleted" : c.mine === "deleted" ? "youDeleted" : "theyChanged";
            const mine = c.theirs === "deleted" ? "addBack" : c.mine === "deleted" ? "deleteIt" : "keepMine";
            const theirs = c.theirs === "deleted" ? "leaveDeleted" : "takeTheirs";
            const rows = clash.rows[c.id] ?? [];
            const name = c.title || t(c.id ? "guideEditor.untitled" : "guideEditor.wholeGuide");
            return (
              <li key={c.id} aria-label={name} className="space-y-2 py-2.5">
                <p className="break-words">
                  {name}
                  <span className="block text-xs text-muted-foreground">{t(`guideEditor.conflict.${what}`)}</span>
                </p>
                <div className="space-y-1.5 text-xs">
                  <div className={cn(SIDES, "font-medium text-muted-foreground")}>
                    <span />
                    <span>{t("guideEditor.diff.mine")}</span>
                    <span>{t("guideEditor.diff.theirs")}</span>
                  </div>
                  {rows.map((row) => (
                    <div key={row.key} className={SIDES}>
                      <span className="break-words text-muted-foreground">{row.label}</span>
                      <Side value={row.mine} label={`${row.label}, ${t("guideEditor.diff.mine")}`} />
                      <Side value={row.theirs} label={`${row.label}, ${t("guideEditor.diff.theirs")}`} />
                    </div>
                  ))}
                  {!rows.length && <p className="text-muted-foreground">{t("guideEditor.diff.same")}</p>}
                </div>
                <div className={SIDES}>
                  <span />
                  {(
                    [
                      ["mine", mine],
                      ["theirs", theirs],
                    ] as const
                  ).map(([choice, label]) => (
                    <Button
                      key={choice}
                      type="button"
                      className="min-w-0 px-1"
                      variant={clash.choices[c.id] === choice ? "default" : "outline"}
                      aria-pressed={clash.choices[c.id] === choice}
                      onClick={() => onChoose(c.id, choice)}
                    >
                      {t(`guideEditor.conflict.${label}`)}
                    </Button>
                  ))}
                </div>
              </li>
            );
          })}
        </ul>
        <DialogFooter>
          <Button type="button" variant="ghost" onClick={onClose}>
            {t("formDialog.keepEditing")}
          </Button>
          <Button type="button" disabled={clash.list.some((c) => !clash.choices[c.id])} onClick={onSave}>
            {t("common.save")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

/** One side of a line; a long one is cut and opens. */
function Side({ value, label }: { value: string; label: string }) {
  if (value.length <= 24 && !value.includes("\n")) return <span className="min-w-0 break-words">{value}</span>;
  return (
    <Popover>
      <PopoverTrigger asChild>
        <button
          type="button"
          aria-label={label}
          className="min-w-0 cursor-pointer rounded-sm text-left underline decoration-dotted underline-offset-2 outline-none focus-visible:ring-2 focus-visible:ring-ring/50"
        >
          <span className="line-clamp-2 break-words whitespace-pre-line">{value}</span>
        </button>
      </PopoverTrigger>
      <PopoverContent collisionPadding={8} className="max-h-[50svh] max-w-[calc(100vw-1rem)] overflow-y-auto break-words whitespace-pre-wrap">
        {value}
      </PopoverContent>
    </Popover>
  );
}

function ToCheck({
  open,
  onOpenChange,
  count,
  counts,
  problems,
  listed,
  loading,
  failed,
  more,
  stepNumber,
  onJump,
  onFix,
  onAccept,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  count: number;
  counts: Count[];
  problems: ReturnType<typeof draftProblems>;
  listed: GuideWarning[];
  loading: boolean;
  failed: boolean;
  more: (() => void) | null;
  stepNumber: (id: string) => number;
  onJump: (where: Where) => void;
  onFix: (warning: Count) => void;
  onAccept: () => void;
}) {
  const { t } = useTranslation();
  const go = (where: Where) => {
    onOpenChange(false);
    onJump(where);
  };
  const rows = [
    ...problems.map((p) => ({ where: p.where, text: t(`guideEditor.problem.${p.code}`), fix: null as Count | null, accept: false })),
    ...counts.map((w) => ({
      where: w.where,
      text: t(`guideEditor.warning.${w.code}`, { name: w.name, listed: w.listed, used: w.used }),
      fix: w,
      accept: false,
    })),
    ...listed.map((w) => ({
      where: Object.fromEntries(Object.entries(w.where).filter(([, id]) => id)) as Where,
      text: w.message,
      fix: null,
      accept: w.code === "file_changed",
    })),
  ];
  return (
    <Popover open={open} onOpenChange={onOpenChange}>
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
            {row.fix && row.fix.used > 0 && (
              <Button type="button" variant="outline" size="xs" onClick={() => onFix(row.fix!)}>
                {t("guideEditor.use", { n: row.fix.used })}
              </Button>
            )}
            {row.accept && (
              <Button type="button" variant="outline" size="xs" onClick={onAccept}>
                {t("guideEditor.accept")}
              </Button>
            )}
          </div>
        ))}
        {loading && <Loader2Icon className="m-2 size-4 animate-spin self-center text-muted-foreground" />}
        {failed && <p className="p-2 text-muted-foreground">{t("guidePage.loadError")}</p>}
        {more && !loading && (
          <Button type="button" variant="ghost" onClick={more}>
            {t("guideEditor.more")}
          </Button>
        )}
      </PopoverContent>
    </Popover>
  );
}
