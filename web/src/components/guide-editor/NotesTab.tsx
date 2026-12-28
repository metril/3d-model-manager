import { ArrowDownIcon, ArrowUpIcon, PlusIcon, Trash2Icon } from "lucide-react";
import { useTranslation } from "react-i18next";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { useEditor } from "./context";
import { moved, newId, removeEntry, upsert } from "./draft";

export function NotesTab() {
  const { t } = useTranslation();
  const { draft, edit } = useEditor();
  return (
    <div className="mx-auto w-full max-w-3xl space-y-3 p-3 md:p-5">
      {draft.notes.map((note, i) => (
        <section key={note.id} className="space-y-2 rounded-xl border border-border bg-card p-3">
          <div className="flex items-center gap-1">
            <Input
              aria-label={t("guideEditor.noteTitle")}
              maxLength={200}
              value={note.title}
              onChange={(e) => edit((d) => upsert(d, "notes", { ...note, title: e.target.value }), `note:${note.id}`)}
            />
            {([-1, 1] as const).map((by) => (
              <Button
                key={by}
                type="button"
                variant="ghost"
                size="icon"
                aria-label={t(by < 0 ? "guideEditor.moveUp" : "guideEditor.moveDown")}
                disabled={by < 0 ? i === 0 : i === draft.notes.length - 1}
                onClick={() => edit((d) => ({ ...d, notes: moved(d.notes, i, i + by) }))}
              >
                {by < 0 ? <ArrowUpIcon /> : <ArrowDownIcon />}
              </Button>
            ))}
            <Button type="button" variant="ghost" size="icon" aria-label={t("common.delete")} onClick={() => edit((d) => removeEntry(d, "notes", note.id))}>
              <Trash2Icon />
            </Button>
          </div>
          <Textarea
            aria-label={t("guideEditor.noteText")}
            placeholder={t("guideEditor.markdown")}
            className="min-h-28"
            maxLength={10000}
            value={note.text}
            onChange={(e) => edit((d) => upsert(d, "notes", { ...note, text: e.target.value }), `notetext:${note.id}`)}
          />
        </section>
      ))}
      <Button
        type="button"
        variant="outline"
        disabled={draft.notes.length >= 30}
        onClick={() => edit((d) => upsert(d, "notes", { id: newId(d, "note"), title: t("guideEditor.newNote"), text: "" }))}
      >
        <PlusIcon />
        {t("guideEditor.addNote")}
      </Button>
    </div>
  );
}
