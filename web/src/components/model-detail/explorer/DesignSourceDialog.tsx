import { useId, useState, type FormEvent, type ReactNode } from "react";
import { PlusIcon, XIcon } from "lucide-react";
import { useTranslation } from "react-i18next";

import { ApiError } from "@/api/client";
import {
  UNITS,
  useCanEditSource,
  useDesignSource,
  useLinkParts,
  useSaveDesignSource,
  type DesignSource,
  type PartSummary,
} from "@/api/designSources";
import type { FileOut, ModelDetail } from "@/api/types";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { DesignSourceDetails } from "@/components/model-detail/explorer/DesignSourceDetails";
import { formError, rowId, toFields, toForm, type FormState, type PairRow } from "@/components/model-detail/explorer/designSourceForm";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { FormDialog } from "@/components/ui/form-dialog";
import { Input } from "@/components/ui/input";
import { nativeSelectClass } from "@/components/ui/native-select";
import { ROW_LINE } from "@/components/ui/row-line";
import { Textarea } from "@/components/ui/textarea";
import { cn } from "@/lib/utils";

interface Props {
  file: FileOut;
  model: ModelDetail;
  onClose: () => void;
}

const CONTENT = "flex max-h-[calc(100dvh-2rem)] flex-col sm:max-w-xl";
/** Two inputs, a fixed middle column and the remove button, shared by every repeated row. */
const ROW = "grid grid-cols-[minmax(0,1fr)_minmax(0,7rem)_1.75rem] items-center gap-2";

function Header({ file }: { file: FileOut }) {
  const { t } = useTranslation();
  return (
    <DialogHeader>
      <DialogTitle>{t("designSource.title")}</DialogTitle>
      <DialogDescription className="font-mono text-xs [overflow-wrap:anywhere]">{file.rel_path}</DialogDescription>
    </DialogHeader>
  );
}

/** The form for people who may edit the model; read-only details for everyone else.
 * Mount it only while open. */
export function DesignSourceDialog({ file, model, onClose }: Props) {
  const { t } = useTranslation();
  const canEdit = useCanEditSource(model);
  const query = useDesignSource(file.id);
  // Bumped by "Reload": remounts the form on what is saved now.
  const [generation, setGeneration] = useState(0);

  if (query.isFetchedAfterMount && query.data !== undefined && canEdit) {
    return (
      <SourceForm
        key={generation}
        file={file}
        model={model}
        initial={query.data}
        onClose={onClose}
        onReload={async () => {
          const result = await query.refetch();
          if (!result.isError) setGeneration((g) => g + 1);
        }}
      />
    );
  }
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className={CONTENT}>
        <Header file={file} />
        <div className="min-h-0 overflow-y-auto">
          {query.isError ? (
            <p role="alert" className="text-destructive">{t("designSource.loadFailed")}</p>
          ) : !query.isFetchedAfterMount ? (
            <p className="text-muted-foreground">{t("designSource.loading")}</p>
          ) : query.data ? (
            <DesignSourceDetails source={query.data} model={model} />
          ) : (
            <p className="text-muted-foreground">{t("designSource.none")}</p>
          )}
        </div>
      </DialogContent>
    </Dialog>
  );
}

function Row({ label, htmlFor, children }: { label: string; htmlFor?: string; children: ReactNode }) {
  const Label = htmlFor ? "label" : "div";
  return (
    <div className={`grid gap-x-3 gap-y-1 py-1.5 sm:grid-cols-[9rem_minmax(0,1fr)] ${ROW_LINE}`}>
      <Label htmlFor={htmlFor} className="pt-1.5 text-[13px]">{label}</Label>
      <div className="min-w-0">{children}</div>
    </div>
  );
}

function RemoveButton({ label, onClick }: { label: string; onClick: () => void }) {
  return (
    <Button type="button" variant="ghost" size="icon-sm" aria-label={label} title={label} onClick={onClick}>
      <XIcon className="size-4" />
    </Button>
  );
}

function AddButton({ children, onClick }: { children: ReactNode; onClick: () => void }) {
  return (
    <Button type="button" variant="ghost" size="sm" className="justify-self-start text-primary" onClick={onClick}>
      <PlusIcon className="size-3.5" />
      {children}
    </Button>
  );
}

