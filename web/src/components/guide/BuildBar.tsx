/** Copies, how far the build is, and what to do with it. */
import { useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { toast } from "sonner";

import { useAuth } from "@/api/auth";
import { useBuildActions, useGuideBuild } from "@/api/guideBuild";
import { useGuideProgress } from "@/api/guides";
import type { GuideOutline, ModelDetail } from "@/api/types";
import { FinishDialog } from "@/components/guide/FinishDialog";
import { PrintRestDialog } from "@/components/guide/PrintRestDialog";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { useChanged } from "@/hooks/useChanged";

export function BuildBar({ model, guide }: { model: ModelDetail; guide: GuideOutline }) {
  const { t } = useTranslation();
  const { can } = useAuth();
  const query = useGuideBuild(model.id, guide.revision_id);
  const { setCopies, finish, undo, finished } = useBuildActions(model.id, guide.revision_id);
  const build = query.data;
  const [printing, setPrinting] = useState(false);
  const [finishing, setFinishing] = useState(false);

  const [draft, setDraft] = useState("");
  const [saved] = useChanged(build?.copies ?? null);
  if (saved && build) setDraft(String(build.copies));

  function save() {
    if (!build) return;
    const copies = Number(draft);
    if (!Number.isInteger(copies) || copies < 1 || copies > 999) setDraft(String(build.copies));
    else if (copies !== build.copies) setCopies.mutate(copies, { onError: () => setDraft(String(build.copies)) });
  }

  const needed = build?.parts.reduce((sum, p) => sum + p.needed, 0) ?? 0;
  const done = build?.parts.reduce((sum, p) => sum + Math.min(p.done, p.needed), 0) ?? 0;
  const missing = build?.parts.some((p) => p.missing > 0) ?? false;
  const printable = guide.parts.length > 0 && can("printers:print");
  // Finish stays focusable while off, so that focus has a way back to it, and
  // enabled while things save: the click that blurred the field must still land.
  const finishButton = useRef<HTMLButtonElement>(null);
  const stepped = !!useGuideProgress(guide.revision_id).data?.step?.length;
  const empty = !!build && !stepped && !build.parts.some((p) => p.done > 0 || p.ticked) && !build.items.some((i) => i.ticked);
  // The one to take back: this session's, or after a reload the newest while
  // nothing new is begun. One's own finish also says whether stock was taken.
  const last = build?.last_finished;
  const back = build?.id !== null ? null : finished ?? (last?.can_undo && empty ? { id: last.id, stock: false } : null);
  const id = `build-copies-${guide.revision_id}`;

  return (
    <div className="space-y-1">
      <div className="flex flex-col gap-2 @xl:flex-row @xl:items-center">
        <div className="flex min-w-0 flex-1 flex-wrap items-center gap-2 text-sm">
          <label htmlFor={id}>{t("guideBuild.copies")}</label>
          <Input
            id={id}
            type="number"
            inputMode="numeric"
            min={1}
            max={999}
            className="w-[110px]"
            value={draft}
            disabled={!build}
            onChange={(e) => setDraft(e.target.value)}
            onBlur={save}
            onKeyDown={(e) => e.key === "Enter" && save()}
          />
          <span className="min-w-0 flex-1 basis-40 truncate tabular-nums">
            {build && guide.parts.length > 0 && t("guideBuild.printed", { done, count: needed })}
          </span>
        </div>
        <div className="flex flex-wrap gap-2">
          {printable && (
            <Button
              type="button"
              className="w-[110px]"
              disabled={!missing}
              title={build && !missing ? t("guideBuild.nothingLeft") : undefined}
              onClick={() => setPrinting(true)}
            >
              {t("guideBuild.printRest")}
            </Button>
          )}
          <Button
            ref={finishButton}
            type="button"
            variant="outline"
            className="w-[110px] aria-disabled:opacity-50"
            disabled={!build}
            aria-disabled={empty || undefined}
            title={empty ? t("guideBuild.empty") : undefined}
            onClick={() => !empty && setFinishing(true)}
          >
            {t("guideBuild.finish")}
          </Button>
        </div>
      </div>
      {/* Always there, so nothing below moves. */}
      <p role="status" className="flex h-6 min-w-0 items-center gap-2 text-xs text-muted-foreground">
        {query.isError && !build ? (
          <>
            <span className="truncate text-destructive">{t("guideBuild.loadError")}</span>
            <Button type="button" variant="link" size="xs" onClick={() => void query.refetch()}>
              {t("common.retry")}
            </Button>
          </>
        ) : build?.reading ? (
          <span className="truncate">{t("guideBuild.reading")}</span>
        ) : back ? (
          <>
            <span className="truncate">{t(back.stock ? "guideBuild.finishedStock" : "guideBuild.finished")}</span>
            <Button type="button" variant="link" size="xs" onClick={() => {
                const { stock } = back;
                undo.send(back.id, () => toast.success(t(stock ? "guideBuild.stockBack" : "guideBuild.undone")));
                // The button goes away.
                finishButton.current?.focus();
              }}>
              {t("guideBuild.undo")}
            </Button>
          </>
        ) : printable && build && !missing ? (
          <span className="truncate">{t("guideBuild.nothingLeft")}</span>
        ) : empty ? (
          <span className="truncate">{t("guideBuild.empty")}</span>
        ) : null}
      </p>
      {finishing && build && (
        <FinishDialog guide={guide} build={build} finish={finish} onClose={() => setFinishing(false)} />
      )}
      {printing && build && (
        <PrintRestDialog model={model} guide={guide} build={build} onClose={() => setPrinting(false)} />
      )}
    </div>
  );
}
