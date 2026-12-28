/** One action of a step: closed, its text; open, text, moving and added
 * parts, where they start and the camera. */
import { useState, useSyncExternalStore } from "react";
import { useSortable } from "@dnd-kit/sortable";
import { CSS } from "@dnd-kit/utilities";
import { CameraIcon, GripVerticalIcon, PlusIcon, XIcon } from "lucide-react";
import { useTranslation } from "react-i18next";

import type { GuideAction, GuideAdd, GuideMove, GuideStep, GuideVector } from "@/api/types";
import { useViewerState } from "@/components/model-detail/dock/viewerState";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Command, CommandEmpty, CommandInput, CommandItem, CommandList } from "@/components/ui/command";
import { nativeSelectClass } from "@/components/ui/native-select";
import { OverflowMenu } from "@/components/ui/overflow-menu";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { Textarea } from "@/components/ui/textarea";
import { cn } from "@/lib/utils";
import { useEditor } from "./context";
import { moveAction, newId, removeAction, updateAction, updateStep } from "./draft";
import { COMPACT, NumberInput, Row } from "./fields";
import { DEFAULT_DISTANCE, DIRECTIONS, defaultPath, readSimple, samePath, setSimple, type Direction } from "./paths";

export function ActionCard({
  step,
  action,
  index,
  open,
  onOpen,
}: {
  step: GuideStep;
  action: GuideAction;
  index: number;
  open: boolean;
  onOpen: (id: string) => void;
}) {
  const { t } = useTranslation();
  const { draft, edit } = useEditor();
  const { attributes, listeners, setNodeRef, setActivatorNodeRef, transform, transition, isDragging } = useSortable({
    id: action.id,
  });
  const name = t("guideEditor.actionNumber", { n: index + 1 });
  const grip = (
    <button
      type="button"
      ref={setActivatorNodeRef}
      {...attributes}
      {...listeners}
      aria-label={t("guideEditor.drag", { name })}
      className="flex h-6 w-5 shrink-0 cursor-grab touch-none items-center justify-center rounded-sm text-muted-foreground outline-none focus-visible:ring-2 focus-visible:ring-ring/50"
    >
      <GripVerticalIcon className="size-3.5" />
    </button>
  );
  const shell = {
    ref: setNodeRef,
    style: { transform: CSS.Translate.toString(transform), transition },
    "data-action": action.id,
  };

  if (!open) {
    return (
      <li {...shell} className={cn("flex items-center gap-2 rounded-lg border border-border bg-card/40 px-2", isDragging && "relative z-10 bg-muted")}>
        {grip}
        <button
          type="button"
          onClick={() => onOpen(action.id)}
          className="flex min-h-11 min-w-0 flex-1 items-center gap-2 py-2 text-left outline-none focus-visible:ring-2 focus-visible:ring-ring/50"
        >
          <span className="w-4 shrink-0 text-muted-foreground tabular-nums">{index + 1}</span>
          <span className={cn("min-w-0 break-words", !action.text && "text-muted-foreground")}>
            {action.text || t("guideEditor.noText")}
          </span>
        </button>
      </li>
    );
  }

  return (
    <li {...shell} className={cn("space-y-2 rounded-lg border border-primary bg-card p-2.5", isDragging && "relative z-10")}>
      <div className="flex items-center gap-2">
        {grip}
        <h4 className="min-w-0 flex-1 font-semibold">{name}</h4>
        <OverflowMenu
          ariaLabel={t("guideEditor.actionMenu")}
          groups={[
            {
              items: [
                {
                  id: "up",
                  label: t("guideEditor.moveUp"),
                  disabled: index === 0,
                  onSelect: () => edit((d) => moveAction(d, step, action.id, index - 1)),
                },
                {
                  id: "down",
                  label: t("guideEditor.moveDown"),
                  disabled: index === step.actions.length - 1,
                  onSelect: () => edit((d) => moveAction(d, step, action.id, index + 1)),
                },
                {
                  id: "copy",
                  label: t("guideEditor.duplicate"),
                  onSelect: () => {
                    const id = newId(draft, "action");
                    edit((d) =>
                      updateStep(d, step, (s) => ({
                        ...s,
                        actions: [...s.actions.slice(0, index + 1), { ...action, id }, ...s.actions.slice(index + 1)],
                      })),
                    );
                    onOpen(id);
                  },
                },
              ],
            },
            {
              items: [
                {
                  id: "delete",
                  label: t("common.delete"),
                  destructive: true,
                  onSelect: () => edit((d) => removeAction(d, step, action.id)),
                },
              ],
            },
          ]}
        />
      </div>
      <Body step={step} action={action} />
    </li>
  );
}

