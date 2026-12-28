/** Printed parts, other bought parts, screws and inserts, tools. */
import { Fragment, useEffect, useRef, useState, type ReactNode } from "react";
import { PlusIcon, RotateCcwIcon } from "lucide-react";
import { useTranslation } from "react-i18next";
import { toast } from "sonner";

import type { GuidePart, GuideTool } from "@/api/types";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { stepsUsing } from "@/components/guide/guideParts";
import { Button } from "@/components/ui/button";
import { OverflowMenu } from "@/components/ui/overflow-menu";
import { cn } from "@/lib/utils";
import { applyCount, type Count } from "./checks";
import { useEditor } from "./context";
import {
  fillFromAssembly,
  itemLabel, itemName,
  newId,
  refKey,
  removeEntry,
  upsert,
  type DraftItem,
} from "./draft";
import { EditDialog, NumberInput, type Field } from "./fields";
import { MakerSelect } from "@/components/inventory/hardware/MakerSelect";
import { SourceDialog } from "@/components/inventory/hardware/SourceDialog";
import { useAuth } from "@/api/auth";
import { drawnCad, fileUrl } from "@/lib/hardware";
import { HardwarePicker } from "./HardwarePicker";
import { itemFor, orNull } from "./items";

/** Item, details, steps, quantity, unit cost, menu: header and rows share it. */
const COLUMNS =
  "grid items-center gap-x-3 px-3 grid-cols-[minmax(0,1fr)_110px_1.75rem] md:grid-cols-[minmax(0,2.6fr)_minmax(0,2fr)_4rem_110px_110px_1.75rem]";
const WIDE = "max-md:hidden";

interface Dialog {
  kind: "part" | "item" | "tool";
  id: string | null;
}

