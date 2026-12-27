/**
 * Create/edit page for a slicer pipeline: a recipe plus ordered steps.
 * Pre-steps (orient, arrange) override the recipe's slice options; the final
 * step is either nothing (keep the sliced file), a rename of it, or queueing
 * the print (rename and queue are exclusive -- the queue names its own slice).
 */
import { useEffect, useMemo, useState, type FormEvent, type ReactNode } from "react";
import { useTranslation } from "react-i18next";

import { ApiError } from "@/api/client";
import { useSavePipeline, type PipelineStep, type SlicerPipeline } from "@/api/pipelines";
import { usePrinters } from "@/api/printers";
import { useRecipes } from "@/api/slicing";
import { useOnOpen } from "@/hooks/useOnOpen";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { useAuth } from "@/api/auth";
import { canEditItem, mayJumpQueue, readOnlyText } from "@/lib/permissions";
import { EditorGrid, EditorPage } from "@/components/ui/editor-page";
import { Input } from "@/components/ui/input";
import { SettingsCard } from "@/components/ui/settings-card";
import { SettingsRow } from "@/components/ui/settings-row";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";

type Final = "none" | "rename" | "queue";
type Fields = ReturnType<typeof fieldsFor>;

const DEFAULT_TEMPLATE = "{name} - {recipe} p{plate}";

function fieldsFor(p: SlicerPipeline | undefined) {
  const steps = p?.steps ?? [];
  const rename = steps.find((s) => s.kind === "rename");
  const queue = steps.find((s) => s.kind === "queue");
  return {
    name: p?.name ?? "",
    description: p?.description ?? "",
    recipeId: p?.recipe_id ?? null,
    plate: p?.plate != null ? String(p.plate) : "",
    orient: steps.some((s) => s.kind === "orient"),
    arrange: steps.some((s) => s.kind === "arrange"),
    final: (queue ? "queue" : rename ? "rename" : "none") as Final,
    template: rename?.kind === "rename" ? rename.template : DEFAULT_TEMPLATE,
    printerId: queue?.kind === "queue" ? queue.printer_id : null,
    copies: queue?.kind === "queue" ? String(queue.copies) : "1",
    front: queue?.kind === "queue" ? queue.front : false,
    manualStart: queue?.kind === "queue" ? queue.manual_start : false,
  };
}