function Body({ step, action }: { step: GuideStep; action: GuideAction }) {
  const { t } = useTranslation();
  const { edit, components } = useEditor();
  const { playback } = useViewerState();
  const { selected } = useSyncExternalStore(playback.subscribe, playback.getSnapshot);
  const change = (next: Partial<GuideAction>, merge?: string) =>
    edit((d) => updateAction(d, step, action.id, (a) => ({ ...a, ...next })), merge && `${merge}:${action.id}`);

  // The picked part, else all: what the direction row edits.
  const picked = action.moves.filter((m) => selected.includes(m.component));
  const targets = picked.length ? picked : action.moves;
  const paths = targets.map((m) => m.path);
  const simple = paths.map(readSimple);
  const same = <T,>(values: T[]) => (values.every((v) => v === values[0]) ? values[0] : undefined);
  const direction = same(simple.map((s) => s?.direction ?? "points"));
  const distance = same(simple.map((s) => s?.distance));
  const onePath = paths.every((p) => samePath(p, paths[0]));

  const setPaths = (fn: (path: GuideVector[]) => GuideVector[], merge?: string) =>
    change({ moves: action.moves.map((m) => (targets.includes(m) ? { ...m, path: fn(m.path) } : m)) }, merge);

  function parts(kind: "adds" | "moves") {
    const list: GuideAdd[] = action[kind];
    const set = (next: GuideAdd[]) => change({ [kind]: next });
    return (
      <Row label={t(`guideEditor.${kind}`)}>
        {list.map((entry, i) => {
          const component = components.find((c) => c.id === entry.component);
          const name = component?.name ?? entry.component;
          const copies = component?.placements?.length ?? 0;
          const marked = selected.includes(entry.component);
          return (
            <span
              key={`${entry.component}:${i}`}
              className={cn(
                "flex h-7 max-w-full items-center gap-1 rounded-lg border bg-muted/50 pl-2 text-xs",
                marked ? "border-primary" : "border-border",
              )}
            >
              <button
                type="button"
                aria-pressed={marked}
                title={name}
                onClick={() => playback.select(marked ? [] : [entry.component])}
                className="min-w-0 truncate outline-none focus-visible:underline"
              >
                {name}
              </button>
              {copies > 1 && <Copies entry={entry} count={copies} onChange={(e) => set(list.map((x) => (x === entry ? e : x)))} />}
              <Button type="button" variant="ghost" size="icon-xs" aria-label={t("guideEditor.removeNamed", { name })} onClick={() => set(list.filter((x) => x !== entry))}>
                <XIcon />
              </Button>
            </span>
          );
        })}
        <ComponentPicker
          label={t(kind === "moves" ? "guideEditor.addMoving" : "guideEditor.addAdded")}
          taken={list.map((e) => e.component)}
          onPick={(component) => {
            if (kind === "adds") return set([...list, { component }]);
            const path = action.moves[0]?.path ?? defaultPath();
            change({ moves: [...action.moves, { component, path } as GuideMove] });
          }}
        />
      </Row>
    );
  }

  return (
    <>
      <Textarea
        aria-label={t("guideEditor.actionText")}
        placeholder={t("guideEditor.actionHint")}
        maxLength={5000}
        value={action.text}
        onChange={(e) => change({ text: e.target.value }, "action")}
      />
      {parts("moves")}
      {parts("adds")}
      <Row label={t("guideEditor.direction")}>
        <select
          aria-label={t("guideEditor.direction")}
          className={cn(nativeSelectClass, COMPACT)}
          disabled={!targets.length}
          value={targets.length ? (direction ?? "mixed") : ""}
          onChange={(e) => {
            const to = e.target.value;
            // "Points": a middle point halfway makes it a path of its own.
            if (to === "points") {
              setPaths((p) => (p.length > 2 ? p : [p[0], midpoint(p[0], p[1]), p[1]]));
            } else {
              setPaths((p) => setSimple(p, to as Direction, readSimple(p)?.distance || distance || DEFAULT_DISTANCE));
            }
          }}
        >
          {!targets.length && <option value="">{t("guideEditor.none")}</option>}
          {targets.length > 0 && !direction && <option value="mixed">{t("guideEditor.mixed")}</option>}
          {(Object.keys(DIRECTIONS) as Direction[]).map((d) => (
            <option key={d} value={d}>
              {t(`guideEditor.directions.${d}`)}
            </option>
          ))}
          <option value="points">{t("guideEditor.points")}</option>
        </select>
        {direction === "points" ? (
          <Points path={paths[0]} disabled={!onePath} onChange={(path) => setPaths(() => path, "points")} />
        ) : (
          <NumberInput
            aria-label={t("guideEditor.distance")}
            unit="mm"
            // A distance of 0 has no direction: the "0" of "0.5" must not pass.
            min={0.001}
            max={100000}
            disabled={!targets.length || simple.some((s) => !s)}
            placeholder={targets.length && distance === undefined ? "…" : undefined}
            value={distance ?? null}
            onValue={(n) => n !== null && setPaths((p) => setSimple(p, readSimple(p)!.direction, n), "distance")}
          />
        )}
      </Row>
      <Row label={t("guideEditor.camera")}>
        <Button
          type="button"
          variant="outline"
          onClick={() => {
            const pose = playback.getCameraPose();
            if (!pose) return;
            const r = (v: GuideVector) => v.map((n) => Math.round(n * 1e4) / 1e4) as GuideVector;
            change({ camera: { direction: r(pose.direction), up: r(pose.up), target: r(pose.target), distance: Math.round(pose.distance * 100) / 100 } });
          }}
        >
          <CameraIcon />
          {t("guideEditor.useView")}
        </Button>
        <Button
          type="button"
          variant="ghost"
          size="icon"
          className={cn(!action.camera && "invisible")}
          aria-label={t("guideEditor.clearView")}
          title={t("guideEditor.clearView")}
          onClick={() => change({ camera: null })}
        >
          <XIcon />
        </Button>
      </Row>
    </>
  );
}

