/** The files of a catalogue entry and of its makers, and which of them guides draw. */
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { toast } from "sonner";

import { useAuth } from "@/api/auth";
import { useDeleteFile, usePatchCad } from "@/api/hardware";
import type { HardwareFile, HardwareOut } from "@/api/types";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { Button } from "@/components/ui/button";
import { nativeSelectClass } from "@/components/ui/native-select";
import { ROW_LINE } from "@/components/ui/row-line";
import { humanizeBytes } from "@/lib/format";
import { failure, fileUrl, makerName } from "@/lib/hardware";
import { cn } from "@/lib/utils";
import { FileDrop } from "./FileDrop";
import type { useUploads } from "./uploads";

const DRAWABLE = /\.(stl|3mf|obj|step|stp|iges|igs)$/i;

/** The host of a web address; nothing else is made a link. */
function webHost(url: string | null | undefined) {
  if (!url || !/^https?:\/\//i.test(url)) return null;
  try {
    return new URL(url).hostname;
  } catch {
    return null;
  }
}

/** What an older import stored may be anything. */
function licenceNames(rows: unknown) {
  if (!Array.isArray(rows)) return "";
  return rows
    .map((row: { title?: unknown; name?: unknown } | null) => row?.title || row?.name)
    .filter((said) => typeof said === "string")
    .join(", ");
}

/** Where a file came from and its licence. */
function Credit({ file }: { file: HardwareFile }) {
  const host = webHost(file.source_url);
  const license = file.license || licenceNames(file.licenses);
  if (!host && !license) return null;
  return (
    <span className="text-xs break-words text-muted-foreground">
      {host && (
        <a href={file.source_url!} target="_blank" rel="noopener noreferrer" className="rounded-sm underline underline-offset-2 focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none">
          {host}
        </a>
      )}
      {host && license && " · "}
      {license}
    </span>
  );
}

export function HardwareFiles({
  hardware,
  uploads,
  onView,
}: {
  hardware: HardwareOut;
  uploads: ReturnType<typeof useUploads>;
  onView: (sourceId: number | null) => void;
}) {
  const { t } = useTranslation();
  const { can, data: user } = useAuth();
  const patch = usePatchCad(hardware.id);
  const remove = useDeleteFile(hardware.id);
  const [removing, setRemoving] = useState<HardwareFile | null>(null);
  const [target, setTarget] = useState("");
  const write = can("inventory:write");
  const refused = (error: unknown) => toast.error(failure(error, t("hardwarePage.saveFailed")));

  /** Who the caller may add files to: the entry (null) and makers. */
  const targets: (number | null)[] = write
    ? [
        ...(hardware.can_edit ? [null] : []),
        ...hardware.sources.filter((s) => can("admin") || s.created_by_user_id === user?.id).map((s) => s.id),
      ]
    : [];
  const chosen = targets.find((x) => String(x ?? "") === target) ?? targets[0] ?? null;
  const source = (id: number | null) => hardware.sources.find((s) => s.id === id);
  const holderName = (id: number | null) => (id === null ? t("hardwarePage.allMakers") : makerName(t, source(id)));

  const sending = uploads.queue.filter((x) => x.hardware === hardware.id);
  const add = (files: File[]) => uploads.add(hardware.id, files, chosen);

  return (
    <section aria-label={t("hardwarePage.files")} className="flex min-w-0 flex-col gap-2">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="font-semibold">{t("hardwarePage.files")}</h3>
        <div className="flex flex-wrap gap-2">
          {hardware.files.length > 0 && (
            <Button asChild variant="outline" size="sm" className="w-[110px]">
              <a href={`/api/hardware/${hardware.id}/files.zip`} download>
                {t("hardwarePage.downloadAll")}
              </a>
            </Button>
          )}
          {hardware.shape &&
            (["step", "stl"] as const).map((format) => (
              <Button key={format} asChild variant="outline" size="sm" className="w-[110px]">
                <a href={`/api/hardware/${hardware.id}/shape.${format}`} download aria-describedby="shape-note">
                  {t(format === "step" ? "hardwarePage.shapeStep" : "hardwarePage.shapeStl")}
                </a>
              </Button>
            ))}
        </div>
      </div>
      {hardware.shape && (
        <p id="shape-note" className="text-xs text-muted-foreground">
          {t("hardwarePage.simpleShape")}
        </p>
      )}
      {hardware.files.length === 0 ? (
        <p className="text-muted-foreground">{t("hardwarePage.noFiles")}</p>
      ) : (
        <ul className="border-y border-border">
          {hardware.files.map((file) => {
            const cad = file.source_id === null ? hardware.cad : source(file.source_id)?.cad;
            const drawn = cad?.file_id === file.id ? cad : null;
            const own = targets.includes(file.source_id);
            // A file just chosen: the one drawn before stays until it converts.
            const state = file.cad_state ?? drawn?.state;
            const error = file.cad_error ?? drawn?.error ?? "";
            return (
              <li key={file.id} className={cn(ROW_LINE, "flex flex-col gap-1 py-2")}>
                <span className="min-w-0 break-all">{file.name}</span>
                <span className="text-xs break-words text-muted-foreground">
                  {[humanizeBytes(file.size), hardware.sources.length > 0 && holderName(file.source_id), drawn && t("hardwarePage.drawn")]
                    .filter(Boolean)
                    .join(" · ")}
                </span>
                <Credit file={file} />
                {state && (
                  <span role="status" className={cn("text-xs break-words", state === "failed" && "text-destructive")}>
                    {state === "pending" && t("hardwarePage.converting")}
                    {state === "failed" && t("hardwarePage.convertFailed", { error })}
                    {state === "ready" &&
                      [!drawn?.pose_sure && t("hardwarePage.checkPose"), drawn?.size_differs && t("hardwarePage.sizeDiffers")]
                        .filter(Boolean)
                        .join(" · ")}
                  </span>
                )}
                <span className="flex flex-wrap gap-2">
                  <Button asChild variant="outline" size="sm" className="w-[110px]">
                    <a href={fileUrl(hardware.id, file.id)} download aria-label={t("hardwarePage.downloadNamed", { name: file.name })}>
                      {t("common.download")}
                    </a>
                  </Button>
                  {drawn?.state === "ready" && (
                    <Button type="button" variant="outline" size="sm" className="w-[110px]" onClick={() => onView(file.source_id)}>
                      {t("hardwarePage.view3d")}
                    </Button>
                  )}
                  {own && !drawn && DRAWABLE.test(file.name) && (
                    <Button type="button" variant="outline" size="sm" className="w-[110px]" aria-label={t("hardwarePage.useNamed", { name: file.name })} disabled={patch.isPending} onClick={() => patch.mutate({ file_id: file.id }, { onError: refused })}>
                      {t("hardwarePage.useInGuides")}
                    </Button>
                  )}
                  {own && (
                    <Button type="button" variant="ghost" size="sm" className="w-[110px]" aria-label={t("hardwarePage.removeNamed", { name: file.name })} onClick={() => setRemoving(file)}>
                      {t("common.remove")}
                    </Button>
                  )}
                </span>
              </li>
            );
          })}
        </ul>
      )}
      {targets.length > 0 && (
        <>
          {hardware.sources.length > 0 && (
            <label className="flex items-center gap-2">
              <span className="text-muted-foreground">{t("hardwarePage.filesFor")}</span>
              <select className={cn(nativeSelectClass, "min-w-0 flex-1")} value={String(chosen ?? "")} onChange={(e) => setTarget(e.target.value)}>
                {targets.map((id) => (
                  <option key={id ?? ""} value={String(id ?? "")}>
                    {holderName(id)}
                  </option>
                ))}
              </select>
            </label>
          )}
          <FileDrop onFiles={add} />
          <p className="text-xs text-muted-foreground">{t("hardwarePage.anyoneDownloads")}</p>
        </>
      )}
      {sending.length > 0 && (
        <ul>
          {sending.map((item) => (
            <li key={item.key} className="flex flex-wrap items-center gap-x-2">
              <span className="min-w-0 flex-1 break-all">{item.file.name}</span>
              {item.error ? (
                <>
                  <Button type="button" variant="link" size="xs" onClick={() => uploads.retry(item)}>
                    {t("common.retry")}
                  </Button>
                  <Button type="button" variant="link" size="xs" onClick={() => uploads.dismiss(item.key)}>
                    {t("common.dismiss")}
                  </Button>
                  <span role="alert" className="w-full text-xs break-words text-destructive">
                    {item.error}
                  </span>
                </>
              ) : (
                <span role="status" className="w-10 text-right text-xs tabular-nums">
                  {item.percent}%
                </span>
              )}
            </li>
          ))}
        </ul>
      )}
      {removing && (
        <ConfirmDialog
          open
          onOpenChange={(next) => !next && setRemoving(null)}
          title={t("hardwarePage.removeTitle", { name: removing.name })}
          confirmLabel={t("common.remove")}
          cancelLabel={t("common.cancel")}
          destructive
          onConfirm={() => remove.mutate(removing.id, { onError: refused })}
        />
      )}
    </section>
  );
}
