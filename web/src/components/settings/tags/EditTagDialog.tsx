import { useEffect, useState } from "react";
import { Trash2Icon } from "lucide-react";
import { useTranslation } from "react-i18next";
import { toast } from "sonner";

import { ApiError } from "@/api/client";
import { useDeleteTag, useUpdateTag } from "@/api/tags";
import type { TagOut } from "@/api/types";
import { COUNT_COLUMNS, plural, totalOf } from "@/components/settings/tags/tagSort";
import { TagChip } from "@/components/tags/TagChip";
import { TagColorField, TagIconField } from "@/components/tags/TagForm";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { SettingsCard } from "@/components/ui/settings-card";
import { SettingsRow } from "@/components/ui/settings-row";
import { SidePane } from "@/components/ui/side-pane";
import { Textarea } from "@/components/ui/textarea";
import { useUndoDelete } from "@/hooks/useUndoDelete";
import { DEFAULT_TAG_COLOR } from "@/lib/tagColors";

interface Draft {
  name: string;
  color: string | null;
  icon: string | null;
  description: string;
}

const seed = (tag: TagOut): Draft => ({
  name: tag.name,
  color: tag.color ?? DEFAULT_TAG_COLOR,
  icon: tag.icon ?? null,
  description: tag.description ?? "",
});

/**
 * Side pane for one tag: Name, Description, Colour, Icon, Preview, Usage and Delete. Delete hides
 * the tag at once and shows an Undo toast (`onHiddenChange` lets the list hide it meanwhile).
 */
export function EditTagDialog({
  tag,
  onClose,
  onHiddenChange,
}: {
  tag: TagOut | null;
  onClose: () => void;
  onHiddenChange?: (hidden: ReadonlySet<number>) => void;
}) {
  const { t } = useTranslation();
  const updateTag = useUpdateTag();
  const deleteTag = useDeleteTag();
  const [draft, setDraft] = useState<Draft>(() => (tag ? seed(tag) : { name: "", color: null, icon: null, description: "" }));
  const [seedId, setSeedId] = useState<number | null>(tag?.id ?? null);
  if ((tag?.id ?? null) !== seedId) {
    setSeedId(tag?.id ?? null);
    if (tag) setDraft(seed(tag));
  }
  const { reset } = updateTag;
  useEffect(() => {
    if (tag === null) reset();
  }, [tag, reset]);

  const undo = useUndoDelete<number>({
    commit: (ids) => deleteTag.mutateAsync(ids[0]),
    undoLabel: t("common.undo"),
    onError: (e) => toast.error(e instanceof ApiError ? e.detail : t("settings.tags.bulk.error")),
  });
  useEffect(() => {
    onHiddenChange?.(undo.hidden);
  }, [undo.hidden, onHiddenChange]);

  const base = tag ? seed(tag) : null;
  const trimmed = draft.name.trim();
  const changed = {
    name: base !== null && draft.name !== base.name,
    description: base !== null && draft.description !== base.description,
    color: base !== null && draft.color !== base.color,
    icon: base !== null && draft.icon !== base.icon,
  };
  const dirtyCount = Object.values(changed).filter(Boolean).length;
  const reset1 = <K extends keyof Draft>(key: K) => base && setDraft((d) => ({ ...d, [key]: base[key] }));
  const resetLabel = t("editorPage.reset");
  const uses = tag ? totalOf(tag) : 0;

  function save() {
    if (!tag || !trimmed || updateTag.isPending) return;
    updateTag.mutate(
      { id: tag.id, name: trimmed, color: draft.color, icon: draft.icon, description: draft.description.trim() || null },
      {
        onSuccess: () => {
          toast.success(t("settings.tags.saved"));
          onClose();
        },
      },
    );
  }

  function remove() {
    if (!tag) return;
    undo.remove([tag.id], t("settings.tags.deletedToast", { name: tag.name }) + " · " + (uses > 0 ? plural(t, "settings.tags.deletedUses", uses) : t("settings.tags.deleteUnused")));
    onClose();
  }

  return (
    <SidePane
      open={tag !== null}
      onOpenChange={(open) => {
        if (!open) onClose();
      }}
      title={t("settings.tags.editTitle")}
      dirtyCount={dirtyCount}
      saving={updateTag.isPending}
      onSave={save}
      onDiscard={() => base && setDraft(base)}
      saveLabel={t("settings.tags.save")}
    >
      {tag ? (
        <div className="space-y-4">
          <SettingsCard title={t("settings.tags.paneTag")}>
            <SettingsRow label={t("tagForm.name")} width="full" changed={changed.name} was={base?.name} resetLabel={resetLabel} onReset={() => reset1("name")}>
              {(id) => (
                <Input id={id} placeholder={t("tagForm.namePlaceholder")} value={draft.name} onChange={(e) => setDraft((d) => ({ ...d, name: e.target.value }))} />
              )}
            </SettingsRow>
            <SettingsRow
              label={t("tagForm.description")}
              width="full"
              changed={changed.description}
              was={base?.description || "-"}
              resetLabel={resetLabel}
              onReset={() => reset1("description")}
            >
              {(id) => (
                <Textarea id={id} rows={2} placeholder={t("tagForm.descriptionPlaceholder")} value={draft.description} onChange={(e) => setDraft((d) => ({ ...d, description: e.target.value }))} />
              )}
            </SettingsRow>
          </SettingsCard>

          <SettingsCard title={t("tagForm.color")}>
            <SettingsRow label={t("tagForm.color")} width="full" changed={changed.color} was={base?.color} resetLabel={resetLabel} onReset={() => reset1("color")}>
              <TagColorField value={draft.color} onChange={(color) => setDraft((d) => ({ ...d, color }))} />
            </SettingsRow>
          </SettingsCard>

          <SettingsCard title={t("tagForm.icon")}>
            <SettingsRow label={t("tagForm.icon")} width="full" changed={changed.icon} was={base?.icon ?? "-"} resetLabel={resetLabel} onReset={() => reset1("icon")}>
              <TagIconField value={draft.icon} onChange={(icon) => setDraft((d) => ({ ...d, icon }))} />
            </SettingsRow>
          </SettingsCard>

          <SettingsCard title={t("tagForm.preview")}>
            <div className="col-span-2 py-3">
              <TagChip tag={{ name: trimmed || t("tagForm.preview"), color: draft.color, icon: draft.icon, description: null }} />
            </div>
          </SettingsCard>

          <SettingsCard title={t("settings.tags.paneUsage")} description={uses > 0 ? plural(t, "settings.tags.deleteUsed", uses) : t("settings.tags.deleteUnused")}>
            {COUNT_COLUMNS.filter((key) => key !== "total").map((key) => (
              <SettingsRow key={key} label={t(`settings.tags.col.${key}`)}>
                <span className="text-sm tabular-nums">{tag.counts?.[key] ?? 0}</span>
              </SettingsRow>
            ))}
          </SettingsCard>

          <div className="flex items-center justify-between gap-3 rounded-xl border border-destructive/30 p-3">
            <p className="text-xs text-muted-foreground">{uses > 0 ? plural(t, "settings.tags.deletedUses", uses) : t("settings.tags.deleteUnused")}</p>
            <Button type="button" variant="destructive" size="sm" onClick={remove}>
              <Trash2Icon className="size-3.5" />
              {t("settings.tags.delete")}
            </Button>
          </div>

          {updateTag.isError && (
            <p role="alert" className="text-sm text-destructive">
              {updateTag.error instanceof ApiError ? updateTag.error.detail : t("settings.tags.saveError")}
            </p>
          )}
        </div>
      ) : null}
    </SidePane>
  );
}