const midpoint = (a: GuideVector, b: GuideVector) => a.map((v, i) => (v + b[i]) / 2) as GuideVector;

function Points({ path, disabled, onChange }: { path: GuideVector[]; disabled: boolean; onChange: (path: GuideVector[]) => void }) {
  const { t } = useTranslation();
  return (
    <Popover>
      <PopoverTrigger asChild>
        <Button type="button" variant="outline" className={COMPACT} disabled={disabled} title={disabled ? t("guideEditor.pickOne") : undefined}>
          {t("guideEditor.pointCount", { count: path.length })}
        </Button>
      </PopoverTrigger>
      <PopoverContent align="end" className="max-h-80 w-80 max-w-[calc(100vw-1rem)] overflow-y-auto">
        <div className="grid grid-cols-[1rem_repeat(3,minmax(0,1fr))_1.75rem] items-center gap-1 text-xs text-muted-foreground">
          <span />
          <span>X</span>
          <span>Y</span>
          <span>Z</span>
          <span />
          {path.map((point, i) => (
            <div key={i} className="contents">
              <span>{i + 1}</span>
              {point.map((v, axis) => (
                <NumberInput
                  key={axis}
                  className="w-full"
                  aria-label={t("guideEditor.pointAxis", { n: i + 1, axis: "XYZ"[axis] })}
                  min={-100000}
                  max={100000}
                  value={v}
                  onValue={(n) =>
                    n !== null && onChange(path.map((p, k) => (k === i ? (p.map((c, a) => (a === axis ? n : c)) as GuideVector) : p)))
                  }
                />
              ))}
              <Button
                type="button"
                variant="ghost"
                size="icon-sm"
                disabled={path.length <= 2}
                aria-label={t("guideEditor.removePoint", { n: i + 1 })}
                onClick={() => onChange(path.filter((_, k) => k !== i))}
              >
                <XIcon />
              </Button>
            </div>
          ))}
        </div>
        <Button
          type="button"
          variant="outline"
          disabled={path.length >= 10}
          onClick={() => onChange([...path.slice(0, -1), midpoint(path[path.length - 2], path[path.length - 1]), path[path.length - 1]])}
        >
          <PlusIcon />
          {t("guideEditor.addPoint")}
        </Button>
      </PopoverContent>
    </Popover>
  );
}