export function PartsTab({ warnings, focus }: { warnings: Count[]; focus: string | null }) {
  const { t } = useTranslation();
  const { draft, edit, components, files, view } = useEditor();
  const [dialog, setDialog] = useState<Dialog | null>(null);
  const [naming, setNaming] = useState<DraftItem | null>(null);
  const { can } = useAuth();
  const [removing, setRemoving] = useState<{ kind: "part" | "item"; id: string; name: string; steps: string[] } | null>(null);
  const order = new Map(view.steps.map((s, i) => [s.id, i + 1]));
  const numbers = (ids: string[]) => ids.map((id) => order.get(id)).join(", ");

  const screws = draft.items.filter((i) => i.hardware_id != null);
  const others = draft.items.filter((i) => i.hardware_id == null);

  const countFix = (id: string) => {
    const warning = warnings.find(
      (w) => (w.code === "item_count" && w.where.item === id) || (w.code === "part_count" && w.where.part === id),
    );
    if (!warning) return null;
    return (
      <span className="flex flex-wrap items-center gap-x-2 gap-y-0.5 text-xs text-amber-500">
        {t(warning.code === "item_count" ? "guideEditor.stepsUse" : "guideEditor.assemblyPlaces", { n: warning.used })}
        <Button type="button" variant="outline" size="xs" className="text-foreground" disabled={!warning.used} onClick={() => edit((d) => applyCount(d, warning))}>
          {t("guideEditor.use", { n: warning.used })}
        </Button>
      </span>
    );
  };

  /** Asks first when steps would lose it. */
  function remove(kind: Dialog["kind"], id: string, name: string) {
    const steps =
      kind === "tool"
        ? []
        : view.steps.filter((s) =>
            kind === "part" ? s.parts.some((u) => u.part === id) : s.hardware.some((u) => u.item === id),
          );
    if (kind === "tool" || !steps.length) return edit((d) => removeEntry(d, `${kind}s`, id));
    setRemoving({ kind, id, name, steps: steps.map((s) => `${order.get(s.id)} ${s.title || t("guideEditor.untitled")}`) });
  }

  const menu = (kind: Dialog["kind"], id: string, name: string, more: { id: string; label: string; onSelect: () => void }[] = []) => (
    <OverflowMenu
      ariaLabel={t("common.moreActionsFor", { name })}
      groups={[
        {
          items: [
            { id: "edit", label: t("common.edit"), onSelect: () => setDialog({ kind, id }) },
            ...more,
            {
              id: "delete",
              label: t("common.delete"),
              destructive: true,
              onSelect: () => remove(kind, id, name),
            },
          ],
        },
      ]}
    />
  );

  /** The same part listed once more, for a maker no line of it names. */
  const another = (item: DraftItem) => {
    // With no maker there is no Maker control: this is where the first is named.
    if (item.hardware && !item.hardware.sources.length) {
      return can("inventory:write") ? [{ id: "maker", label: t("guideEditor.addMaker"), onSelect: () => setNaming(item) }] : [];
    }
    const taken = new Set(draft.items.filter((i) => i.hardware_id === item.hardware_id).map((i) => i.source_id ?? null));
    const source = item.hardware?.sources.find((s) => !taken.has(s.id));
    if (!source) return [];
    return [
      {
        id: "maker",
        label: t("guideEditor.anotherMaker"),
        onSelect: () =>
          edit((d) => upsert(d, "items", { ...item, id: newId(d, "item"), quantity: 1, source_id: source.id, source })),
      },
    ];
  };

  const download = (item: DraftItem) => {
    const hardware = item.hardware;
    const cad = drawnCad(hardware, item.source_id);
    if (!hardware || !cad) return [];
    return [
      {
        id: "cad",
        label: t("hardwarePage.downloadCad"),
        onSelect: () => {
          // A link with `download` leaves the page, and its unsaved edits, alone.
          const link = document.createElement("a");
          link.href = fileUrl(hardware.id, cad.file_id);
          link.download = cad.name;
          link.click();
        },
      },
    ];
  };

  const itemRow = (item: DraftItem) => {
    const name = itemName(item);
    const details = item.details || item.hardware?.standard || item.notes || item.url;
    const used = view.steps.filter((s) => s.hardware.some((u) => u.item === item.id));
    const sources = item.hardware?.sources ?? [];
    const set = (patch: Partial<DraftItem>, key: string) =>
      edit((d) => upsert(d, "items", { ...item, ...patch }), `${key}:${item.id}`);
    return (
      <Line key={item.id} focused={focus === item.id}>
        <span className="min-w-0 break-words">
          {name}
          <span className="block text-xs text-muted-foreground md:hidden">{details}</span>
          <span className="md:hidden">{countFix(item.id)}</span>
          {sources.length > 0 && (
            <label className="mt-1 flex items-center gap-2 text-xs text-muted-foreground">
              {t("hardwarePage.field.maker")}
              <MakerSelect
                aria-label={t("guideEditor.makerOf", { name })}
                className="h-7 text-foreground"
                sources={sources}
                value={item.source_id ?? null}
                onChange={(source_id) => set({ source_id, source: sources.find((x) => x.id === source_id) ?? null }, "maker")}
              />
            </label>
          )}
        </span>
        <span className={cn(WIDE, "min-w-0 break-words text-muted-foreground")}>
          {details}
          {countFix(item.id)}
        </span>
        <span className={cn(WIDE, "text-muted-foreground tabular-nums")}>{numbers(used.map((s) => s.id))}</span>
        <NumberInput
          aria-label={t("guideEditor.quantityOf", { name })}
          aria-invalid={warnings.some((w) => w.code === "item_count" && w.where.item === item.id) || undefined}
          min={0.001}
          max={100000}
          unit={item.unit ?? undefined}
          value={item.quantity}
          onValue={(n) => n !== null && set({ quantity: n }, "qty")}
        />
        <NumberInput
          className={WIDE}
          aria-label={t("guideEditor.costOf", { name })}
          placeholder="0.00"
          optional
          max={1e6}
          value={item.unit_cost}
          onValue={(unit_cost) => set({ unit_cost }, "cost")}
        />
        {menu("item", item.id, itemLabel(item), [...download(item), ...another(item)])}
      </Line>
    );
  };

  const header = (
    <div role="row" className={cn(COLUMNS, "h-9 border-b border-border text-xs font-medium text-muted-foreground")}>
      <span>{t("guideEditor.item")}</span>
      <span className={WIDE}>{t("guideEditor.details")}</span>
      <span className={WIDE}>{t("guideEditor.steps")}</span>
      <span className="text-right">{t("guideEditor.quantity")}</span>
      <span className={cn(WIDE, "text-right")}>{t("guideEditor.unitCost")}</span>
      <span />
    </div>
  );

  return (
    <div className="mx-auto w-full max-w-6xl space-y-6 p-3 md:p-5">
      <Group
        title={t("guideEditor.printedParts")}
        header={header}
        actions={
          <>
            <Button
              type="button"
              variant="outline"
              disabled={!components.length}
              onClick={() => {
                const { added } = fillFromAssembly(draft, components);
                edit((d) => fillFromAssembly(d, components).draft);
                toast.message(added ? t("guideEditor.filled", { count: added }) : t("guideEditor.nothingToFill"));
              }}
            >
              <RotateCcwIcon />
              {t("guideEditor.fill")}
            </Button>
            <Button type="button" variant="outline" onClick={() => setDialog({ kind: "part", id: null })}>
              <PlusIcon />
              {t("common.add")}
            </Button>
          </>
        }
      >
        {draft.parts.map((part) => {
          const file = part.ref.path + (part.ref.part ? ` · ${part.ref.part}` : "");
          const details = [file, part.material, part.color].filter(Boolean).join(" · ");
          return (
            <Line key={part.id} focused={focus === part.id}>
              <span className="min-w-0 break-words">
                {part.name}
                <span className="block text-xs text-muted-foreground md:hidden">{details}</span>
                <span className="md:hidden">{countFix(part.id)}</span>
              </span>
              <span className={cn(WIDE, "min-w-0 break-words text-muted-foreground")}>
                {details}
                {countFix(part.id)}
              </span>
              <span className={cn(WIDE, "text-muted-foreground tabular-nums")}>
                {numbers(stepsUsing(view, part, components).map((s) => s.id))}
              </span>
              <NumberInput
                aria-label={t("guideEditor.quantityOf", { name: part.name })}
                aria-invalid={warnings.some((w) => w.code === "part_count" && w.where.part === part.id) || undefined}
                integer
                min={1}
                max={10000}
                value={part.quantity}
                onValue={(n) => n !== null && edit((d) => upsert(d, "parts", { ...part, quantity: n }), `qty:${part.id}`)}
              />
              <span className={cn(WIDE, "text-right text-muted-foreground")}>–</span>
              {menu("part", part.id, part.name)}
            </Line>
          );
        })}
      </Group>

      <Group
        title={t("guideEditor.otherParts")}
        header={header}
        actions={
          <Button type="button" variant="outline" onClick={() => setDialog({ kind: "item", id: null })}>
            <PlusIcon />
            {t("common.add")}
          </Button>
        }
      >
        {others.map(itemRow)}
      </Group>

      <Group
        title={t("guideEditor.screws")}
        header={header}
        actions={
          <HardwarePicker
            onPick={(hw) => edit((d) => upsert(d, "items", itemFor(d, hw)))}
            onCustom={() => setDialog({ kind: "item", id: null })}
          />
        }
      >
        {screws.map(itemRow)}
      </Group>

      <Group
        title={t("guideEditor.tools")}
        header={
          <div role="row" className={cn(COLUMNS, "h-9 border-b border-border text-xs font-medium text-muted-foreground")}>
            <span>{t("guideEditor.item")}</span>
            <span className={cn(WIDE, "col-span-4")}>{t("guideEditor.usedFor")}</span>
            <span className="md:hidden" />
          </div>
        }
        actions={
          <Button type="button" variant="outline" onClick={() => setDialog({ kind: "tool", id: null })}>
            <PlusIcon />
            {t("common.add")}
          </Button>
        }
      >
        {draft.tools.map((tool) => (
          <Line key={tool.id} focused={focus === tool.id}>
            <span className="col-span-2 min-w-0 break-words md:col-span-1">
              {tool.name}
              <span className="block text-xs text-muted-foreground md:hidden">{tool.used_for}</span>
            </span>
            <span className={cn(WIDE, "col-span-4 min-w-0 break-words text-muted-foreground")}>{tool.used_for}</span>
            {menu("tool", tool.id, tool.name)}
          </Line>
        ))}
      </Group>

      {removing && (
        <ConfirmDialog
          open
          onOpenChange={(open) => !open && setRemoving(null)}
          title={t("guideEditor.removeTitle", { name: removing.name })}
          description={[
            t("guideEditor.usedBy", { count: removing.steps.length, steps: removing.steps.slice(0, 3).join(", ") }),
            removing.steps.length > 3 ? t("guideEditor.andMore", { n: removing.steps.length - 3 }) : "",
          ].join(" ")}
          confirmLabel={t("common.delete")}
          cancelLabel={t("common.cancel")}
          destructive
          onConfirm={() => edit((d) => removeEntry(d, `${removing.kind}s`, removing.id))}
        />
      )}

      {naming?.hardware && (
        <SourceDialog
          hardwareId={naming.hardware.id}
          source={null}
          onClose={() => setNaming(null)}
          onSaved={(source) =>
            edit((d) => {
              const item = d.items.find((i) => i.id === naming.id);
              if (!item?.hardware) return d;
              const hardware = { ...item.hardware, sources: [...item.hardware.sources.filter((s) => s.id !== source.id), source] };
              return upsert(d, "items", { ...item, hardware, source, source_id: source.id });
            })
          }
        />
      )}

      {dialog && <EntryDialog {...dialog} files={files.map((f) => f.rel_path)} onClose={() => setDialog(null)} />}
    </div>
  );
}