export function PipelineForm({
  open,
  onOpenChange,
  pipeline,
  copy = false,
  onCopy,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  pipeline?: SlicerPipeline;
  /** `pipeline` only seeds a new one. */
  copy?: boolean;
  /** Shows "Make a copy" on a pipeline the user can't change. */
  onCopy?: () => void;
}) {
  const recipes = useRecipes();
  const printers = usePrinters();
  const { t } = useTranslation();
  const save = useSavePipeline();
  const { data: me } = useAuth();
  const seed = () => {
    const f = fieldsFor(pipeline);
    return copy ? { ...f, name: t("ownership.copyName", { name: f.name }) } : f;
  };
  const [f, setF] = useState(seed);
  const [baseline, setBaseline] = useState(() => JSON.stringify(seed()));

  useOnOpen(open, () => {
    setF(seed());
    setBaseline(JSON.stringify(seed()));
  });
  useEffect(() => {
    if (open) {
      save.reset();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- reset only when (re)opened
  }, [open]);

  const isEdit = pipeline != null && !copy;
  const readOnly = isEdit && !canEditItem(pipeline);
  const dirty = JSON.stringify(f) !== baseline;
  const plateN = f.plate.trim() === "" ? null : Number(f.plate);
  const plateValid = plateN === null || (Number.isInteger(plateN) && plateN >= 1);
  const copiesN = Number(f.copies);
  const copiesValid = Number.isInteger(copiesN) && copiesN >= 1 && copiesN <= 50;
  const templateValid = f.template.trim() !== "" && !/[\\/]/.test(f.template);
  const valid =
    f.name.trim() !== "" &&
    f.recipeId != null &&
    plateValid &&
    (f.final !== "rename" || templateValid) &&
    (f.final !== "queue" || copiesValid);

  function submit(e: FormEvent) {
    e.preventDefault();
    if (!valid || f.recipeId == null) return;
    const steps: PipelineStep[] = [];
    if (f.orient) steps.push({ kind: "orient" });
    if (f.arrange) steps.push({ kind: "arrange" });
    if (f.final === "rename") steps.push({ kind: "rename", template: f.template.trim() });
    if (f.final === "queue")
      steps.push({
        kind: "queue",
        printer_id: f.printerId,
        copies: copiesN,
        front: f.front,
        manual_start: f.manualStart,
      });
    save.mutate(
      {
        id: copy ? undefined : pipeline?.id,
        payload: {
          name: f.name.trim(),
          description: f.description.trim() || null,
          recipe_id: f.recipeId,
          plate: plateN,
          steps,
        },
      },
      { onSuccess: () => onOpenChange(false) },
    );
  }

  const base = useMemo(() => JSON.parse(baseline) as Fields, [baseline]);
  const recipeName = (id: number | null) =>
    id == null ? "-" : ((Array.isArray(recipes.data) ? recipes.data : []).find((r) => r.id === id)?.name ?? `#${id}`);
  const printerName = (id: number | null) =>
    id == null ? t("pipelineForm.anyPrinter") : ((printers.data ?? []).find((p) => p.id === id)?.name ?? `#${id}`);
  const finalName = (v: Final) => t(`pipelineForm.${v === "none" ? "keep" : v}`);
  const yesNo = (v: boolean) => (v ? t("editorPage.on") : t("editorPage.off"));
  /** Changed / was / reset props for a row (edit mode only: a new pipeline has nothing to revert to). */
  function track<K extends keyof Fields>(key: K, fmt: (v: Fields[K]) => ReactNode) {
    return {
      changed: isEdit && JSON.stringify(f[key]) !== JSON.stringify(base[key]),
      was: fmt(base[key]),
      resetLabel: t("editorPage.reset"),
      onReset: () => setF((cur) => ({ ...cur, [key]: base[key] })),
    };
  }
  const queueOn = f.final === "queue";

  return (
    <EditorPage
      open={open}
      onOpenChange={onOpenChange}
      title={isEdit ? pipeline.name : t("pipelineForm.new")}
      chip={t("pipelineForm.chip")}
      meta={readOnly ? readOnlyText(t, pipeline.created_by_username) : t("pipelineForm.desc")}
      readOnly={readOnly}
      actions={
        readOnly && onCopy ? (
          <Button type="button" size="sm" onClick={onCopy}>
            {t("ownership.makeCopy")}
          </Button>
        ) : null
      }
      dirty={dirty}
      busy={save.isPending}
      saveLabel={save.isPending ? t("pipelineForm.saving") : isEdit ? t("pipelineForm.saveChanges") : t("pipelineForm.create")}
      saveDisabled={!valid}
      onSubmit={submit}
      error={save.isError ? (save.error instanceof ApiError ? save.error.detail : t("pipelineForm.saveFailed")) : null}
    >
      <EditorGrid>
        <SettingsCard title={t("pipelineForm.cardPipeline")} className="h-full">
          <SettingsRow label={t("pipelineForm.name")} width="full" {...track("name", (v) => v || "-")}>
            {(id) => <Input id={id} value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} />}
          </SettingsRow>
          <SettingsRow label={t("pipelineForm.description")} width="full" {...track("description", (v) => v || "-")}>
            {(id) => <Input id={id} value={f.description} onChange={(e) => setF({ ...f, description: e.target.value })} />}
          </SettingsRow>
          <SettingsRow label={t("pipelineForm.sliceWith")} width="full" {...track("recipeId", recipeName)}>
            {(id) => (
              <Select
                aria-label={t("pipelineForm.recipe")}
                value={f.recipeId != null ? String(f.recipeId) : ""}
                onValueChange={(v) => setF({ ...f, recipeId: Number(v) })}
              >
                <SelectTrigger id={id} aria-label={t("pipelineForm.recipe")} className="w-full">
                  <SelectValue placeholder={t("pipelineForm.chooseRecipe")} />
                </SelectTrigger>
                <SelectContent>
                  {(Array.isArray(recipes.data) ? recipes.data : []).map((r) => (
                    <SelectItem key={r.id} value={String(r.id)}>
                      {r.name}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            )}
          </SettingsRow>
          <SettingsRow label={t("pipelineForm.plate")} {...track("plate", (v) => v || t("pipelineForm.first"))}>
            {(id) => (
              <Input
                id={id}
                type="number"
                min={1}
                placeholder={t("pipelineForm.first")}
                value={f.plate}
                onChange={(e) => setF({ ...f, plate: e.target.value })}
                aria-invalid={!plateValid}
              />
            )}
          </SettingsRow>
        </SettingsCard>

        <SettingsCard title={t("pipelineForm.cardBefore")} className="h-full">
          <SettingsRow label={t("pipelineForm.orient")} {...track("orient", yesNo)}>
            {(id) => <Checkbox id={id} checked={f.orient} onCheckedChange={(c) => setF({ ...f, orient: c === true })} />}
          </SettingsRow>
          <SettingsRow label={t("pipelineForm.arrange")} {...track("arrange", yesNo)}>
            {(id) => <Checkbox id={id} checked={f.arrange} onCheckedChange={(c) => setF({ ...f, arrange: c === true })} />}
          </SettingsRow>
        </SettingsCard>

        <SettingsCard title={t("pipelineForm.cardAfter")} className="h-full">
          <SettingsRow label={t("pipelineForm.after")} width="full" {...track("final", finalName)}>
            {(id) => (
              <Select aria-label={t("pipelineForm.after")} value={f.final} onValueChange={(v) => setF({ ...f, final: v as Final })}>
                <SelectTrigger id={id} aria-label={t("pipelineForm.after")} className="w-full">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="none">{t("pipelineForm.keep")}</SelectItem>
                  <SelectItem value="rename">{t("pipelineForm.rename")}</SelectItem>
                  <SelectItem value="queue">{t("pipelineForm.queue")}</SelectItem>
                </SelectContent>
              </Select>
            )}
          </SettingsRow>
          {f.final === "rename" ? (
            <>
              <SettingsRow label={t("pipelineForm.template")} width="full" {...track("template", (v) => v)}>
                {(id) => (
                  <Input id={id} value={f.template} onChange={(e) => setF({ ...f, template: e.target.value })} aria-invalid={!templateValid} />
                )}
              </SettingsRow>
              <p className="col-span-2 pb-2 text-xs text-muted-foreground">{t("pipelineForm.placeholders")}</p>
            </>
          ) : null}
        </SettingsCard>

        <SettingsCard title={t("pipelineForm.cardQueue")} className="h-full">
          {queueOn ? (
            <>
              <SettingsRow label={t("pipelineForm.printer")} width="full" {...track("printerId", printerName)}>
                {(id) => (
                  <Select
                    aria-label={t("pipelineForm.printer")}
                    value={f.printerId != null ? String(f.printerId) : "any"}
                    onValueChange={(v) => setF({ ...f, printerId: v === "any" ? null : Number(v) })}
                  >
                    <SelectTrigger id={id} aria-label={t("pipelineForm.printer")} className="w-full">
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value="any">{t("pipelineForm.anyPrinter")}</SelectItem>
                      {(printers.data ?? []).map((p) => (
                        <SelectItem key={p.id} value={String(p.id)}>
                          {p.name}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                )}
              </SettingsRow>
              <SettingsRow label={t("pipelineForm.copies")} {...track("copies", (v) => v)}>
                {(id) => (
                  <Input
                    id={id}
                    type="number"
                    min={1}
                    max={50}
                    value={f.copies}
                    onChange={(e) => setF({ ...f, copies: e.target.value })}
                    aria-invalid={!copiesValid}
                  />
                )}
              </SettingsRow>
              <SettingsRow label={mayJumpQueue(me) ? t("pipelineForm.front") : t("ownership.mineFirst")} {...track("front", yesNo)}>
                {(id) => <Checkbox id={id} checked={f.front} onCheckedChange={(c) => setF({ ...f, front: c === true })} />}
              </SettingsRow>
              <SettingsRow label={t("pipelineForm.manual")} {...track("manualStart", yesNo)}>
                {(id) => <Checkbox id={id} checked={f.manualStart} onCheckedChange={(c) => setF({ ...f, manualStart: c === true })} />}
              </SettingsRow>
            </>
          ) : (
            <p className="col-span-2 py-3 text-xs text-muted-foreground">{t("pipelineForm.queueNote")}</p>
          )}
        </SettingsCard>
      </EditorGrid>
    </EditorPage>
  );
}
