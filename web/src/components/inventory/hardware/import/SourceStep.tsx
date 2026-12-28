/** Where the parts come from: the library of packs or a file; and earlier imports. */
import { useEffect, useRef, useState } from "react";
import { Link } from "@tanstack/react-router";
import { useTranslation } from "react-i18next";
import { toast } from "sonner";

import { useAuth } from "@/api/auth";
import { ApiError } from "@/api/client";
import { useDeleteImport, useFromLibrary, useImports, usePacks, useUpload, RUNNING } from "@/api/hardwareImports";
import { Button } from "@/components/ui/button";
import { Progress } from "@/components/ui/progress";
import { ROW_LINE } from "@/components/ui/row-line";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { failure } from "@/lib/hardware";
import { cn } from "@/lib/utils";
import { FileDrop } from "../FileDrop";
import { packTitle } from "./review";
import { useStepFocus } from "./stepFocus";

/** A small list of the kinds of line the app can read. */
const EXAMPLE = `Item,Size,Length,Qty,Shop,Notes
Socket head screws,M3,8,100,Amazon,
M4x10 button head screw,,,25,,black
Countersunk screw,M3x0.5,10,20,,
Hex bolt,1/4-20,3/4 in,8,hardware store,
Washers,M3,,200,,
Heat set inserts,M3 x 5.7 x 4.6,,100,CNC Kitchen,
Skate bearings,608 2RS 8x22x7,,8,,
`;

function downloadExample() {
  const url = URL.createObjectURL(new Blob([EXAMPLE], { type: "text/csv" }));
  const a = document.createElement("a");
  a.href = url;
  a.download = "hardware-example.csv";
  a.click();
  URL.revokeObjectURL(url);
}

function Library({ onOpen, onClose }: { onOpen: (id: number) => void; onClose: () => void }) {
  const { t } = useTranslation();
  const { can } = useAuth();
  const { query, again } = usePacks();
  const add = useFromLibrary();
  const data = query.data;
  if (query.isLoading) return <p className="text-muted-foreground">{t("hardwareImport.loading")}</p>;
  if (data && !data.enabled)
    return (
      <div className="flex flex-col items-start gap-1">
        <p>{t("hardwareImport.noLibrary")}</p>
        {can("admin") ? (
          <Link to="/settings" search={{ tab: "server" }} className="underline underline-offset-2" onClick={onClose}>
            {t("hardwareImport.setAddress")}
          </Link>
        ) : (
          <p className="text-muted-foreground">{t("hardwareImport.askAdmin")}</p>
        )}
      </div>
    );
  const error = again.error ?? (data ? null : query.error);
  return (
    <div className="flex flex-col gap-2">
      <div className="flex justify-end">
        <Button type="button" variant="outline" size="sm" aria-disabled={again.isPending || undefined} onClick={() => !again.isPending && again.mutate()}>
          {t("hardwareImport.checkAgain")}
        </Button>
      </div>
      {error && (
        <p role="alert" className="text-destructive">
          {error instanceof ApiError && error.status === 503 ? t("hardwareImport.unreachable") : failure(error, t("hardwareImport.loadFailed"))}
        </p>
      )}
      {data && !data.packs.length && <p className="text-muted-foreground">{t("hardwareImport.noPacks")}</p>}
      {data?.packs.length ? (
        <ul className="rounded-lg border border-border bg-card">
          {data.packs.map((p) => {
            const title = p.title ?? p.name;
            const label = !p.installed ? "common.add" : p.installed === p.version ? "hardwareImport.again" : "hardwareImport.update";
            return (
              <li key={p.name} className={cn("flex items-center gap-3 px-3 py-2", ROW_LINE)}>
                <span className="min-w-0 flex-1 break-words">
                  {title}
                  <span className="block text-xs text-muted-foreground">
                    {[
                      p.version,
                      p.parts !== null && t("hardwarePage.parts", { count: p.parts }),
                      p.license ?? t("hardwareImport.noLicence"),
                      p.installed && t("hardwareImport.installed", { version: p.installed }),
                    ]
                      .filter(Boolean)
                      .join(" · ")}
                  </span>
                </span>
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  className="w-[110px] shrink-0"
                  disabled={add.isPending}
                  aria-label={`${t(label)}: ${title}`}
                  onClick={() => add.mutate(p.name, { onSuccess: (r) => onOpen(r.id), onError: (e) => toast.error(failure(e, t("hardwareImport.loadFailed"))) })}
                >
                  {t(label)}
                </Button>
              </li>
            );
          })}
        </ul>
      ) : null}
    </div>
  );
}