function Group({ title, actions, header, children }: { title: string; actions: ReactNode; header: ReactNode; children: ReactNode[] }) {
  const { t } = useTranslation();
  return (
    <section aria-label={title}>
      <div className="flex flex-wrap items-center justify-between gap-2 pb-2">
        <h2 className="text-base font-semibold">{title}</h2>
        <div className="ml-auto flex gap-2">{actions}</div>
      </div>
      <div className="overflow-hidden rounded-xl border border-border bg-card">
        {header}
        <div className="divide-y divide-border">
          {children.length ? children : <p className="px-3 py-2.5 text-muted-foreground">{t("guideEditor.nothing")}</p>}
        </div>
      </div>
    </section>
  );
}

function Line({ focused, children }: { focused: boolean; children: ReactNode }) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (focused) ref.current?.scrollIntoView?.({ block: "center" });
  }, [focused]);
  return (
    <div ref={ref} role="row" data-focused={focused || undefined} className={cn(COLUMNS, "min-h-12 py-2", focused && "bg-primary/10")}>
      {Array.isArray(children) ? children.map((child, i) => <Fragment key={i}>{child}</Fragment>) : children}
    </div>
  );
}

/** `next`, but for the fields left alone in the form, which stay as they are
 * now: they may have changed since it opened. */
