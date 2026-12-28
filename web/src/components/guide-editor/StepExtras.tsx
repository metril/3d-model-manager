/** Under the stage: the step's hardware, warnings and photos. */
import { useRef, useState, type DragEvent } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { Loader2Icon, PlusIcon, TriangleAlertIcon, UploadIcon, XIcon } from "lucide-react";
import { useTranslation } from "react-i18next";
import { toast } from "sonner";

import { DuplicateUploadError, uploadFile } from "@/api/upload";
import type { GuideStep } from "@/api/types";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { cn } from "@/lib/utils";
import { useEditor } from "./context";
import { itemLabel, newId, updateStep } from "./draft";
import { EditDialog, NumberInput } from "./fields";
import { HardwarePicker } from "./HardwarePicker";
import { itemFor, itemIntoStep } from "./items";

/** Name, quantity, remove. */
const COLUMNS = "grid grid-cols-[minmax(0,1fr)_110px_1.75rem] items-center gap-2";

export function StepExtras({ step }: { step: GuideStep }) {
  const { t } = useTranslation();
  const { draft, edit, editStep } = useEditor();
  const set = (change: (s: GuideStep) => Partial<GuideStep>, merge?: string) =>
    edit((d) => updateStep(d, step, (s) => ({ ...s, ...change(s) })), merge && `${merge}:${step.id}`);
  const [custom, setCustom] = useState(false);

  const without = <T,>(list: T[], at: number) => list.filter((_, i) => i !== at);
  const patch = <T,>(list: T[], at: number, next: Partial<T>) => list.map((x, i) => (i === at ? { ...x, ...next } : x));

  // The guide's own parts that this step doesn't use yet.
  const own = [
    ...draft.items
      .filter((i) => !step.hardware.some((u) => u.item === i.id))
      .map((i) => ({
        id: i.id,
        name: itemLabel(i),
        detail: t("guideEditor.inGuide"),
        onPick: () => edit((d) => itemIntoStep(d, step, i)),
      })),
    ...draft.parts
      .filter((p) => !step.parts.some((u) => u.part === p.id))
      .map((p) => ({
        id: p.id,
        name: p.name,
        detail: t("guideEditor.printed"),
        onPick: () => set((s) => ({ parts: [...s.parts, { part: p.id, quantity: 1 }] })),
      })),
  ];

  return (
    <div className="grid grid-cols-1 gap-x-7 gap-y-4 p-4 @xl:grid-cols-2">
      <section aria-label={t("guideEditor.hardware")} className="min-w-0">
        <div className="flex items-center justify-between gap-2 pb-1">
          <h3 className="font-semibold">{t("guideEditor.hardware")}</h3>
          <HardwarePicker
            extra={own}
            onPick={(hw) =>
              // Also after a new catalogue entry was made, which takes a while.
              void editStep(step.id, (d, now) => {
                const item = itemFor(d, hw);
                return now.hardware.some((u) => u.item === item.id) ? d : itemIntoStep(d, now, item);
              }).catch((error: Error) => toast.error(error.message))
            }
            onCustom={() => setCustom(true)}
          />
        </div>
        <ul className="divide-y divide-border border-t border-border">
          {step.hardware.map((use, i) => {
            const item = draft.items.find((x) => x.id === use.item);
            const name = item ? itemLabel(item) : use.item;
            return (
              <li key={`${use.item}:${i}`} className={cn(COLUMNS, "py-2")}>
                <span className="min-w-0 break-words">
                  {name}
                  <Where value={use.where} name={name} onChange={(where) => set((s) => ({ hardware: patch(s.hardware, i, { where }) }), `where${i}`)} />
                </span>
                <NumberInput
                  aria-label={t("guideEditor.quantityOf", { name })}
                  min={0.001}
                  max={100000}
                  unit={item?.unit ?? undefined}
                  value={use.quantity}
                  onValue={(n) => n !== null && set((s) => ({ hardware: patch(s.hardware, i, { quantity: n }) }), `qty${i}`)}
                />
                <Button type="button" variant="ghost" size="icon-sm" aria-label={t("guideEditor.removeNamed", { name })} onClick={() => set((s) => ({ hardware: without(s.hardware, i) }))}>
                  <XIcon />
                </Button>
              </li>
            );
          })}
          {step.parts.map((use, i) => {
            const name = draft.parts.find((x) => x.id === use.part)?.name ?? use.part;
            return (
              <li key={`${use.part}:${i}`} className={cn(COLUMNS, "py-2")}>
                <span className="min-w-0 break-words">
                  {name}
                  <span className="block text-xs text-muted-foreground">{t("guideEditor.printed")}</span>
                </span>
                <NumberInput
                  aria-label={t("guideEditor.quantityOf", { name })}
                  integer
                  min={1}
                  max={10000}
                  value={use.quantity}
                  onValue={(n) => n !== null && set((s) => ({ parts: patch(s.parts, i, { quantity: n }) }), `pqty${i}`)}
                />
                <Button type="button" variant="ghost" size="icon-sm" aria-label={t("guideEditor.removeNamed", { name })} onClick={() => set((s) => ({ parts: without(s.parts, i) }))}>
                  <XIcon />
                </Button>
              </li>
            );
          })}
        </ul>
        {custom && (
          <EditDialog
            title={t("guideEditor.customItem")}
            fields={[{ key: "name", label: t("guideEditor.name"), required: true, maxLength: 200 }]}
            initial={{ name: "" }}
            submitLabel={t("common.add")}
            onClose={() => setCustom(false)}
            onSubmit={({ name }) => {
              if (!name.trim()) return t("guideEditor.nameNeeded");
              edit((d) => itemIntoStep(d, step, { id: newId(d, "item"), name: name.trim(), quantity: 1 }));
            }}
          />
        )}
      </section>

      <div className="min-w-0 space-y-4">
        <section aria-label={t("guideEditor.warnings")}>
          <div className="flex items-center justify-between gap-2 pb-1">
            <h3 className="font-semibold">{t("guideEditor.warnings")}</h3>
            <Button type="button" variant="outline" disabled={step.warnings.length >= 20} onClick={() => set((s) => ({ warnings: [...s.warnings, ""] }))}>
              <PlusIcon />
              {t("common.add")}
            </Button>
          </div>
          <ul className="space-y-1">
            {step.warnings.map((warning, i) => (
              <li key={i} className="grid grid-cols-[1rem_minmax(0,1fr)_1.75rem] items-start gap-2">
                <TriangleAlertIcon className="mt-1.5 size-4 text-amber-500" aria-hidden />
                <textarea
                  aria-label={t("guideEditor.warningNumber", { n: i + 1 })}
                  placeholder={t("guideEditor.warningHint")}
                  maxLength={1000}
                  rows={1}
                  // oxlint-disable-next-line jsx-a11y/no-autofocus -- the one just added
                  autoFocus={warning === ""}
                  value={warning}
                  onChange={(e) =>
                    set((s) => ({ warnings: s.warnings.map((w, k) => (k === i ? e.target.value : w)) }), `warn${i}`)
                  }
                  className="field-sizing-content w-full resize-none rounded-md border border-transparent bg-transparent px-1 py-1 outline-none hover:border-input focus-visible:border-ring focus-visible:ring-2 focus-visible:ring-ring/50"
                />
                <Button type="button" variant="ghost" size="icon-sm" aria-label={t("guideEditor.removeWarning", { n: i + 1 })} onClick={() => set((s) => ({ warnings: without(s.warnings, i) }))}>
                  <XIcon />
                </Button>
              </li>
            ))}
          </ul>
        </section>
        <Photos step={step} />
      </div>
    </div>
  );
}

