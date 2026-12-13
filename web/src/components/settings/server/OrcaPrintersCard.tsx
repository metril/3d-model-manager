import { LoaderCircleIcon } from "lucide-react";
import { useTranslation } from "react-i18next";
import { toast } from "sonner";
import type { ReactNode } from "react";

import { ApiError } from "@/api/client";
import {
  useOrcaSlicerConnection,
  useOrcaSlicerPrinters,
  useReinstallPlugin,
  type OrcaSlicerConnection,
} from "@/api/orcaslicer";
import { useUpdateServerSettings, type ServerSettingsOut } from "@/api/serverSettings";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { FilamentSwatch } from "@/components/ui/filament-swatch";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";

type Tone = "ok" | "idle" | "busy" | "bad";

const DOT: Record<Tone, string> = {
  ok: "bg-success",
  idle: "bg-muted-foreground",
  busy: "bg-warning",
  bad: "bg-destructive",
};

function StatusDot({ tone }: { tone: Tone }) {
  return <span aria-hidden className={`size-2 shrink-0 rounded-full ${DOT[tone]}`} />;
}

/** One label-then-control row; every row shares the same label column. */
function Row({ label, htmlFor, children }: { label: string; htmlFor?: string; children: ReactNode }) {
  return (
    <div className="grid min-h-12 grid-cols-1 items-center gap-x-4 border-t py-2 text-sm sm:grid-cols-[12.5rem_1fr]">
      <Label htmlFor={htmlFor} className="font-normal">
        {label}
      </Label>
      <div className="min-w-0">{children}</div>
    </div>
  );
}

function PluginAbout({ plugin }: { plugin: NonNullable<OrcaSlicerConnection["plugin"]> }) {
  const { t } = useTranslation();
  return (
    <Row label={t("settings.server.orcaPrinters.pluginAbout")}>
      <span className="text-muted-foreground">
        {t("settings.server.orcaPrinters.pluginAboutText", { name: plugin.name, release: plugin.release, license: plugin.license })}{" "}
        <a className="text-foreground underline underline-offset-2" href={plugin.source} target="_blank" rel="noopener noreferrer">
          {t("settings.server.orcaPrinters.pluginSource")}
        </a>
      </span>
    </Row>
  );
}

function PluginRow({ conn }: { conn: OrcaSlicerConnection | undefined }) {
  const { t } = useTranslation();
  const reinstall = useReinstallPlugin();
  const plugin = conn?.plugin;
  const state = plugin?.state ?? "missing";
  const installing = state === "installing" || reinstall.isPending;
  const tone: Tone = state === "installed" ? "ok" : state === "error" ? "bad" : state === "installing" ? "busy" : "idle";
  const text =
    state === "installed"
      ? plugin?.version
        ? t("settings.server.orcaPrinters.installed", { name: plugin.name, release: plugin.release })
        : t("settings.server.orcaPrinters.installedNoVersion")
      : state === "installing"
        ? t("settings.server.orcaPrinters.installing")
        : state === "error"
          ? t("settings.server.orcaPrinters.failed")
          : t("settings.server.orcaPrinters.missing");
  const detail = state === "error" ? plugin?.error : null;
  return (
    <Row label={t("settings.server.orcaPrinters.plugin")}>
      <div className="flex items-center justify-between gap-3">
        <span className="flex min-w-0 items-center gap-2" title={detail ?? undefined}>
          {state === "installing" ? <LoaderCircleIcon aria-hidden className="size-3.5 shrink-0 animate-spin text-muted-foreground" /> : <StatusDot tone={tone} />}
          <span className="truncate" role={state === "error" ? "alert" : undefined}>
            {text}
            {detail ? <span className="text-muted-foreground">: {detail}</span> : null}
          </span>
        </span>
        <Button
          type="button"
          variant="outline"
          size="sm"
          className="w-24 shrink-0"
          disabled={installing}
          onClick={() =>
            reinstall.mutate(undefined, {
              onSuccess: () => toast.success(t("settings.server.orcaPrinters.reinstallQueued")),
              onError: (e) => toast.error(e instanceof ApiError ? e.detail : t("settings.server.saveError")),
            })
          }
        >
          {state === "missing" ? t("settings.server.orcaPrinters.install") : t("settings.server.orcaPrinters.reinstall")}
        </Button>
      </div>
    </Row>
  );
}

/** Which printers OrcaSlicer sees, what's loaded, and the network plugin. */
export function OrcaPrintersCard({ data }: { data: ServerSettingsOut }) {
  const { t } = useTranslation();
  const save = useUpdateServerSettings();
  const on = data.config.orcaslicer_enabled;
  const share = data.config.orcaslicer_share_printers;
  const conn = useOrcaSlicerConnection({ enabled: on });
  const printers = useOrcaSlicerPrinters({ enabled: on });
  if (!on) return null;
  const running = conn.data?.proxy_running ?? false;
  const list = printers.data ?? [];

  return (
    <Card>
      <CardHeader>
        <CardTitle>{t("settings.server.orcaPrinters.title")}</CardTitle>
        <CardDescription>{t("settings.server.orcaPrinters.desc")}</CardDescription>
      </CardHeader>
      <CardContent className="pt-0">
        <Row label={t("settings.server.orcaPrinters.share")} htmlFor="srv-orca-share">
          <Switch
            id="srv-orca-share"
            checked={share}
            disabled={save.isPending}
            onCheckedChange={(v) =>
              save.mutate(
                { orcaslicer_share_printers: v },
                {
                  onSuccess: () => toast.success(t("settings.server.saved")),
                  onError: (e) => toast.error(e instanceof ApiError ? e.detail : t("settings.server.saveError")),
                },
              )
            }
          />
        </Row>
        {share ? (
          <>
            <Row label={t("settings.server.orcaPrinters.printers")}>
              {list.length === 0 ? (
                <span className="text-muted-foreground">{t("settings.server.orcaPrinters.none")}</span>
              ) : (
                <ul className="py-1">
                  {list.map((p) => {
                    const status = !running ? "notRunning" : p.connected ? "connected" : "ready";
                    return (
                      <li key={p.id} className="grid min-h-10 grid-cols-[minmax(0,1fr)_7.5rem] items-center gap-x-3 gap-y-1 py-1 sm:grid-cols-[8rem_1fr_7.5rem]">
                        <span className="truncate">{p.name}</span>
                        <span className="order-last col-span-2 flex flex-wrap gap-1.5 sm:order-none sm:col-span-1" role="img" aria-label={t("settings.server.orcaPrinters.colorsAria")}>
                          {p.colors.map((c, i) => (
                            <FilamentSwatch key={i} color={c} />
                          ))}
                        </span>
                        <span className="flex items-center gap-2 text-muted-foreground">
                          <StatusDot tone={status === "connected" ? "ok" : "idle"} />
                          {t(`settings.server.orcaPrinters.${status}`)}
                        </span>
                      </li>
                    );
                  })}
                </ul>
              )}
            </Row>
            <Row label={t("settings.server.orcaPrinters.onPrint")}>{t("settings.server.orcaPrinters.toReview")}</Row>
            <PluginRow conn={conn.data} />
            {conn.data ? <PluginAbout plugin={conn.data.plugin} /> : null}
          </>
        ) : null}
      </CardContent>
    </Card>
  );
}