function keep<T extends object>(now: T | undefined, next: T, touched: ReadonlySet<string>): T {
  if (!now) return next;
  const out = { ...next } as Record<string, unknown>;
  for (const [key, value] of Object.entries(now)) if (key !== "id" && !touched.has(key)) out[key] = value;
  return out as T;
}

/** Add or edit what the row itself has no field for. */
function EntryDialog({ kind, id, files, onClose }: Dialog & { files: string[]; onClose: () => void }) {
  const { t } = useTranslation();
  const { draft, edit, components } = useEditor();
  const label = (key: string) => t(`guideEditor.field.${key}`);
  const title = t(`guideEditor.${id ? "edit" : "add"}.${kind}`);
  const text = (key: string, maxLength: number, extra: Partial<Field> = {}): Field => ({
    key,
    label: label(key),
    maxLength,
    ...extra,
  });
  const submitLabel = id ? undefined : t("common.add");

  if (kind === "tool") {
    const old = draft.tools.find((x) => x.id === id);
    return (
      <EditDialog
        title={title}
        submitLabel={submitLabel}
        onClose={onClose}
        fields={[text("name", 200, { required: true }), text("used_for", 500)]}
        initial={{ name: old?.name ?? "", used_for: old?.used_for ?? "" }}
        onSubmit={(v, touched) => {
          if (!v.name.trim()) return t("guideEditor.nameNeeded");
          const tool: GuideTool = { id: old?.id ?? newId(draft, "tool"), name: v.name.trim(), used_for: orNull(v.used_for) };
          edit((d) => upsert(d, "tools", keep(old, tool, touched)));
        }}
      />
    );
  }

  if (kind === "item") {
    const old = draft.items.find((x) => x.id === id);
    const named = !old?.hardware_id;
    return (
      <EditDialog
        title={title}
        submitLabel={submitLabel}
        onClose={onClose}
        fields={[
          text("name", 200, { required: named }),
          text("details", 500),
          text("unit", 20),
          text("unit_cost", 12, { type: "number" }),
          text("url", 2000),
          text("notes", 2000, { type: "textarea" }),
        ]}
        initial={{
          name: old?.name ?? "",
          details: old?.details ?? "",
          unit: old?.unit ?? "",
          unit_cost: old?.unit_cost != null ? String(old.unit_cost) : "",
          url: old?.url ?? "",
          notes: old?.notes ?? "",
        }}
        onSubmit={(v, touched) => {
          if (named && !v.name.trim()) return t("guideEditor.nameNeeded");
          const cost = v.unit_cost.trim() === "" ? null : Number(v.unit_cost);
          if (cost !== null && !(cost >= 0 && cost <= 1e6)) return t("guideEditor.badCost");
          const typed = {
            name: orNull(v.name),
            details: orNull(v.details),
            unit: orNull(v.unit),
            unit_cost: cost,
            url: orNull(v.url),
            notes: orNull(v.notes),
          };
          edit((d) =>
            upsert(
              d,
              "items",
              old ? keep(old, { ...old, ...typed }, touched) : { id: newId(d, "item"), quantity: 1, ...typed },
            ),
          );
        }}
      />
    );
  }

  // A printed part points at a file, or a part of one.
  const old = draft.parts.find((x) => x.id === id);
  const refs = new Map<string, { ref: GuidePart["ref"]; label: string }>();
  for (const c of components) refs.set(refKey(c.ref), { ref: c.ref, label: c.ref.part ? `${c.name} (${c.ref.path})` : c.ref.path });
  for (const path of files) if (/\.(stl|3mf|step|stp|obj)$/i.test(path)) refs.set(refKey({ path }), { ref: { path, part: null }, label: path });
  if (old) refs.set(refKey(old.ref), refs.get(refKey(old.ref)) ?? { ref: old.ref, label: old.ref.path });
  const first = old ? refKey(old.ref) : (refs.keys().next().value ?? "");

  return (
    <EditDialog
      title={title}
      submitLabel={submitLabel}
      onClose={onClose}
      fields={[
        { key: "ref", label: label("ref"), type: "select", options: [...refs].map(([value, r]) => ({ value, label: r.label })) },
        text("name", 200),
        text("material", 100),
        text("color", 100),
        text("print_notes", 2000, { type: "textarea" }),
      ]}
      initial={{
        ref: first,
        name: old?.name ?? "",
        material: old?.material ?? "",
        color: old?.color ?? "",
        print_notes: old?.print_notes ?? "",
      }}
      onSubmit={(v, touched) => {
        const picked = refs.get(v.ref);
        if (!picked) return t("guideEditor.noFiles");
        const fallback = picked.ref.part ?? picked.ref.path.split("/").pop()!.replace(/\.[^.]+$/, "");
        const typed = {
          ref: picked.ref,
          name: v.name.trim() || fallback,
          material: orNull(v.material),
          color: orNull(v.color),
          print_notes: orNull(v.print_notes),
        };
        edit((d) =>
          upsert(
            d,
            "parts",
            old ? keep(old, { ...old, ...typed }, touched) : { id: newId(d, "part"), quantity: 1, ...typed },
          ),
        );
      }}
    />
  );
}