/** "Where it goes", edited in a popover so the row stays put. */
function Where({ value, name, onChange }: { value?: string | null; name: string; onChange: (value: string | null) => void }) {
  const { t } = useTranslation();
  return (
    <Popover>
      <PopoverTrigger asChild>
        <button
          type="button"
          aria-label={t("guideEditor.whereOf", { name })}
          className="block max-w-full truncate rounded-sm text-left text-xs text-muted-foreground outline-none hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring/50"
        >
          {value || t("guideEditor.addWhere")}
        </button>
      </PopoverTrigger>
      <PopoverContent align="start">
        <Input aria-label={t("guideEditor.whereOf", { name })} placeholder={t("guideEditor.whereHint")} maxLength={500} value={value ?? ""} onChange={(e) => onChange(e.target.value || null)} />
      </PopoverContent>
    </Popover>
  );
}

function Photos({ step }: { step: GuideStep }) {
  const { t } = useTranslation();
  const { model, files, edit, editStep, revisionId } = useEditor();
  const queryClient = useQueryClient();
  const input = useRef<HTMLInputElement>(null);
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const images = files.filter((f) => f.kind === "image");
  const src = (id: number) => `/api/files/${id}/download?inline=1`;

  const attach = (path: string) =>
    editStep(step.id, (d, now) =>
      updateStep(d, now, (s) =>
        s.photos.length >= 20 || s.photos.some((p) => p.path === path) ? s : { ...s, photos: [...s.photos, { path }] },
      ),
    );

  async function upload(list: File[]) {
    const pictures = list.filter((f) => f.type.startsWith("image/"));
    if (!pictures.length) return void toast.error(t("guideEditor.picturesOnly"));
    setOpen(false);
    setBusy(true);
    const taken = new Set(files.map((f) => f.rel_path));
    try {
      for (const file of pictures) {
        let path = `guide/${file.name}`;
        for (let n = 2; taken.has(path); n++) path = `guide/${n}-${file.name}`;
        taken.add(path);
        // Into the newest version: the only one the guide can still be saved to.
        const params = { modelId: model.id, revisionId: model.current_revision?.id ?? revisionId, relPath: path, file };
        try {
          await uploadFile(params);
        } catch (error) {
          // The same picture may well be elsewhere in the library.
          if (!(error instanceof DuplicateUploadError)) throw error;
          await uploadFile({ ...params, allowDuplicate: true });
        }
        await queryClient.invalidateQueries({ queryKey: ["models"] });
        await attach(path);
      }
    } catch (error) {
      toast.error(error instanceof Error ? error.message : t("guideEditor.saveFailed"));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section
      aria-label={t("guideEditor.photos")}
      onDragOver={(e: DragEvent) => e.preventDefault()}
      onDrop={(e: DragEvent) => {
        e.preventDefault();
        void upload([...e.dataTransfer.files]);
      }}
    >
      <div className="flex items-center justify-between gap-2 pb-1">
        <h3 className="font-semibold">{t("guideEditor.photos")}</h3>
        <Popover open={open} onOpenChange={setOpen}>
          <PopoverTrigger asChild>
            <Button type="button" variant="outline" disabled={busy}>
              {busy ? <Loader2Icon className="animate-spin" /> : <PlusIcon />}
              {t("common.add")}
            </Button>
          </PopoverTrigger>
          <PopoverContent align="end" className="w-72">
            <div className="grid max-h-60 grid-cols-3 gap-1 overflow-y-auto">
              {images.map((f) => (
                <button
                  key={f.id}
                  type="button"
                  title={f.rel_path}
                  aria-label={f.rel_path}
                  disabled={step.photos.some((p) => p.path === f.rel_path)}
                  onClick={() => {
                    void attach(f.rel_path);
                    setOpen(false);
                  }}
                  className="rounded-md border border-border outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-40"
                >
                  <img src={src(f.id)} alt="" loading="lazy" className="aspect-square w-full rounded-md object-cover" />
                </button>
              ))}
            </div>
            {images.length === 0 && <p className="text-muted-foreground">{t("guideEditor.noImages")}</p>}
            <Button type="button" variant="outline" onClick={() => input.current?.click()}>
              <UploadIcon />
              {t("guideEditor.upload")}
            </Button>
          </PopoverContent>
        </Popover>
        <input
          ref={input}
          type="file"
          accept="image/*"
          multiple
          hidden
          onChange={(e) => {
            void upload([...(e.target.files ?? [])]);
            e.target.value = "";
          }}
        />
      </div>
      {step.photos.length === 0 ? (
        <p className="text-xs text-muted-foreground">{t("guideEditor.noPhotos")}</p>
      ) : (
        <ul className="space-y-2">
          {step.photos.map((photo, i) => {
            const file = files.find((f) => f.rel_path === photo.path);
            return (
              <li key={`${i}:${photo.path}`} className="grid grid-cols-[3rem_minmax(0,1fr)_1.75rem] items-center gap-2">
                {file ? (
                  <img src={src(file.id)} alt="" className="size-12 rounded-md border border-border object-cover" />
                ) : (
                  <span className="flex size-12 items-center justify-center rounded-md border border-border">
                    <TriangleAlertIcon className="size-4 text-amber-500" />
                  </span>
                )}
                <Input
                  aria-label={t("guideEditor.caption", { name: photo.path })}
                  placeholder={t("guideEditor.captionHint")}
                  maxLength={500}
                  value={photo.caption ?? ""}
                  onChange={(e) =>
                    edit(
                      (d) =>
                        updateStep(d, step, (s) => ({
                          ...s,
                          photos: s.photos.map((p, k) => (k === i ? { ...p, caption: e.target.value || null } : p)),
                        })),
                      `caption:${step.id}:${i}`,
                    )
                  }
                />
                <Button
                  type="button"
                  variant="ghost"
                  size="icon-sm"
                  aria-label={t("guideEditor.removeNamed", { name: photo.path })}
                  onClick={() => edit((d) => updateStep(d, step, (s) => ({ ...s, photos: s.photos.filter((_, k) => k !== i) })))}
                >
                  <XIcon />
                </Button>
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}