/** Which of the assembly's copies an entry means; none unticked means all. */
function Copies({ entry, count, onChange }: { entry: GuideAdd; count: number; onChange: (entry: GuideAdd) => void }) {
  const { t } = useTranslation();
  const all = Array.from({ length: count }, (_, i) => i);
  const on = entry.placements ?? all;
  return (
    <Popover>
      <PopoverTrigger asChild>
        <button type="button" aria-label={t("guideEditor.copies")} className="rounded-sm px-1 text-muted-foreground tabular-nums outline-none hover:bg-muted focus-visible:ring-2 focus-visible:ring-ring/50">
          {on.length}/{count}
        </button>
      </PopoverTrigger>
      <PopoverContent className="max-h-72 w-48 overflow-y-auto">
        {all.map((i) => (
          <label key={i} className="flex items-center gap-2">
            <Checkbox
              checked={on.includes(i)}
              disabled={on.length === 1 && on.includes(i)}
              onCheckedChange={(checked) => {
                const next = checked === true ? [...on, i].sort((a, b) => a - b) : on.filter((x) => x !== i);
                onChange({ ...entry, placements: next.length === count ? null : next });
              }}
            />
            {t("guideEditor.copy", { n: i + 1 })}
          </label>
        ))}
      </PopoverContent>
    </Popover>
  );
}

function ComponentPicker({ label, taken, onPick }: { label: string; taken: string[]; onPick: (id: string) => void }) {
  const { t } = useTranslation();
  const { components } = useEditor();
  const [open, setOpen] = useState(false);
  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger asChild>
        <Button type="button" variant="ghost" size="icon-sm" aria-label={label} title={label} disabled={!components.length}>
          <PlusIcon />
        </Button>
      </PopoverTrigger>
      <PopoverContent align="start" className="w-64 p-0">
        <Command>
          <CommandInput placeholder={t("guideEditor.searchParts")} />
          <CommandList>
            <CommandEmpty>{t("guideEditor.noMatch")}</CommandEmpty>
            {components
              .filter((c) => !taken.includes(c.id))
              .map((c) => (
                <CommandItem
                  key={c.id}
                  value={`${c.name} ${c.id}`}
                  onSelect={() => {
                    setOpen(false);
                    onPick(c.id);
                  }}
                >
                  <span className="min-w-0 truncate">{c.name}</span>
                </CommandItem>
              ))}
          </CommandList>
        </Command>
      </PopoverContent>
    </Popover>
  );
}
