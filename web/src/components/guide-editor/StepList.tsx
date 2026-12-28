/** Left pane: sections and their numbered steps; drag to reorder and across. */
import { useState } from "react";
import {
  DndContext,
  KeyboardSensor,
  PointerSensor,
  closestCenter,
  useDroppable,
  useSensor,
  useSensors,
  type DragEndEvent,
} from "@dnd-kit/core";
import { SortableContext, sortableKeyboardCoordinates, useSortable, verticalListSortingStrategy } from "@dnd-kit/sortable";
import { CSS } from "@dnd-kit/utilities";
import { ArrowDownIcon, ArrowUpIcon, GripVerticalIcon, PlusIcon, Trash2Icon, TriangleAlertIcon } from "lucide-react";
import { useTranslation } from "react-i18next";

import type { GuideSection, GuideStep } from "@/api/types";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { cn } from "@/lib/utils";
import { useEditor } from "./context";
import { useInView } from "./useInView";
import { addSection, addStep, emptyStep, moveSection, moveStep, newId, removeSection, stepsOf, updateSection } from "./draft";

export function StepList({
  stepId,
  warned,
  onSelect,
}: {
  stepId: string | null;
  /** Steps with something to check. */
  warned: ReadonlySet<string>;
  onSelect: (stepId: string) => void;
}) {
  const { t } = useTranslation();
  const { draft, edit } = useEditor();
  const sensors = useSensors(
    useSensor(PointerSensor, { activationConstraint: { distance: 4 } }),
    useSensor(KeyboardSensor, { coordinateGetter: sortableKeyboardCoordinates }),
  );
  const numbers = new Map(stepsOf(draft).map((s, i) => [s.id, i + 1]));

  function drop({ active, over }: DragEndEvent) {
    if (!over || over.id === active.id) return;
    const target = draft.sections.find((s) => s.id === over.id || s.steps.some((x) => x.id === over.id));
    if (!target) return;
    const at = target.steps.findIndex((s) => s.id === over.id);
    edit((d) => moveStep(d, String(active.id), target.id, at < 0 ? target.steps.length : at));
  }

  return (
    <div className="space-y-3 p-3">
      <DndContext sensors={sensors} collisionDetection={closestCenter} onDragEnd={drop}>
        {draft.sections.map((section, i) => (
          <Section
            key={section.id}
            section={section}
            first={i === 0}
            last={i === draft.sections.length - 1}
            onAdd={() => {
              const id = newId(draft, "step");
              edit((d) => addStep(d, section.id, emptyStep(id, t("guideEditor.newStep"))));
              onSelect(id);
            }}
          >
            <SortableContext items={section.steps.map((s) => s.id)} strategy={verticalListSortingStrategy}>
              {section.steps.map((step) => (
                <StepRow
                  key={step.id}
                  step={step}
                  number={numbers.get(step.id)!}
                  selected={step.id === stepId}
                  warned={warned.has(step.id)}
                  onSelect={() => onSelect(step.id)}
                />
              ))}
            </SortableContext>
          </Section>
        ))}
      </DndContext>
      <Button
        type="button"
        variant="outline"
        onClick={() => edit((d) => addSection(d, newId(d, "section"), t("guideEditor.newSection")))}
      >
        <PlusIcon />
        {t("guideEditor.section")}
      </Button>
    </div>
  );
}

