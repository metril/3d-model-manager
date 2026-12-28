/** The plates that print what is still missing, each sent through the print
 * dialog, and the parts that are not sliced yet. */
import { useMemo, useState } from "react";
import { Link } from "@tanstack/react-router";
import { useTranslation } from "react-i18next";
import { useQueryClient } from "@tanstack/react-query";

import { useAuth } from "@/api/auth";
import { useFeatures } from "@/api/features";
import { buildKey } from "@/api/guideBuild";
import type { FileOut, GuideBuild, GuideOutline, ModelDetail } from "@/api/types";
import { PrintDialog } from "@/components/print/PrintDialog";
import { SliceFileButton } from "@/components/slice/SliceFileButton";
import { isSliceable } from "@/components/slice/sliceable";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { canSliceModel } from "@/components/model-detail/permissions";

/** The queue takes this many copies at once. */
const MAX_COPIES = 50;

interface Plate {
  fileId: number;
  plate: number;
  runs: number;
  parts: string[];
}

/** Name, plate, runs, button. Narrow: plate and runs under the name. */
const COLUMNS = "grid grid-cols-[minmax(0,1fr)_110px] items-center gap-2 @md:grid-cols-[minmax(0,1fr)_3rem_3rem_110px]";

export function PrintRestDialog({
  model,
  guide,
  build,
  onClose,
}: {
  model: ModelDetail;
  guide: GuideOutline;
  build: GuideBuild;
  onClose: () => void;
}) {
  const { t } = useTranslation();
  const auth = useAuth();
  const features = useFeatures();
  const queryClient = useQueryClient();
  // Kept as chosen: a refresh while the print dialog is open must not reset it.
  const [sending, setSending] = useState<{ file: number; format?: string; plate: number; copies: number } | null>(null);
  const files = useMemo(() => new Map(model.current_revision?.files.map((f) => [f.id, f])), [model]);
  const name = (file: FileOut | undefined, id: number) => file?.rel_path.split("/").pop() ?? t("guideBuild.file", { id });

  const plates = new Map<string, Plate>();
  const unsliced: { id: string; name: string; path: string }[] = [];
  for (const part of build.parts) {
    if (part.missing <= 0) continue;
    const listed = guide.parts.find((p) => p.id === part.id);
    if (!listed) continue;
    if (!part.print) {
      unsliced.push({ id: part.id, name: listed.name, path: listed.ref.path });
      continue;
    }
    const { file_id, plate, gives, runs } = part.print;
    const key = `${file_id}:${plate}`;
    const at = plates.get(key) ?? { fileId: file_id, plate, runs: 0, parts: [] };
    at.runs = Math.max(at.runs, runs);
    at.parts.push(t("guideBuild.gives", { name: listed.name, n: gives }));
    plates.set(key, at);
  }
  const canSlice = !!features.data?.slicer_configured && canSliceModel(auth, model);

  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent aria-describedby={undefined} className="max-h-[85svh] overflow-y-auto sm:max-w-xl">
        <DialogHeader>
          <DialogTitle>{t("guideBuild.printRest")}</DialogTitle>
        </DialogHeader>
        <div className="@container min-w-0 space-y-4">
          {plates.size > 0 && (
            <div role="table" aria-label={t("guideBuild.plates")}>
              <div role="row" className={`${COLUMNS} border-b border-border pb-1 text-xs text-muted-foreground`}>
                <span role="columnheader">{t("guideBuild.fileColumn")}</span>
                <span role="columnheader" className="hidden text-right @md:block">{t("guideBuild.plate")}</span>
                <span role="columnheader" className="hidden text-right @md:block">{t("guideBuild.runs")}</span>
                <span role="columnheader" />
              </div>
              {[...plates.entries()].map(([key, p]) => {
                const file = files.get(p.fileId);
                const label = name(file, p.fileId);
                return (
                  <div role="row" key={key} className={`${COLUMNS} border-b border-border/50 py-1 last:border-0`}>
                    <span role="cell" className="min-w-0">
                      <span className="block truncate" title={label}>{label}</span>
                      <span className="block truncate text-xs text-muted-foreground" title={p.parts.join(", ")}>
                        {p.parts.join(", ")}
                      </span>
                      <span className="block truncate text-xs text-muted-foreground @md:hidden">
                        {t("guideBuild.plateRuns", { plate: p.plate, count: p.runs })}
                      </span>
                    </span>
                    <span role="cell" className="hidden text-right tabular-nums @md:block">{p.plate}</span>
                    <span role="cell" className="hidden text-right tabular-nums @md:block">{p.runs}</span>
                    <span role="cell">
                      <Button
                        type="button"
                        variant="outline"
                        className="w-[110px]"
                        aria-label={t("guideBuild.printPlate", { name: label, plate: p.plate })}
                        onClick={() =>
                          setSending({ file: p.fileId, format: file?.format, plate: p.plate, copies: Math.min(p.runs, MAX_COPIES) })
                        }
                      >
                        {t("guideBuild.print")}
                      </Button>
                    </span>
                  </div>
                );
              })}
            </div>
          )}
          {unsliced.length > 0 && (
            <section>
              <h3 className="border-b border-border pb-1 text-xs text-muted-foreground">{t("guideBuild.notSliced")}</h3>
              {unsliced.map((part) => {
                const file = model.current_revision?.files.find((f) => f.rel_path === part.path);
                return (
                  <div key={part.id} className="grid grid-cols-[minmax(0,1fr)_110px] items-center gap-2 border-b border-border/50 py-1 last:border-0">
                    <span className="min-w-0">
                      <span className="block truncate" title={part.name}>{part.name}</span>
                      <span className="block truncate text-xs text-muted-foreground" title={part.path}>{part.path}</span>
                    </span>
                    {canSlice && file && isSliceable(file) ? (
                      <SliceFileButton size="default" className="w-[110px]" file={file} modelSlug={model.slug} />
                    ) : (
                      <Button asChild variant="outline" className="w-[110px]">
                        <Link to="/models/$slug" params={{ slug: model.slug }} onClick={onClose}>
                          {t("guideBuild.files")}
                        </Link>
                      </Button>
                    )}
                  </div>
                );
              })}
            </section>
          )}
          {plates.size + unsliced.length === 0 && <p>{t("guideBuild.nothingLeft")}</p>}
        </div>
        <DialogFooter showCloseButton closeLabel={t("common.close")} />
        {sending && (
          <PrintDialog
            open
            onOpenChange={(open) => {
              if (open) return;
              setSending(null);
              void queryClient.invalidateQueries({ queryKey: buildKey(model.id, guide.revision_id) });
            }}
            source={{ kind: "file", fileId: sending.file, format: sending.format }}
            initialFileId={sending.file}
            initialPlate={sending.plate}
            initialCopies={sending.copies}
          />
        )}
      </DialogContent>
    </Dialog>
  );
}