function FileSource({ onOpen }: { onOpen: (id: number) => void }) {
  const { t } = useTranslation();
  const upload = useUpload();
  const [sent, setSent] = useState(0);
  return (
    <div className="flex flex-col gap-2">
      <FileDrop
        single
        disabled={upload.isPending}
        onFiles={([file]) => {
          setSent(0);
          upload.mutate({ file, name: file.name, onProgress: setSent }, { onSuccess: (r) => onOpen(r.id) });
        }}
      />
      {/* One line whatever happens, so nothing moves. */}
      <div className="flex min-h-5 items-center gap-2 text-sm">
        {upload.isPending ? (
          <>
            <span className="shrink-0">{t("hardwareImport.sending")}</span>
            <Progress aria-label={t("hardwareImport.sending")} value={sent * 100} />
          </>
        ) : upload.error ? (
          <p role="alert" className="text-destructive">{failure(upload.error, t("hardwarePage.saveFailed"))}</p>
        ) : null}
      </div>
      <p className="text-xs text-muted-foreground">{t("hardwareImport.fileHint")}</p>
      <Button type="button" variant="link" className="self-start px-0" onClick={downloadExample}>
        {t("hardwareImport.example")}
      </Button>
    </div>
  );
}

function Earlier({ onOpen }: { onOpen: (id: number) => void }) {
  const { t } = useTranslation();
  const list = useImports().data ?? [];
  const forget = useDeleteImport();
  if (!list.length) return null;
  return (
    <section aria-label={t("hardwareImport.earlier")} className="flex flex-col gap-1">
      <h3 className="text-sm font-medium">{t("hardwareImport.earlier")}</h3>
      <ul className="rounded-lg border border-border bg-card">
        {list.map((r) => {
          const title = packTitle(r);
          const running = RUNNING.has(r.state);
          return (
            <li key={r.id} className={cn("flex flex-wrap items-center justify-end gap-2 px-3 py-1.5", ROW_LINE)}>
              <span className="min-w-0 flex-1 basis-full break-words sm:basis-0">
                {title}
                <span className="block text-xs text-muted-foreground">
                  {t(`hardwareImport.state.${r.state}`)} · {new Date(r.created_at).toLocaleString()}
                </span>
              </span>
              <Button type="button" variant="outline" size="sm" className="w-[110px] shrink-0" aria-label={`${t("hardwareImport.open")}: ${title}`} onClick={() => onOpen(r.id)}>
                {t("hardwareImport.open")}
              </Button>
              <Button
                type="button"
                variant="ghost"
                size="sm"
                className="w-[110px] shrink-0"
                disabled={running || forget.isPending}
                title={running ? t("hardwareImport.stopFirst") : t("hardwareImport.forgetHint")}
                aria-label={`${t("hardwareImport.forget")}: ${title}`}
                onClick={() => forget.mutate(r.id, { onError: (e) => toast.error(failure(e, t("hardwarePage.saveFailed"))) })}
              >
                {t("hardwareImport.forget")}
              </Button>
            </li>
          );
        })}
      </ul>
    </section>
  );
}

export function SourceStep({ onOpen, onClose }: { onOpen: (id: number) => void; onClose: () => void }) {
  const { t } = useTranslation();
  const [picked, setPicked] = useState<string>();
  const { query } = usePacks();
  // Without a library the file is what works; the library tab still says why.
  const tab = picked ?? (query.data && !query.data.enabled ? "file" : "library");
  // The dialog put the focus on the tab first shown: it goes along when that changes.
  const list = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const at = list.current?.ownerDocument.activeElement;
    if (at && list.current?.contains(at)) list.current.querySelector<HTMLElement>('[aria-selected="true"]')?.focus();
  }, [tab]);
  const step = useStepFocus<HTMLDivElement>("source", '[role="tab"][aria-selected="true"]');
  return (
    <div ref={step} className="flex min-h-0 flex-1 flex-col gap-4 overflow-y-auto">
      <Tabs value={tab} onValueChange={setPicked}>
        <TabsList ref={list} aria-label={t("hardwareImport.from")}>
          <TabsTrigger value="library">{t("hardwareImport.library")}</TabsTrigger>
          <TabsTrigger value="file">{t("hardwareImport.file")}</TabsTrigger>
        </TabsList>
        <TabsContent value="library">
          <Library onOpen={onOpen} onClose={onClose} />
        </TabsContent>
        <TabsContent value="file">
          <FileSource onOpen={onOpen} />
        </TabsContent>
      </Tabs>
      <Earlier onOpen={onOpen} />
    </div>
  );
}
