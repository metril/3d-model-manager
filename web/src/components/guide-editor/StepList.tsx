/** Left pane: sections and their numbered steps; drag to reorder and across. */
import { memo, useCallback, useLayoutEffect, useRef, useState } from "react";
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

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { cn } from "@/lib/utils";
import { useEditor } from "./context";
import { useInView } from "./useInView";
import { addSection, addStep, emptyStep, moveSection, moveStep, newId, removeSection, updateSection, type ViewSection } from "./draft";

// Constant: new options would give every row a new drag context on each edit.
const POINTER = { activationConstraint: { distance: 4 } };
/** A section's heading as a place to drop: before its first step. */
const START = "start\n";
const KEYBOARD = { coordinateGetter: sortableKeyboardCoordinates };

export const StepList = memo(function StepList({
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
  const { draft, view, edit } = useEditor();
  const sensors = useSensors(
    useSensor(PointerSensor, POINTER),
    useSensor(KeyboardSensor, KEYBOARD),
  );
  // One function for every row, so an unchanged row isn't drawn again.
  const select = useRef(onSelect);
  useLayoutEffect(() => {
    select.current = onSelect;
  });
  const pick = useCallback((id: string) => select.current(id), []);
  const add = useRef<(section: string) => void>(() => {});
  useLayoutEffect(() => {
    add.current = (section) => {
      const id = newId(draft, "step");
      edit((d) => addStep(d, section, emptyStep(id, t("guideEditor.newStep"))));
      onSelect(id);
    };
  });
  const addTo = useCallback((section: string) => add.current(section), []);
  // The row in hand stays mounted, however far the list scrolls.
  const [active, setActive] = useState<string | null>(null);

  const starts: number[] = [];
  view.sections.reduce((from, section) => {
    starts.push(from);
    return from + section.steps.length;
  }, 1);

  function drop({ active, over, activatorEvent }: DragEndEvent) {
    setActive(null);
    if (!over || over.id === active.id) return;
    if (String(over.id).startsWith(START)) {
      edit((d) => moveStep(d, String(active.id), String(over.id).slice(START.length), 0));
      return;
    }
    const target = draft.sections.find((s) => s.id === over.id || s.steps.includes(String(over.id)));
    if (!target) return;
    let at = target.steps.indexOf(String(over.id));
    if (at < 0) at = target.steps.length;
    else if (!target.steps.includes(String(active.id))) {
      // Coming from another section no row has made way: before or after it.
      const flat = draft.sections.flatMap((s) => s.steps);
      const box = active.rect.current.translated;
      const after =
        activatorEvent instanceof KeyboardEvent
          ? // A key puts the row right on the other one: its direction tells.
            flat.indexOf(String(over.id)) < flat.indexOf(String(active.id))
          : !!box && box.top + box.height / 2 > over.rect.top + over.rect.height / 2;
      if (after) at++;
    }
    edit((d) => moveStep(d, String(active.id), target.id, at));
  }

  return (
    <div className="space-y-3 p-3">
      <DndContext
        sensors={sensors}
        collisionDetection={closestCenter}
        onDragStart={(e) => setActive(String(e.active.id))}
        onDragCancel={() => setActive(null)}
        onDragEnd={drop}
      >
        {view.sections.map((section, i) => {
          const items = draft.sections[i].steps;
          return (
            <Section
              key={section.id}
              section={section}
              items={items}
              from={starts[i]}
              first={i === 0}
              last={i === view.sections.length - 1}
              above={draft.sections.findIndex((s) => !!active && s.steps.includes(active)) > i}
              stepId={stepId && items.includes(stepId) ? stepId : null}
              active={active && items.includes(active) ? active : null}
              warned={warned}
              edit={edit}
              onAdd={addTo}
              onSelect={pick}
            />
          );
        })}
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
});

interface SectionProps {
  section: ViewSection;
  items: string[];
  /** The number of its first step. */
  from: number;
  first: boolean;
  last: boolean;
  /** The row in hand comes from a section further down. */
  above: boolean;
  stepId: string | null;
  active: string | null;
  warned: ReadonlySet<string>;
  edit: ReturnType<typeof useEditor>["edit"];
  onAdd: (section: string) => void;
  onSelect: (stepId: string) => void;
}

/** An edit elsewhere gives a section a new object with the same content. */
function sameSection({ section: a, ...was }: SectionProps, { section: b, ...now }: SectionProps) {
  return (
    a.id === b.id &&
    a.title === b.title &&
    a.steps.length === b.steps.length &&
    a.steps.every((step, i) => step === b.steps[i]) &&
    (Object.keys(now) as (keyof typeof now)[]).every((key) => was[key] === now[key])
  );
}

const Section = memo(function Section({
  section,
  items,
  from,
  first,
  last,
  above,
  stepId,
  active,
  warned,
  edit,
  onAdd,
  onSelect,
}: SectionProps) {
  const { t } = useTranslation();
  // A section with steps is not a place to drop: it would win over the row
  // nearest the pointer or key, and append.
  const { setNodeRef, isOver } = useDroppable({ id: section.id, disabled: items.length > 0 });
  // Rows of another section make no way: only the heading says "first". Just
  // from below, else it would be a second stop for the same place.
  const start = useDroppable({ id: START + section.id, disabled: !above || !items.length });
  const [open, setOpen] = useState(false);
  return (
    <section ref={setNodeRef} aria-label={section.title} className={cn("rounded-lg", isOver && "bg-muted/40")}>
      <div ref={start.setNodeRef} className={cn("flex items-center gap-1 rounded-md pl-2", start.isOver && "bg-primary/15")}>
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
        <Button type="button" variant="ghost" size="icon-sm" aria-label={t("guideEditor.addStepTo", { name: section.title })} onClick={() => onAdd(section.id)}>
          <PlusIcon />
        </Button>
      </div>
      <ul className="mt-1 min-h-2 space-y-1">
        <SortableContext items={items} strategy={verticalListSortingStrategy}>
          {section.steps.map((step, i) => (
            <StepRow
              key={step.id}
              id={step.id}
              title={step.title}
              number={from + i}
              selected={step.id === stepId}
              held={step.id === active}
              warned={warned.has(step.id)}
              onSelect={onSelect}
            />
          ))}
        </SortableContext>
      </ul>
    </section>
  );
}, sameSection);

interface RowProps {
  id: string;
  title: string;
  number: number;
  selected: boolean;
  warned: boolean;
  onSelect: (stepId: string) => void;
}

/** Out of view a row is only its height: it takes no part in dragging, which
 * costs the square of the number of rows that do. */
const StepRow = memo(function StepRow({ held, ...row }: RowProps & { held: boolean }) {
  const { ref, inView, height } = useInView();
  if (inView || row.selected || held) return <SortableRow {...row} watch={ref} />;
  return <li ref={ref} style={{ height }} />;
});

function SortableRow({
  id,
  title,
  number,
  selected,
  warned,
  onSelect,
  watch,
}: RowProps & { watch: ReturnType<typeof useInView>["ref"] }) {
  const { t } = useTranslation();
  const { attributes, listeners, setNodeRef, setActivatorNodeRef, transform, transition, isDragging } = useSortable({
    id,
  });
  // Stable, so a row drawn again keeps its observers.
  const ref = useCallback(
    (node: HTMLLIElement | null) => {
      setNodeRef(node);
      return watch(node);
    },
    [setNodeRef, watch],
  );
  return (
    <li
      ref={ref}
      style={{ transform: CSS.Translate.toString(transform), transition }}
      className={cn(
        "grid grid-cols-[1.25rem_1.5rem_minmax(0,1fr)_1rem] items-center gap-1 rounded-lg px-1.5",
        selected ? "bg-primary/15" : "hover:bg-muted/50",
        isDragging && "relative z-10 bg-muted",
      )}
    >
      <button
        type="button"
        ref={setActivatorNodeRef}
        {...attributes}
        {...listeners}
        aria-label={t("guideEditor.drag", { name: title })}
        className="flex h-8 cursor-grab touch-none items-center justify-center rounded-sm text-muted-foreground outline-none focus-visible:ring-2 focus-visible:ring-ring/50"
      >
        <GripVerticalIcon className="size-3.5" />
      </button>
      <button
        type="button"
        aria-current={selected ? "step" : undefined}
        onClick={() => onSelect(id)}
        className="col-span-2 grid min-h-9 grid-cols-subgrid items-center py-1.5 text-left outline-none focus-visible:ring-2 focus-visible:ring-ring/50"
      >
        <span className={cn("tabular-nums", selected ? "text-primary" : "text-muted-foreground")}>{number}</span>
        <span className="min-w-0 break-words">{title || t("guideEditor.untitled")}</span>
      </button>
      {warned && <TriangleAlertIcon className="size-3.5 text-amber-500" aria-label={t("guideEditor.toCheck")} />}
    </li>
  );
}
