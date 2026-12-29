/**
 * The Materials page: filament profiles a print can reference in addition to its freeform
 * `filament` text note. A filtered list in the inventory pages' layout with a side pane,
 * but `color` is a free-form hex string previewed with `FilamentChip`'s `normalizeHex` helper.
 * Delete hides the row and offers Undo; the DELETE only fires when the toast expires.
 */
import { PlusIcon, ShapesIcon, StoreIcon, Trash2Icon } from "lucide-react";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { toast } from "sonner";

import { useCreateMaterial, useDeleteMaterial, useMaterials, useUpdateMaterial } from "@/api/materials";
import { useAuth } from "@/api/auth";
import { ApiError } from "@/api/client";
import { canEditItem } from "@/lib/permissions";
import type { MaterialKind, MaterialOut } from "@/api/types";
import { Button } from "@/components/ui/button";
import { FilterSidebar, type SidebarSection } from "@/components/ui/filter-sidebar";
import { ListLayout } from "@/components/ui/list-layout";
import { FilterSelect } from "@/components/ui/filter-select";
import { PageContainer } from "@/components/ui/page-container";
import { normalizeHex } from "@/components/ui/filament-chip";
import { ColorField } from "@/components/ui/color-field";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { SettingsCard } from "@/components/ui/settings-card";
import { SettingsRow } from "@/components/ui/settings-row";
import { SidePane } from "@/components/ui/side-pane";
import { Skeleton } from "@/components/ui/skeleton";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { Textarea } from "@/components/ui/textarea";
import { useUndoDelete } from "@/hooks/useUndoDelete";

const DEFAULT_KIND: MaterialKind = "PLA";

const MATERIAL_KINDS: MaterialKind[] = ["PLA", "PETG", "ABS", "ASA", "TPU", "Resin", "Other"];

interface Draft {
  name: string;
  kind: MaterialKind;
  color: string;
  vendor: string;
  notes: string;
}

const seed = (m?: MaterialOut): Draft => ({
  name: m?.name ?? "",
  kind: (m?.kind as MaterialKind | undefined) ?? DEFAULT_KIND,
  color: m?.color ?? "",
  vendor: m?.vendor ?? "",
  notes: m?.notes ?? "",
});

