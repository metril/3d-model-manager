/** The whole guide as a plain page to print: parts lists, then every step with
 * its pictures. The print dialog is offered once all of it is there. */
import { useEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";
import { Link, getRouteApi } from "@tanstack/react-router";
import { ArrowLeftIcon, Loader2Icon, PrinterIcon } from "lucide-react";
import { useTranslation } from "react-i18next";

import { useGuideAllSteps, useGuideOutline } from "@/api/guides";
import { useFeatures } from "@/api/features";
import { useModel } from "@/api/library";
import type { FileOut, GuideOutline, GuideStepFull, ModelDetail } from "@/api/types";
import { GuideNotes } from "@/components/guide/GuideNotes";
import { createPictureQueue, createSettled, type Settled } from "@/components/guide/print/loading";
import { PrintContext } from "@/components/guide/print/context";
import { PrintParts } from "@/components/guide/print/PrintParts";
import { PrintStep } from "@/components/guide/print/PrintStep";
import "@/components/guide/print/print.css";
import { Button } from "@/components/ui/button";
import { QrCode } from "@/components/ui/qr-code";
import { Skeleton } from "@/components/ui/skeleton";
import { useDocumentTitle } from "@/hooks/useDocumentTitle";

const routeApi = getRouteApi("/models/$slug/guide/print");
const NO_FILES: FileOut[] = [];

export function GuidePrintPage() {
  const { slug } = routeApi.useParams();
  const { t } = useTranslation();
  const modelQuery = useModel(slug);
  const model = modelQuery.data;
  const guideQuery = useGuideOutline(model?.current_revision?.id);
  useDocumentTitle(model?.name ?? null);

  if (modelQuery.isLoading || guideQuery.isLoading) return <Skeleton className="m-4 h-64" />;
  const guide = guideQuery.data;
  if (!model || !guide) {
    return (
      <div className="flex flex-col items-start gap-3 p-4 text-sm">
        <p className="text-muted-foreground">
          {modelQuery.isError || guideQuery.isError ? t("guidePage.loadError") : t("guidePage.none")}
        </p>
        <Back slug={slug} />
      </div>
    );
  }
  return <Paper key={guide.revision_id} model={model} guide={guide} />;
}

function Back({ slug }: { slug: string }) {
  const { t } = useTranslation();
  return (
    <Button asChild variant="outline" className="w-[110px]">
      <Link to="/models/$slug/guide" params={{ slug }}>
        <ArrowLeftIcon />
        {t("guidePrint.back")}
      </Link>
    </Button>
  );
}

function Paper({ model, guide }: { model: ModelDetail; guide: GuideOutline }) {
  const { t } = useTranslation();
  const [media] = useState(() => ({ settled: createSettled(), queue: createPictureQueue() }));
  const all = useGuideAllSteps(guide.revision_id, guide);
  const files = model.current_revision?.files ?? NO_FILES;
  const features = useFeatures();
  const address = features.data?.public_url;
  const link = address && `${address}/models/${encodeURIComponent(model.slug)}/guide`;

  const sections = useMemo(() => new Map(guide.sections.map((s) => [s.id, s.title])), [guide.sections]);
  const total = useMemo(() => mediaCount(all.loaded, files), [all.loaded, files]);
  const steps = guide.sections.reduce((sum, s) => sum + s.steps.length, 0);

  return (
    <PrintContext.Provider value={media}>
      <div className="guide-print min-h-svh">
        <Toolbar
          slug={model.slug}
          settled={media.settled}
          loaded={all.loaded.length}
          steps={steps}
          total={total}
          complete={all.complete && !features.isLoading}
          retry={all.isError ? all.retry : null}
        />
        <main className="mx-auto max-w-3xl space-y-4 p-4 print:max-w-none print:p-0">
          <header className="flex items-start gap-4">
            <div className="min-w-0 flex-1">
              <h1 className="text-2xl font-semibold break-words">{model.name}</h1>
              <p className="text-sm text-muted-foreground">{t("guideEditor.chip")}</p>
            </div>
            {link && (
              <figure className="w-28 shrink-0 text-center">
                <QrCode value={link} label={t("guidePrint.qrLabel")} className="size-28" />
                <figcaption className="text-xs text-muted-foreground">{t("guidePrint.qrCaption")}</figcaption>
              </figure>
            )}
          </header>
          <PrintParts guide={guide} />
          {guide.notes.length > 0 && (
            <div className="space-y-3 [&_section]:break-inside-avoid">
              <GuideNotes notes={guide.notes} />
            </div>
          )}
          {all.loaded.map((step, i) => (
            <PrintStep
              key={step.id}
              guide={guide}
              step={step}
              number={i + 1}
              section={all.loaded[i - 1]?.section === step.section ? undefined : sections.get(step.section)}
              files={files}
            />
          ))}
        </main>
      </div>
    </PrintContext.Provider>
  );
}

/** Pictures and photos the loaded steps show. */
function mediaCount(steps: GuideStepFull[], files: FileOut[]) {
  const paths = new Set(files.map((f) => f.rel_path));
  return steps.reduce((sum, s) => sum + s.actions.length + s.photos.filter((p) => paths.has(p.path)).length, 0);
}

/** Longest wait for images inside step text and notes. */
const TEXT_IMAGES_MS = 30_000;

async function restOfPage() {
  await document.fonts?.ready;
  const loading = Array.from(document.querySelectorAll<HTMLImageElement>(".guide-print img")).filter((img) => !img.complete);
  if (!loading.length) return;
  await Promise.race([
    Promise.all(
      loading.map(
        (img) =>
          new Promise((done) => {
            img.addEventListener("load", done, { once: true });
            img.addEventListener("error", done, { once: true });
          }),
      ),
    ),
    new Promise((done) => setTimeout(done, TEXT_IMAGES_MS)),
  ]);
}

/** Screen only: progress, and the print button once everything is in. */
function Toolbar({
  slug,
  settled,
  loaded,
  steps,
  total,
  complete,
  retry,
}: {
  slug: string;
  settled: Settled;
  loaded: number;
  steps: number;
  total: number;
  complete: boolean;
  retry: (() => void) | null;
}) {
  const { t } = useTranslation();
  const count = useSyncExternalStore(settled.subscribe, settled.count);
  const media = complete && count >= total;
  const [ready, setReady] = useState(false);
  const opened = useRef(false);
  useEffect(() => {
    if (!media) return;
    let stale = false;
    void restOfPage().then(() => {
      if (stale) return;
      setReady(true);
      // Offered by itself once; the button does it again.
      if (!opened.current) window.print();
      opened.current = true;
    });
    return () => {
      stale = true;
      setReady(false);
    };
  }, [media]);

  const status = retry
    ? t("guidePage.loadError")
    : ready
      ? t("guidePrint.ready")
      : !complete
        ? t("guidePrint.steps", { n: loaded, total: steps })
        : t("guidePrint.pictures", { n: count, total });

  return (
    <div className="sticky top-0 z-10 flex items-center gap-2 border-b border-border bg-background p-2 print:hidden">
      <Back slug={slug} />
      <p role="status" className="min-w-0 flex-1 truncate text-center text-sm text-muted-foreground tabular-nums">
        {status}
      </p>
      {retry ? (
        <Button type="button" variant="outline" className="w-[110px]" onClick={retry}>
          {t("common.retry")}
        </Button>
      ) : (
        <Button type="button" className="w-[110px]" disabled={!ready} onClick={() => window.print()}>
          {ready ? <PrinterIcon /> : <Loader2Icon className="animate-spin" />}
          {t("guidePrint.print")}
        </Button>
      )}
    </div>
  );
}