function Section({
  section,
  first,
  last,
  onAdd,
  children,
}: {
  section: GuideSection;
  first: boolean;
  last: boolean;
  onAdd: () => void;
  children: React.ReactNode;
}) {
  const { t } = useTranslation();
  const { edit } = useEditor();
  const { setNodeRef, isOver } = useDroppable({ id: section.id });
  const [open, setOpen] = useState(false);
  return (
    <section ref={setNodeRef} aria-label={section.title} className={cn("rounded-lg", isOver && "bg-muted/40")}>
      <div className="flex items-center gap-1 pl-2">
        <Popover open={open} onOpenChange={setOpen}>
          <PopoverTrigger asChild>
            <button
              type="button"
              title={t("guideEditor.editSection")}
              className="min-w-0 flex-1 truncate rounded-sm py-1 text-left text-xs font-medium text-muted-foreground outline-none hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring/50"
            >
              {section.title || t("guideEditor.untitled")}
            </button>
          </PopoverTrigger>
          <PopoverContent align="start">
            <Input
              aria-label={t("guideEditor.sectionTitle")}
              value={section.title}
              maxLength={200}
              onChange={(e) => edit((d) => updateSection(d, section.id, { title: e.target.value }), `section:${section.id}`)}
              onKeyDown={(e) => e.key === "Enter" && setOpen(false)}
            />
            <div className="flex gap-1">
              <Button type="button" variant="outline" size="icon" aria-label={t("guideEditor.moveUp")} disabled={first} onClick={() => edit((d) => moveSection(d, section.id, -1))}>
                <ArrowUpIcon />
              </Button>
              <Button type="button" variant="outline" size="icon" aria-label={t("guideEditor.moveDown")} disabled={last} onClick={() => edit((d) => moveSection(d, section.id, 1))}>
                <ArrowDownIcon />
              </Button>
              <Button
                type="button"
                variant="destructive"
                className="ml-auto"
                onClick={() => {
                  setOpen(false);
                  edit((d) => removeSection(d, section.id));
                }}
              >
                <Trash2Icon />
                {t("guideEditor.deleteSection", { count: section.steps.length })}
              </Button>
            </div>
          </PopoverContent>
        </Popover>
        <Button type="button" variant="ghost" size="icon-sm" aria-label={t("guideEditor.addStepTo", { name: section.title })} onClick={onAdd}>
          <PlusIcon />
        </Button>
      </div>
      <ul className="mt-1 min-h-2 space-y-1">{children}</ul>
    </section>
  );
}

function StepRow({
  step,
  number,
  selected,
  warned,
  onSelect,
}: {
  step: GuideStep;
  number: number;
  selected: boolean;
  warned: boolean;
  onSelect: () => void;
}) {
  const { t } = useTranslation();
  const { attributes, listeners, setNodeRef, setActivatorNodeRef, transform, transition, isDragging } = useSortable({
    id: step.id,
  });
  const view = useInView();
  // Out of view a row is only its height; it stays a drag target.
  const shown = view.inView || selected || isDragging;
  return (
    <li
      ref={(node) => {
        setNodeRef(node);
        view.ref(node);
      }}
      style={{ transform: CSS.Translate.toString(transform), transition, height: shown ? undefined : view.height }}
      className={cn(
        "grid grid-cols-[1.25rem_1.5rem_minmax(0,1fr)_1rem] items-center gap-1 rounded-lg px-1.5",
        selected ? "bg-primary/15" : "hover:bg-muted/50",
        isDragging && "relative z-10 bg-muted",
      )}
    >
      {shown && (
        <>
          <button
            type="button"
            ref={setActivatorNodeRef}
            {...attributes}
            {...listeners}
            aria-label={t("guideEditor.drag", { name: step.title })}
            className="flex h-8 cursor-grab touch-none items-center justify-center rounded-sm text-muted-foreground outline-none focus-visible:ring-2 focus-visible:ring-ring/50"
          >
            <GripVerticalIcon className="size-3.5" />
          </button>
          <button
            type="button"
            aria-current={selected ? "step" : undefined}
            onClick={onSelect}
            className="col-span-2 grid min-h-9 grid-cols-subgrid items-center py-1.5 text-left outline-none focus-visible:ring-2 focus-visible:ring-ring/50"
          >
            <span className={cn("tabular-nums", selected ? "text-primary" : "text-muted-foreground")}>{number}</span>
            <span className="min-w-0 break-words">{step.title || t("guideEditor.untitled")}</span>
          </button>
          {warned && <TriangleAlertIcon className="size-3.5 text-amber-500" aria-label={t("guideEditor.toCheck")} />}
        </>
      )}
    </li>
  );
}
