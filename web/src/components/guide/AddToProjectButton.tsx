/** A guide's parts into one of the person's own projects. */
import { useState, type FormEvent } from "react";
import { Link } from "@tanstack/react-router";
import { FolderKanbanIcon } from "lucide-react";
import { useTranslation } from "react-i18next";

import { useAuth } from "@/api/auth";
import { useAddFromGuide, useCreateProject, useProjects } from "@/api/projects";
import type { GuideOutline, GuideProjectCounts } from "@/api/types";
import { NumberInput, Row } from "@/components/guide-editor/fields";
import { Button } from "@/components/ui/button";
import { DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { FormDialog } from "@/components/ui/form-dialog";
import { Input } from "@/components/ui/input";
import { nativeSelectClass } from "@/components/ui/native-select";
import { can } from "@/lib/permissions";

export function AddToProjectButton({ guide }: { guide: GuideOutline }) {
  const { t } = useTranslation();
  const me = useAuth().data;
  const [open, setOpen] = useState(false);
  if (!can(me, "library:write") || guide.parts.length + guide.items.length === 0) return null;
  return (
    <>
      <Button type="button" variant="outline" size="sm" onClick={() => setOpen(true)}>
        <FolderKanbanIcon />
        {t("guideProject.button")}
      </Button>
      {open && <Dialog revisionId={guide.revision_id} userId={me!.id} onClose={() => setOpen(false)} />}
    </>
  );
}

function Dialog({ revisionId, userId, onClose }: { revisionId: number; userId: number; onClose: () => void }) {
  const { t } = useTranslation();
  const projects = useProjects();
  const create = useCreateProject();
  const add = useAddFromGuide();
  const mine = (projects.data ?? []).filter((p) => p.status !== "archived" && p.created_by_user_id === userId);
  const [choice, setChoice] = useState("");
  const [name, setName] = useState("");
  const [copies, setCopies] = useState<number | null>(1);
  // Made by an attempt whose adding then failed: a retry uses it again.
  const [made, setMade] = useState<number | null>(null);
  const [done, setDone] = useState<(GuideProjectCounts & { project: number }) | null>(null);
  const creating = choice === "new";
  const busy = create.isPending || add.isPending;
  const ready = !busy && copies !== null && (creating ? name.trim() !== "" : choice !== "");

  async function submit(event: FormEvent) {
    event.preventDefault();
    event.stopPropagation();
    if (!ready) return;
    try {
      let project = creating ? made : Number(choice);
      if (project === null) {
        project = (await create.mutateAsync({ name: name.trim() })).id;
        setMade(project);
      }
      const counts = await add.mutateAsync({ projectId: project, revision_id: revisionId, copies: copies! });
      setDone({ ...counts, project });
    } catch {
      // The mutation's own error toast.
    }
  }

  return (
    <FormDialog
      open
      onOpenChange={(open) => !open && onClose()}
      dirty={!done && (choice !== "" || name !== "")}
      busy={busy}
      aria-describedby={undefined}
    >
      <form onSubmit={(e) => void submit(e)} className="grid min-w-0 gap-3">
        <DialogHeader>
          <DialogTitle>{t("guideProject.button")}</DialogTitle>
        </DialogHeader>
        <Row label={t("projects.project")} htmlFor="guide-project">
          <select
            id="guide-project"
            className={`${nativeSelectClass} w-full min-w-0`}
            value={choice}
            disabled={made !== null || busy}
            onChange={(e) => {
              setChoice(e.target.value);
              setDone(null);
            }}
          >
            <option value="">{t("projects.choose")}</option>
            {mine.map((p) => (
              <option key={p.id} value={p.id}>
                {p.name}
              </option>
            ))}
            <option value="new">{t("projects.newOption")}</option>
          </select>
        </Row>
        {creating && (
          <Row label={t("guideProject.name")} htmlFor="guide-project-name">
            <Input
              id="guide-project-name"
              autoFocus
              maxLength={200}
              value={name}
              disabled={made !== null}
              onChange={(e) => setName(e.target.value)}
            />
          </Row>
        )}
        <Row label={t("guideProject.copies")} htmlFor="guide-project-copies">
          <NumberInput
            id="guide-project-copies"
            integer
            min={1}
            max={999}
            value={copies}
            optional
            onValue={(value) => {
              setCopies(value);
              setDone(null);
            }}
          />
        </Row>
        {/* Its line is kept, so the answer moves nothing. */}
        <p role="status" className="min-h-5">
          {done && (
            <>
              {t("guideProject.result", { added: done.added, updated: done.updated, unchanged: done.unchanged })}{" "}
              <Link to="/projects/$id" params={{ id: String(done.project) }} className="text-primary underline">
                {t("guideProject.open")}
              </Link>
            </>
          )}
        </p>
        <DialogFooter showCloseButton closeLabel={t("common.close")}>
          <Button type="submit" disabled={!ready}>
            {t("common.add")}
          </Button>
        </DialogFooter>
      </form>
    </FormDialog>
  );
}
