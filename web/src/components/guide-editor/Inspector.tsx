/** Right pane: the selected step's title, time, difficulty, text and actions. */
import { PlusIcon } from "lucide-react";
import { useTranslation } from "react-i18next";
import { DndContext, KeyboardSensor, PointerSensor, closestCenter, useSensor, useSensors } from "@dnd-kit/core";
import { SortableContext, sortableKeyboardCoordinates, verticalListSortingStrategy } from "@dnd-kit/sortable";

import { useGuideOutline } from "@/api/guides";
import type { GuideStep } from "@/api/types";
import { CommentsButton } from "@/components/guide/comments/CommentsButton";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { nativeSelectClass } from "@/components/ui/native-select";
import { OverflowMenu } from "@/components/ui/overflow-menu";
import { Textarea } from "@/components/ui/textarea";
import { cn } from "@/lib/utils";
import { ActionCard } from "./ActionCard";
import { useEditor } from "./context";
import { addAction, duplicateStep, emptyAction, moveAction, newId, removeStep, updateStep } from "./draft";
import { Skeleton } from "@/components/ui/skeleton";
import { COMPACT, NumberInput, Row } from "./fields";

export function Inspector({
  id,
  step,
  number,
  openId,
  onOpen,
  onStep,
}: {
  id: string;
  /** `undefined` while it loads. */
  step: GuideStep | undefined;
  number: number;
  openId: string | null;
  onOpen: (actionId: string) => void;
  onStep: (stepId: string | null) => void;
}) {
  const { t } = useTranslation();
  const { draft, edit, revisionId } = useEditor();
  const outline = useGuideOutline(revisionId).data;
  const saved = outline?.sections.flatMap((s) => s.steps).find((s) => s.id === id);
  const sensors = useSensors(
    useSensor(PointerSensor, { activationConstraint: { distance: 4 } }),
    useSensor(KeyboardSensor, { coordinateGetter: sortableKeyboardCoordinates }),
  );
  const set = (patch: Partial<GuideStep>, key: string) =>
    edit((d) => (step ? updateStep(d, step, (s) => ({ ...s, ...patch })) : d), `${key}:${id}`);

  return (
    <div className="space-y-2.5 p-4">
      <div className="flex items-center justify-between gap-2">
        <h2 className="min-w-0 flex-1 text-base font-semibold">{t("guideEditor.stepNumber", { n: number })}</h2>
        {/* A step not yet saved has none. */}
        {saved && <CommentsButton revisionId={revisionId} stepId={id} count={saved.open_comments} />}
        <OverflowMenu
          ariaLabel={t("guideEditor.stepMenu")}
          groups={[
            {
              items: [
                {
                  id: "copy",
                  label: t("guideEditor.duplicate"),
                  disabled: !step,
                  onSelect: () => {
                    const copy = newId(draft, "step");
                    edit((d) => duplicateStep(d, step!, copy));
                    onStep(copy);
                  },
                },
                {
                  id: "delete",
                  label: t("guideEditor.deleteStep"),
                  destructive: true,
                  onSelect: () => {
                    edit((d) => removeStep(d, id));
                    onStep(null);
                  },
                },
              ],
            },
          ]}
        />
      </div>
      {!step ? (
        <Skeleton className="h-64" />
      ) : (
        <>
      <Row label={t("guideEditor.title")} htmlFor="step-title">
        <Input id="step-title" value={step.title} maxLength={200} onChange={(e) => set({ title: e.target.value }, "title")} />
      </Row>
      <Row label={t("guideEditor.time")} htmlFor="step-time">
        <NumberInput
          id="step-time"
          unit="min"
          integer
          optional
          max={10000}
          value={step.minutes}
          onValue={(minutes) => set({ minutes }, "minutes")}
        />
      </Row>
      <Row label={t("guideEditor.difficulty")} htmlFor="step-difficulty">
        <select
          id="step-difficulty"
          className={cn(nativeSelectClass, COMPACT)}
          value={step.difficulty ?? ""}
          onChange={(e) => set({ difficulty: (e.target.value || null) as GuideStep["difficulty"] }, "difficulty")}
        >
          <option value="">{t("guideEditor.none")}</option>
          {(["easy", "medium", "hard"] as const).map((d) => (
            <option key={d} value={d}>
              {t(`guidePage.difficulty.${d}`)}
            </option>
          ))}
        </select>
      </Row>
      <Row label={t("guideEditor.text")} htmlFor="step-text">
        <Textarea
          id="step-text"
          className="min-h-8 py-1"
          rows={1}
          maxLength={10000}
          placeholder={t("guideEditor.textHint")}
          value={step.text ?? ""}
          onChange={(e) => set({ text: e.target.value || null }, "text")}
        />
      </Row>

      <div className="flex items-center justify-between gap-2 pt-2">
        <h3 className="font-semibold">{t("guideEditor.actions")}</h3>
        <Button
          type="button"
          variant="outline"
          onClick={() => {
            const actionId = newId(draft, "action");
            edit((d) => addAction(d, step, emptyAction(actionId)));
            onOpen(actionId);
          }}
        >
          <PlusIcon />
          {t("common.add")}
        </Button>
      </div>
      <DndContext
        sensors={sensors}
        collisionDetection={closestCenter}
        onDragEnd={({ active, over }) => {
          if (!over || over.id === active.id) return;
          const to = step.actions.findIndex((a) => a.id === over.id);
          edit((d) => moveAction(d, step, String(active.id), to));
        }}
      >
        <SortableContext items={step.actions.map((a) => a.id)} strategy={verticalListSortingStrategy}>
          <ol className="space-y-2">
            {step.actions.map((action, i) => (
              <ActionCard key={action.id} step={step} action={action} index={i} open={action.id === openId} onOpen={onOpen} />
            ))}
          </ol>
        </SortableContext>
      </DndContext>
        </>
      )}
    </div>
  );
}