function MaterialPane({
  target,
  onClose,
  onDelete,
}: {
  /** `"new"` to add, a material to edit, null when closed. */
  target: MaterialOut | "new" | null;
  onClose: () => void;
  onDelete: (material: MaterialOut) => void;
}) {
  const { t } = useTranslation();
  const material = target === "new" || target === null ? undefined : target;
  const isEdit = material !== undefined;
  const [draft, setDraft] = useState<Draft>(() => seed(material));
  const targetKey = target === null ? null : target === "new" ? "new" : target.id;
  const [seedKey, setSeedKey] = useState(targetKey);
  const createMaterial = useCreateMaterial();
  const updateMaterial = useUpdateMaterial();
  const mutation = isEdit ? updateMaterial : createMaterial;
  if (seedKey !== targetKey) {
    setSeedKey(targetKey);
    setDraft(seed(material));
    createMaterial.reset();
    updateMaterial.reset();
  }

  const base = seed(material);
  const changedKey = (k: keyof Draft) => draft[k] !== base[k];
  const dirtyCount = (Object.keys(draft) as (keyof Draft)[]).filter(changedKey).length;
  const trimmed = draft.name.trim();
  const resetLabel = t("editorPage.reset");
  const set = <K extends keyof Draft>(key: K, value: Draft[K]) => setDraft((d) => ({ ...d, [key]: value }));
  const row = (key: keyof Draft) => ({
    changed: isEdit && changedKey(key),
    was: base[key] || "-",
    resetLabel,
    onReset: () => set(key, base[key]),
  });

  function save() {
    if (!trimmed) return;
    const payload = {
      name: trimmed,
      kind: draft.kind,
      color: draft.color.trim() || null,
      vendor: draft.vendor.trim() || null,
      notes: draft.notes.trim() || null,
    };
    if (isEdit) updateMaterial.mutate({ id: material.id, payload }, { onSuccess: onClose });
    else createMaterial.mutate(payload, { onSuccess: onClose });
  }

  return (
    <SidePane
      open={target !== null}
      onOpenChange={(open) => {
        if (!open) onClose();
      }}
      title={isEdit ? t("settingsMaterials.editTitle", { name: material.name }) : t("settingsMaterials.addTitle")}
      description={t("settingsMaterials.dialogDesc")}
      dirtyCount={dirtyCount}
      alwaysSave={!isEdit}
      saving={mutation.isPending}
      saveDisabled={!trimmed}
      onSave={save}
      onDiscard={() => {
        if (!isEdit) return onClose();
        setDraft(base);
      }}
      saveLabel={mutation.isPending ? t("settingsMaterials.saving") : isEdit ? t("settingsMaterials.saveChanges") : t("settingsMaterials.addTitle")}
    >
      <form
        className="space-y-4"
        onSubmit={(e) => {
          e.preventDefault();
          save();
        }}
      >
        <SettingsCard title={t("settingsMaterials.paneMaterial")}>
          <SettingsRow label={t("settingsMaterials.name")} width="full" controlId="material-name" {...row("name")}>
            {(id) => <Input id={id} value={draft.name} onChange={(event) => set("name", event.target.value)} disabled={mutation.isPending} required autoFocus />}
          </SettingsRow>
          <SettingsRow label={t("settingsMaterials.kind")} controlId="material-kind" {...row("kind")}>
            {(id) => (
              <Select aria-label={t("settingsMaterials.kind")} value={draft.kind} onValueChange={(value) => set("kind", value as MaterialKind)}>
                <SelectTrigger id={id} aria-label={t("settingsMaterials.kind")} className="w-full">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {MATERIAL_KINDS.map((option) => (
                    <SelectItem key={option} value={option}>
                      {option}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            )}
          </SettingsRow>
          <SettingsRow label={t("settingsMaterials.color")} controlId="material-color" {...row("color")}>
            {(id) => <ColorField id={id} label={t("settingsMaterials.color")} value={draft.color} onChange={(c) => set("color", c)} disabled={mutation.isPending} className="w-full" />}
          </SettingsRow>
          <SettingsRow label={t("settingsMaterials.vendor")} width="full" controlId="material-vendor" {...row("vendor")}>
            {(id) => <Input id={id} value={draft.vendor} onChange={(event) => set("vendor", event.target.value)} disabled={mutation.isPending} />}
          </SettingsRow>
          <SettingsRow label={t("settingsMaterials.notes")} width="full" controlId="material-notes" {...row("notes")}>
            {(id) => <Textarea id={id} rows={2} value={draft.notes} onChange={(event) => set("notes", event.target.value)} disabled={mutation.isPending} />}
          </SettingsRow>
        </SettingsCard>
        {material ? (
          <div className="flex items-center justify-between gap-3 rounded-xl border border-destructive/30 p-3">
            <p className="text-xs text-muted-foreground">
              {material.print_count > 0 ? t("settingsMaterials.deleteDesc", { count: material.print_count }) : t("settingsMaterials.deleteDescNone")}
            </p>
            <Button
              type="button"
              variant="destructive"
              size="sm"
              onClick={() => {
                onDelete(material);
                onClose();
              }}
            >
              <Trash2Icon className="size-3.5" />
              {t("common.delete")}
            </Button>
          </div>
        ) : null}
        {mutation.isError ? (
          <p role="alert" className="text-sm text-destructive">
            {mutation.error instanceof ApiError ? mutation.error.detail : t("settingsMaterials.saveError")}
          </p>
        ) : null}
      </form>
    </SidePane>
  );
}

function MaterialRow({ material, actions, onEdit, onDelete }: {
  material: MaterialOut;
  /** Whether the table has an actions column (any row is editable). */
  actions: boolean;
  onEdit: () => void;
  onDelete: () => void;
}) {
  const { t } = useTranslation();
  const swatch = normalizeHex(material.color);
  return (
    <TableRow>
      <TableCell className="w-8 pl-4">
        <span aria-hidden="true" className="inline-block size-3 rounded-full border border-border/60 align-middle" style={swatch ? { backgroundColor: swatch } : undefined} />
      </TableCell>
      <TableCell className="font-medium whitespace-normal text-foreground">
        {material.name}
        <span className="block text-xs font-normal text-muted-foreground sm:hidden">
          {[material.kind, material.vendor, t("settingsMaterials.prints", { count: material.print_count })].filter(Boolean).join(" · ")}
        </span>
      </TableCell>
      <TableCell className="text-muted-foreground max-sm:hidden">{material.kind}</TableCell>
      <TableCell className="text-muted-foreground max-sm:hidden">{material.vendor ?? "—"}</TableCell>
      <TableCell className="text-muted-foreground tabular-nums max-sm:hidden">{material.print_count}</TableCell>
      {actions ? (
        <TableCell className="w-px pr-3">
          <div className="flex min-h-7 w-20 flex-col gap-1.5 sm:w-[10.375rem] sm:flex-row">
            {canEditItem(material) ? (
              <>
                <Button type="button" size="sm" variant="outline" className="w-20" onClick={onEdit}>
                  {t("common.edit")}
                </Button>
                <Button type="button" size="sm" variant="destructive" className="w-20" onClick={onDelete}>
                  {t("common.delete")}
                </Button>
              </>
            ) : null}
          </div>
        </TableCell>
      ) : null}
    </TableRow>
  );
}

/** A material with no kind counts as "Other", so the counts add up. */
const kindOf = (m: MaterialOut) => (m.kind as string | null)?.trim() || "Other";

export function MaterialsSection() {
  const { t } = useTranslation();
  const materialsQuery = useMaterials();
  const deleteMaterial = useDeleteMaterial();
  const [target, setTarget] = useState<MaterialOut | "new" | null>(null);
  const [q, setQ] = useState("");
  const [kind, setKind] = useState("");
  const [vendor, setVendor] = useState("");
  const undo = useUndoDelete<number>({
    commit: (ids) => deleteMaterial.mutateAsync(ids[0]),
    undoLabel: t("common.undo"),
    onError: (e) => toast.error(e instanceof ApiError ? e.detail : t("settingsMaterials.deleteError")),
  });
  const all = (materialsQuery.data ?? []).filter((m) => !undo.hidden.has(m.id));
  const { can } = useAuth();
  const needle = q.trim().toLowerCase();
  // Kind counts are what the search and the vendor leave.
  const found = all.filter((m) => (!vendor || m.vendor === vendor) && `${m.name} ${m.vendor ?? ""}`.toLowerCase().includes(needle));
  const materials = found.filter((m) => !kind || kindOf(m) === kind);
  // Kind is free text: the known ones, then whatever else is held.
  const held = new Set([...all.map(kindOf), kind]);
  const others = [...held].filter((k) => k && !(MATERIAL_KINDS as string[]).includes(k)).sort();
  const kinds = [...MATERIAL_KINDS.filter((k) => held.has(k)), ...others];
  const actions = all.some(canEditItem);
  // The chosen vendor stays offered when its last material is gone.
  const vendors = [...new Set([...all.map((m) => m.vendor), vendor].filter((v): v is string => !!v))].sort();
  const filtersOn = [kind, vendor].filter(Boolean).length;

  function remove(material: MaterialOut) {
    const name = material.name;
    undo.remove(
      [material.id],
      material.print_count > 0
        ? t("settingsMaterials.deletedToast", { name, count: material.print_count })
        : t("settingsMaterials.deletedToastNone", { name }),
    );
  }

  const sections: SidebarSection[] = [
    {
      id: "kind", label: t("settingsMaterials.kind"), icon: ShapesIcon,
      children: (
        <FilterSelect
          label={t("settingsMaterials.kind")}
          value={kind}
          onChange={setKind}
          options={[
            ["", `${t("settingsMaterials.anyKind")} (${found.length})`],
            ...kinds.map((k): [string, string] => [k, `${k} (${found.filter((m) => kindOf(m) === k).length})`]),
          ]}
        />
      ),
    },
    {
      id: "vendor", label: t("settingsMaterials.vendor"), icon: StoreIcon,
      children: <FilterSelect label={t("settingsMaterials.vendor")} value={vendor} onChange={setVendor} options={[["", t("settingsMaterials.anyVendor")], ...vendors.map((v): [string, string] => [v, v])]} />,
    },
  ];

  return (
    <PageContainer width="default">
      <div className="min-w-0">
        <h1 className="text-2xl font-semibold tracking-tight text-foreground">{t("settingsMaterials.title")}</h1>
        <p className="text-sm text-muted-foreground">{t("settingsMaterials.desc")}</p>
      </div>
      <ListLayout
        filtersOn={filtersOn}
        sidebar={(prefs, className) => (
          <FilterSidebar title={t("library.filters")} fields filtersOn={filtersOn} sections={sections} prefs={prefs} ariaLabel={t("library.filters")} collapseLabel={t("library.collapseFilters")} expandLabel={t("library.expandFilters")} resizeLabel={t("library.resizeFilters")} className={className} />
        )}
        prefsKey="tdmm.materials.filters"
        search={q}
        onSearch={setQ}
        searchLabel={t("settingsMaterials.search")}
        placeholder={t("settingsMaterials.searchPlaceholder")}
        actions={
          can("inventory:write") ? (
            <Button type="button" onClick={() => setTarget("new")}>
              <PlusIcon /> {t("settingsMaterials.addTitle")}
            </Button>
          ) : null
        }
        header={
          <div className="flex h-12 items-center rounded-t-xl border bg-card px-3 sm:px-4">
            <p role="status" className="text-sm font-semibold tabular-nums">{materialsQuery.data ? t("settingsMaterials.count", { count: materials.length }) : ""}</p>
          </div>
        }
      >
        {materialsQuery.isLoading ? (
          <Skeleton className="h-24 w-full rounded-lg" />
        ) : materialsQuery.isError ? (
          <div className="flex flex-col items-center gap-3 px-4 py-8 text-center">
            <div className="space-y-1">
              <p className="text-sm font-medium text-foreground">{t("settingsMaterials.loadError")}</p>
              <p role="alert" className="text-sm text-muted-foreground">
                {materialsQuery.error instanceof ApiError ? materialsQuery.error.detail : t("settingsMaterials.genericError")}
              </p>
            </div>
            <Button type="button" size="sm" onClick={() => void materialsQuery.refetch()}>
              {t("common.retry")}
            </Button>
          </div>
        ) : materials.length === 0 ? (
          <p className="py-6 text-center text-muted-foreground">{t(all.length ? "settingsMaterials.noMatch" : "settingsMaterials.empty")}</p>
        ) : (
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead className="w-8 pl-4" />
                <TableHead>{t("settingsMaterials.name")}</TableHead>
                <TableHead className="max-sm:hidden">{t("settingsMaterials.kind")}</TableHead>
                <TableHead className="max-sm:hidden">{t("settingsMaterials.vendor")}</TableHead>
                <TableHead className="max-sm:hidden">{t("settingsMaterials.colPrints")}</TableHead>
                {actions ? <TableHead className="pr-3">{t("settingsMaterials.colActions")}</TableHead> : null}
              </TableRow>
            </TableHeader>
            <TableBody>
              {materials.map((material) => (
                <MaterialRow key={material.id} material={material} actions={actions} onEdit={() => setTarget(material)} onDelete={() => remove(material)} />
              ))}
            </TableBody>
          </Table>
        )}
      </ListLayout>
      <MaterialPane target={target} onClose={() => setTarget(null)} onDelete={remove} />
    </PageContainer>
  );
}
