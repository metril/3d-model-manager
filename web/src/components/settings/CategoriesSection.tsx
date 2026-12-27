/**
 * Categories CRUD (R13b, Settings -> General): a list plus a side pane to add/edit one (name and
 * a color swatch). A category's `color` is a `TagColor` palette name -- the SAME fixed 10-key
 * palette tags use -- so the pane shows the swatch grid, not a free-form hex input. Delete hides
 * the row and offers Undo; the DELETE only fires when the toast expires.
 */
import { Trash2Icon } from "lucide-react";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { toast } from "sonner";

import { useAuth } from "@/api/auth";
import { useCategories, useCreateCategory, useDeleteCategory, useUpdateCategory } from "@/api/categories";
import { ApiError } from "@/api/client";
import type { CategoryOut, TagColor } from "@/api/types";
import { Button } from "@/components/ui/button";
import { Card, CardAction, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { SettingsCard } from "@/components/ui/settings-card";
import { SettingsRow } from "@/components/ui/settings-row";
import { SidePane } from "@/components/ui/side-pane";
import { Skeleton } from "@/components/ui/skeleton";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { useUndoDelete } from "@/hooks/useUndoDelete";
import { TAG_COLORS, tagColorClass, tagSwatchClass } from "@/lib/tagColors";
import { cn } from "@/lib/utils";

const DEFAULT_COLOR: TagColor = "slate";

/** Palette swatch grid (selected one ringed). */
function CategoryColorGrid({ color, onPick }: { color: TagColor; onPick: (color: TagColor) => void }) {
  const { t } = useTranslation();
  return (
    <div className="flex flex-wrap gap-1.5" role="group" aria-label={t("settingsCategories.colorAria")}>
      {TAG_COLORS.map((option) => (
        <button
          key={option}
          type="button"
          aria-label={t("settingsCategories.colorOption", { color: option })}
          aria-pressed={color === option}
          className={cn("size-5 rounded-full ring-offset-2 ring-offset-background", tagSwatchClass(option), color === option && "ring-2 ring-foreground")}
          onClick={() => onPick(option)}
        />
      ))}
    </div>
  );
}

function CategoryPane({
  target,
  onClose,
  onDelete,
}: {
  /** `"new"` to add, a category to edit, null when closed. */
  target: CategoryOut | "new" | null;
  onClose: () => void;
  onDelete: (category: CategoryOut) => void;
}) {
  const { t } = useTranslation();
  const category = target === "new" || target === null ? undefined : target;
  const isEdit = category !== undefined;
  const [name, setName] = useState(category?.name ?? "");
  const [color, setColor] = useState<TagColor>(category?.color ?? DEFAULT_COLOR);
  const targetKey = target === null ? null : target === "new" ? "new" : target.id;
  const [seedKey, setSeedKey] = useState(targetKey);
  const createCategory = useCreateCategory();
  const updateCategory = useUpdateCategory();
  const mutation = isEdit ? updateCategory : createCategory;
  if (seedKey !== targetKey) {
    setSeedKey(targetKey);
    setName(category?.name ?? "");
    setColor(category?.color ?? DEFAULT_COLOR);
    createCategory.reset();
    updateCategory.reset();
  }

  const baseName = category?.name ?? "";
  const baseColor = category?.color ?? DEFAULT_COLOR;
  const nameChanged = isEdit && name !== baseName;
  const colorChanged = isEdit && color !== baseColor;
  const dirtyCount = Number(name !== baseName) + Number(color !== baseColor);
  const trimmed = name.trim();
  const resetLabel = t("editorPage.reset");

  function save() {
    if (!trimmed) return;
    if (isEdit) updateCategory.mutate({ id: category.id, payload: { name: trimmed, color } }, { onSuccess: onClose });
    else createCategory.mutate({ name: trimmed, color }, { onSuccess: onClose });
  }

  return (
    <SidePane
      open={target !== null}
      onOpenChange={(open) => {
        if (!open) onClose();
      }}
      title={isEdit ? t("settingsCategories.editTitle", { name: category.name }) : t("settingsCategories.addTitle")}
      description={t("settingsCategories.dialogDesc")}
      dirtyCount={dirtyCount}
      alwaysSave={!isEdit}
      saving={mutation.isPending}
      saveDisabled={!trimmed}
      onSave={save}
      onDiscard={() => {
        if (!isEdit) return onClose();
        setName(baseName);
        setColor(baseColor);
      }}
      saveLabel={mutation.isPending ? t("settingsCategories.saving") : isEdit ? t("settingsCategories.saveChanges") : t("settingsCategories.addTitle")}
    >
      <form
        className="space-y-4"
        onSubmit={(e) => {
          e.preventDefault();
          save();
        }}
      >
        <SettingsCard title={t("settingsCategories.paneCategory")}>
          <SettingsRow label={t("settingsCategories.name")} width="full" controlId="category-name" changed={nameChanged} was={baseName} resetLabel={resetLabel} onReset={() => setName(baseName)}>
            {(id) => <Input id={id} value={name} onChange={(event) => setName(event.target.value)} disabled={mutation.isPending} required autoFocus />}
          </SettingsRow>
          <SettingsRow label={t("settingsCategories.color")} width="full" changed={colorChanged} was={baseColor} resetLabel={resetLabel} onReset={() => setColor(baseColor)}>
            <CategoryColorGrid color={color} onPick={setColor} />
          </SettingsRow>
        </SettingsCard>
        {category ? (
          <div className="flex items-center justify-between gap-3 rounded-xl border border-destructive/30 p-3">
            <p className="text-xs text-muted-foreground">
              {category.model_count > 0 ? t("settingsCategories.deleteDesc", { count: category.model_count }) : t("settingsCategories.deleteDescNone")}
            </p>
            <Button
              type="button"
              variant="destructive"
              size="sm"
              onClick={() => {
                onDelete(category);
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
            {mutation.error instanceof ApiError ? mutation.error.detail : t("settingsCategories.saveError")}
          </p>
        ) : null}
      </form>
    </SidePane>
  );
}

function CategoryRow({
  category,
  isAdmin,
  onEdit,
  onDelete,
}: {
  category: CategoryOut;
  isAdmin: boolean;
  onEdit: () => void;
  onDelete: () => void;
}) {
  const { t } = useTranslation();
  return (
    <TableRow>
      <TableCell>
        <span aria-hidden="true" className={cn("inline-block size-3 rounded-full align-middle", tagColorClass(category.color) ?? "bg-muted-foreground")} />
      </TableCell>
      <TableCell className="font-medium text-foreground">{category.name}</TableCell>
      <TableCell className="text-muted-foreground">{category.model_count}</TableCell>
      {isAdmin && (
        <TableCell className="whitespace-normal">
          <div className="flex flex-wrap items-center gap-1.5">
            <Button type="button" size="sm" variant="outline" onClick={onEdit}>
              {t("common.edit")}
            </Button>
            <Button type="button" size="sm" variant="destructive" onClick={onDelete}>
              {t("common.delete")}
            </Button>
          </div>
        </TableCell>
      )}
    </TableRow>
  );
}

export function CategoriesSection() {
  const { t } = useTranslation();
  const categoriesQuery = useCategories();
  const auth = useAuth();
  const canWrite = auth.can("library:write");
  // Editing or deleting a shared category affects everyone, so it is admin-only.
  const isAdmin = auth.can("admin");
  const deleteCategory = useDeleteCategory();
  const [target, setTarget] = useState<CategoryOut | "new" | null>(null);
  const undo = useUndoDelete<number>({
    commit: (ids) => deleteCategory.mutateAsync(ids[0]),
    undoLabel: t("common.undo"),
    onError: (e) => toast.error(e instanceof ApiError ? e.detail : t("settingsCategories.deleteError")),
  });
  const categories = (categoriesQuery.data ?? []).filter((c) => !undo.hidden.has(c.id));

  function remove(category: CategoryOut) {
    const name = category.name;
    undo.remove(
      [category.id],
      category.model_count > 0
        ? t("settingsCategories.deletedToast", { name, count: category.model_count })
        : t("settingsCategories.deletedToastNone", { name }),
    );
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle>{t("settingsCategories.title")}</CardTitle>
        <CardDescription>{t("settingsCategories.desc")}</CardDescription>
        <CardAction>
          <Button type="button" variant="outline" disabled={!canWrite} onClick={() => setTarget("new")}>
            {t("settingsCategories.addTitle")}
          </Button>
        </CardAction>
      </CardHeader>
      <CardContent>
        {categoriesQuery.isLoading ? (
          <Skeleton className="h-24 w-full rounded-lg" />
        ) : categoriesQuery.isError ? (
          <div className="flex flex-col items-center gap-3 rounded-lg border border-dashed py-8 text-center">
            <div className="space-y-1">
              <p className="text-sm font-medium text-foreground">{t("settingsCategories.loadError")}</p>
              <p role="alert" className="text-sm text-muted-foreground">
                {categoriesQuery.error instanceof ApiError ? categoriesQuery.error.detail : t("settingsCategories.genericError")}
              </p>
            </div>
            <Button type="button" size="sm" onClick={() => void categoriesQuery.refetch()}>
              {t("common.retry")}
            </Button>
          </div>
        ) : categories.length === 0 ? (
          <p className="text-sm text-muted-foreground">{t("settingsCategories.empty")}</p>
        ) : (
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead />
                <TableHead>{t("settingsCategories.name")}</TableHead>
                <TableHead>{t("settingsCategories.colModels")}</TableHead>
                {isAdmin && <TableHead>{t("settingsCategories.colActions")}</TableHead>}
              </TableRow>
            </TableHeader>
            <TableBody>
              {categories.map((category) => (
                <CategoryRow key={category.id} category={category} isAdmin={isAdmin} onEdit={() => setTarget(category)} onDelete={() => remove(category)} />
              ))}
            </TableBody>
          </Table>
        )}
      </CardContent>
      <CategoryPane target={target} onClose={() => setTarget(null)} onDelete={remove} />
    </Card>
  );
}