function Pairs({
  rows,
  onChange,
  nameLabel,
  valueLabel,
  addLabel,
}: {
  rows: PairRow[];
  onChange: (rows: PairRow[]) => void;
  nameLabel: string;
  valueLabel: string;
  addLabel: string;
}) {
  const { t } = useTranslation();
  const set = (id: number, patch: Partial<PairRow>) => onChange(rows.map((r) => (r.id === id ? { ...r, ...patch } : r)));
  return (
    <div className="grid gap-1.5">
      {rows.map((row) => (
        <div key={row.id} className={ROW}>
          <Input aria-label={nameLabel} className="font-mono text-xs" maxLength={64} value={row.name} onChange={(e) => set(row.id, { name: e.target.value })} />
          <Input aria-label={valueLabel} className="font-mono text-xs" maxLength={2000} value={row.value} onChange={(e) => set(row.id, { value: e.target.value })} />
          <RemoveButton label={row.name ? t("designSource.remove", { name: row.name }) : t("designSource.removeRow")} onClick={() => onChange(rows.filter((r) => r.id !== row.id))} />
        </div>
      ))}
      <AddButton onClick={() => onChange([...rows, { id: rowId(), name: "", value: "" }])}>{addLabel}</AddButton>
    </div>
  );
}

function SourceForm({
  file,
  model,
  initial,
  onClose,
  onReload,
}: Props & { initial: DesignSource | null; onReload: () => Promise<void> }) {
  const { t } = useTranslation();
  const id = useId();
  // Taken once: later refetches must not replace what is being typed.
  const [loaded] = useState(initial);
  const [start] = useState(() => toForm(loaded));
  const [form, setForm] = useState<FormState>(start);
  const [confirmUnmark, setConfirmUnmark] = useState(false);
  const save = useSaveDesignSource(model.slug, file.id);

  const version = loaded?.version ?? null;
  const set = (patch: Partial<FormState>) => setForm((f) => ({ ...f, ...patch }));
  const dirty = JSON.stringify(toFields(form)) !== JSON.stringify(toFields(start));
  const invalid = formError(form);
  const conflict = save.error instanceof ApiError && save.error.status === 412;
  const failure = save.error && !conflict ? (save.error instanceof ApiError ? save.error.detail : t("designSource.saveFailed")) : null;

  const files = (model.current_revision?.files ?? []).filter((f) => f.id !== file.id);
  const fileAt = (path: string) => files.find((f) => f.rel_path === path);
  const parts = useLinkParts(form.links.flatMap((l) => {
    const target = fileAt(l.path);
    return target ? [{ hash: target.blob_hash, format: target.format }] : [];
  }));
  const partsOf = (path: string): PartSummary[] => parts.get(fileAt(path)?.blob_hash ?? "") ?? [];
  const setLink = (rowKey: number, patch: { path?: string; part?: string }) =>
    set({ links: form.links.map((l) => (l.id === rowKey ? { ...l, ...patch } : l)) });

  const write = (fields: ReturnType<typeof toFields> | null) => save.mutate({ fields, version }, { onSuccess: onClose });
  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (!invalid && !conflict && !save.isPending) write(toFields(form));
  };

  return (
    <FormDialog open onOpenChange={(open) => !open && onClose()} dirty={dirty} busy={save.isPending} className={CONTENT}>
      <Header file={file} />
      <form className="flex min-h-0 flex-col gap-4" onSubmit={submit}>
        <div className="-mx-4 min-h-0 overflow-y-auto px-4">
          <Row label={t("designSource.tool")} htmlFor={`${id}-tool`}>
            <div className="grid grid-cols-[minmax(0,1fr)_auto_minmax(0,7rem)] items-center gap-2">
              <Input id={`${id}-tool`} maxLength={100} value={form.tool} onChange={(e) => set({ tool: e.target.value })} />
              <label htmlFor={`${id}-version`} className="text-[13px] text-muted-foreground">{t("designSource.version")}</label>
              <Input id={`${id}-version`} maxLength={50} value={form.toolVersion} onChange={(e) => set({ toolVersion: e.target.value })} />
            </div>
          </Row>
          <Row label={t("designSource.designName")} htmlFor={`${id}-name`}>
            <Input id={`${id}-name`} maxLength={200} value={form.designName} onChange={(e) => set({ designName: e.target.value })} />
          </Row>
          <Row label={t("designSource.link")} htmlFor={`${id}-url`}>
            <Input id={`${id}-url`} inputMode="url" placeholder="https://" maxLength={2000} aria-invalid={invalid === "url"} value={form.url} onChange={(e) => set({ url: e.target.value })} />
          </Row>
          <Row label={t("designSource.units")} htmlFor={`${id}-units`}>
            <select id={`${id}-units`} className={cn(nativeSelectClass, "w-28")} value={form.units} onChange={(e) => set({ units: e.target.value })}>
              <option value="">{t("designSource.unitsNotSet")}</option>
              {UNITS.map((unit) => (
                <option key={unit} value={unit}>{unit}</option>
              ))}
            </select>
          </Row>
          <Row label={t("designSource.parameters")}>
            <Pairs rows={form.parameters} onChange={(parameters) => set({ parameters })} nameLabel={t("designSource.parameterName")} valueLabel={t("designSource.parameterValue")} addLabel={t("designSource.addParameter")} />
          </Row>
          <Row label={t("designSource.links")}>
            <div className="grid gap-1.5">
              {form.links.map((link) => {
                const options = partsOf(link.path);
                return (
                  <div key={link.id} className={ROW}>
                    <select aria-label={t("designSource.linkFile")} className={cn(nativeSelectClass, "min-w-0 font-mono text-xs")} value={link.path} onChange={(e) => setLink(link.id, { path: e.target.value, part: "" })}>
                      <option value="">{t("designSource.chooseFile")}</option>
                      {link.path && !fileAt(link.path) ? <option value={link.path}>{link.path}</option> : null}
                      {files.map((f) => (
                        <option key={f.id} value={f.rel_path}>{f.rel_path}</option>
                      ))}
                    </select>
                    <select aria-label={t("designSource.linkPart")} className={cn(nativeSelectClass, "min-w-0")} value={link.part} disabled={!link.part && options.length === 0} onChange={(e) => setLink(link.id, { part: e.target.value })}>
                      <option value="">{t("designSource.allParts")}</option>
                      {link.part && !options.some((p) => p.key === link.part) ? <option value={link.part}>{link.part}</option> : null}
                      {options.map((p) => (
                        <option key={p.key} value={p.key}>{p.name}</option>
                      ))}
                    </select>
                    <RemoveButton label={link.path ? t("designSource.remove", { name: link.path }) : t("designSource.removeRow")} onClick={() => set({ links: form.links.filter((l) => l.id !== link.id) })} />
                  </div>
                );
              })}
              <AddButton onClick={() => set({ links: [...form.links, { id: rowId(), path: "", part: "" }] })}>{t("designSource.linkAFile")}</AddButton>
            </div>
          </Row>
          <Row label={t("designSource.notes")} htmlFor={`${id}-notes`}>
            <Textarea id={`${id}-notes`} rows={3} maxLength={10000} value={form.notes} onChange={(e) => set({ notes: e.target.value })} />
          </Row>
          <Row label={t("designSource.other")}>
            <Pairs rows={form.extra} onChange={(extra) => set({ extra })} nameLabel={t("designSource.detailName")} valueLabel={t("designSource.detailValue")} addLabel={t("designSource.addDetail")} />
          </Row>
        </div>
        {conflict ? (
          <div role="alert" className="flex items-center gap-3 rounded-lg border border-destructive/40 bg-destructive/10 p-2.5 text-[13px]">
            <span className="min-w-0 flex-1">{t("designSource.conflict")}</span>
            <Button type="button" size="sm" variant="outline" onClick={() => void onReload()}>{t("designSource.reload")}</Button>
          </div>
        ) : null}
        {invalid || failure ? (
          <p role="alert" className="text-[13px] text-destructive [overflow-wrap:anywhere]">
            {invalid ? t(`designSource.error.${invalid}`) : failure}
          </p>
        ) : null}
        <DialogFooter className="flex-row items-center justify-end">
          {loaded ? (
            <Button type="button" variant="ghost" className="mr-auto text-muted-foreground" disabled={save.isPending || conflict} onClick={() => setConfirmUnmark(true)}>
              {t("designSource.unmark")}
            </Button>
          ) : null}
          <Button type="button" variant="outline" disabled={save.isPending} onClick={onClose}>
            {t("common.cancel")}
          </Button>
          <Button type="submit" className="w-20" disabled={save.isPending || conflict || invalid !== null}>
            {save.isPending ? t("designSource.saving") : t("common.save")}
          </Button>
        </DialogFooter>
      </form>
      <ConfirmDialog
        open={confirmUnmark}
        onOpenChange={setConfirmUnmark}
        title={t("designSource.unmarkTitle")}
        description={t("designSource.unmarkDesc")}
        confirmLabel={t("designSource.unmark")}
        destructive
        onConfirm={() => write(null)}
      />
    </FormDialog>
  );
}
