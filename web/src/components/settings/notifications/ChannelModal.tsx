/** Add/edit a notification channel. Secrets come back as "********" and are kept server-side if echoed. */
import { useTranslation } from "react-i18next";
import { useState } from "react";

import { ApiError } from "@/api/client";
import {
  useCreateChannel,
  useUpdateChannel,
  type NotificationCatalog,
  type NotificationChannel,
} from "@/api/notifications";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { useDiscardGuard } from "@/components/ui/use-discard-guard";
import { ServiceCombobox } from "@/components/ui/entity-combobox";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { nativeSelectClass } from "@/components/ui/native-select";

const MASK = "********";
const SELECT_CLASS = `${nativeSelectClass} w-full`;

interface Props {
  catalog: NotificationCatalog;
  channel?: NotificationChannel;
  onClose: () => void;
}

export function ChannelModal({ catalog, channel, onClose }: Props) {
  const { t } = useTranslation();
  const create = useCreateChannel();
  const update = useUpdateChannel({ silentError: true });
  const [kind, setKind] = useState(channel?.kind ?? catalog.kinds[0]?.kind ?? "");
  const [name, setName] = useState(channel?.name ?? "");
  const [config, setConfig] = useState<Record<string, string>>(channel?.config ?? {});
  const [events, setEvents] = useState<string[]>(channel?.events ?? []);
  const [quiet, setQuiet] = useState(!!channel?.quiet_hours);
  const [qStart, setQStart] = useState(channel?.quiet_hours?.start ?? "22:00");
  const [qEnd, setQEnd] = useState(channel?.quiet_hours?.end ?? "07:00");
  const [qTz, setQTz] = useState(channel?.quiet_hours?.tz ?? "UTC");
  const [digest, setDigest] = useState(channel?.digest_cron ?? "");
  const [photo, setPhoto] = useState(channel?.attach_photo ?? false);

  const snap = () => JSON.stringify([kind, name, config, events, quiet, qStart, qEnd, qTz, digest, photo]);
  const [baseline] = useState(snap);

  const kindDef = catalog.kinds.find((k) => k.kind === kind);
  const pending = create.isPending || update.isPending;
  const error = create.error ?? update.error;
  // A saved secret multiline field is shown empty (never the mask as editable
  // text); leaving it blank sends the mask back, which keeps the stored value.
  const keepsSecret = (f: { name: string; multiline?: boolean; secret: boolean }) =>
    !!channel && !!f.multiline && f.secret && channel.config[f.name] === MASK;
  const effective = (f: { name: string; default: string | null; multiline?: boolean; secret: boolean }) => {
    const v = config[f.name] ?? f.default ?? "";
    if (keepsSecret(f) && (v === "" || v === MASK)) return MASK;
    return v;
  };
  const missing = (kindDef?.fields ?? []).some((f) => f.required && !effective(f).toString().trim());

  const { requestChange, confirm } = useDiscardGuard({
    onOpenChange: (o) => !o && onClose(),
    dirty: snap() !== baseline,
    busy: pending,
  });

  function changeKind(k: string) {
    setKind(k);
    setConfig({});
  }
  function toggleEvent(id: string) {
    setEvents((cur) => (cur.includes(id) ? cur.filter((e) => e !== id) : [...cur, id]));
  }

  function submit(e: React.FormEvent) {
    e.preventDefault();
    if (!kindDef) return;
    const cfg: Record<string, string> = {};
    for (const f of kindDef.fields) {
      const v = effective(f);
      if (v !== "") cfg[f.name] = v;
    }
    const body = {
      name: name.trim(),
      config: cfg,
      events,
      quiet_hours: quiet ? { start: qStart, end: qEnd, tz: qTz.trim() || "UTC" } : null,
      digest_cron: digest.trim() || null,
      attach_photo: kindDef.supports_photo ? photo : false,
    };
    const opts = { onSuccess: onClose };
    if (channel) update.mutate({ id: channel.id, body }, opts);
    else create.mutate({ kind, ...body }, opts);
  }

  return (
    <>
    <Dialog open onOpenChange={requestChange}>
      <DialogContent dismissable={false} className="max-h-[90vh] overflow-y-auto sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>{channel ? t("settingsChannelModal.edit") : t("settingsChannelModal.add")}</DialogTitle>
        </DialogHeader>
        <form onSubmit={submit} className="space-y-3">
          <div className="space-y-1">
            <Label htmlFor="nc-kind">{t("settingsChannelModal.type")}</Label>
            <select
              id="nc-kind"
              className={SELECT_CLASS}
              value={kind}
              disabled={!!channel}
              onChange={(e) => changeKind(e.target.value)}
            >
              {catalog.kinds.map((k) => (
                <option key={k.kind} value={k.kind}>
                  {k.label}
                </option>
              ))}
            </select>
          </div>
          <div className="space-y-1">
            <Label htmlFor="nc-name">{t("settingsChannelModal.name")}</Label>
            <Input id="nc-name" value={name} onChange={(e) => setName(e.target.value)} required maxLength={64} />
          </div>
          {(kindDef?.fields ?? []).map((f) => {
            const id = `nc-f-${f.name}`;
            const value = effective(f) === MASK && keepsSecret(f) ? "" : (config[f.name] ?? f.default ?? "");
            const keep = keepsSecret(f) && value === "";
            return (
              <div key={f.name} className="space-y-1">
                <Label htmlFor={id}>{f.label}</Label>
                {f.picker === "ha_notify" ? (
                  <ServiceCombobox
                    id={id}
                    domain="notify"
                    value={value}
                    placeholder={f.placeholder ?? undefined}
                    onChange={(v) => setConfig({ ...config, [f.name]: v })}
                  />
                ) : f.type === "select" ? (
                  <select
                    id={id}
                    className={SELECT_CLASS}
                    value={value}
                    onChange={(e) => setConfig({ ...config, [f.name]: e.target.value })}
                  >
                    {(f.options ?? []).map((o) => (
                      <option key={o} value={o}>
                        {o}
                      </option>
                    ))}
                  </select>
                ) : f.multiline ? (
                  <Textarea
                    id={id}
                    rows={4}
                    value={value}
                    placeholder={keep ? t("settingsChannelModal.keepUrls") : (f.placeholder ?? undefined)}
                    required={f.required && !keep}
                    autoComplete="off"
                    spellCheck={false}
                    onChange={(e) => setConfig({ ...config, [f.name]: e.target.value })}
                  />
                ) : (
                  <Input
                    id={id}
                    type={f.type === "password" || f.secret ? "password" : f.type}
                    value={value}
                    placeholder={f.placeholder ?? undefined}
                    required={f.required}
                    autoComplete="off"
                    onChange={(e) => setConfig({ ...config, [f.name]: e.target.value })}
                  />
                )}
                {f.help && <p className="text-xs text-muted-foreground">{f.help}</p>}
              </div>
            );
          })}
          <fieldset className="space-y-1">
            <legend className="text-sm font-medium">{t("settingsChannelModal.events")}</legend>
            {catalog.events.map((ev) => (
              <label key={ev.id} className="flex items-start gap-2 text-sm">
                <input
                  type="checkbox"
                  className="mt-1"
                  aria-label={ev.label}
                  checked={events.includes(ev.id)}
                  onChange={() => toggleEvent(ev.id)}
                />
                <span>
                  {ev.label}
                  <span className="block text-xs text-muted-foreground">{ev.description}</span>
                </span>
              </label>
            ))}
          </fieldset>
          <label className="flex items-center gap-2 text-sm">
            <input type="checkbox" checked={quiet} onChange={(e) => setQuiet(e.target.checked)} />
            {t("settingsChannelModal.quietHours")}
          </label>
          {quiet && (
            <div className="grid grid-cols-3 gap-2">
              <div className="space-y-1">
                <Label htmlFor="nc-qs">{t("settingsChannelModal.start")}</Label>
                <Input id="nc-qs" type="time" value={qStart} onChange={(e) => setQStart(e.target.value)} />
              </div>
              <div className="space-y-1">
                <Label htmlFor="nc-qe">{t("settingsChannelModal.end")}</Label>
                <Input id="nc-qe" type="time" value={qEnd} onChange={(e) => setQEnd(e.target.value)} />
              </div>
              <div className="space-y-1">
                <Label htmlFor="nc-qz">{t("settingsChannelModal.timezone")}</Label>
                <Input id="nc-qz" value={qTz} onChange={(e) => setQTz(e.target.value)} placeholder="UTC" />
              </div>
            </div>
          )}
          <div className="space-y-1">
            <Label htmlFor="nc-digest">{t("settingsChannelModal.digest")}</Label>
            <Input
              id="nc-digest"
              value={digest}
              onChange={(e) => setDigest(e.target.value)}
              placeholder={t("settingsChannelModal.digestPlaceholder")}
            />
          </div>
          {kindDef?.supports_photo && (
            <label className="flex items-center gap-2 text-sm">
              <input type="checkbox" checked={photo} onChange={(e) => setPhoto(e.target.checked)} />
              {t("settingsChannelModal.attachPhoto")}
            </label>
          )}
          {error && (
            <p role="alert" className="text-sm text-destructive">
              {error instanceof ApiError ? error.detail : t("settingsChannelModal.saveError")}
            </p>
          )}
          <DialogFooter>
            <Button type="button" variant="ghost" onClick={() => requestChange(false)}>
              {t("common.cancel")}
            </Button>
            <Button type="submit" disabled={pending || !name.trim() || missing}>
              {channel ? t("common.save") : t("settingsChannelModal.create")}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
    {confirm}
    </>
  );
}
