/** Notification channels list (Q6): kind icon, enabled switch, edit/delete/test. */
import { Bell, Mail, Megaphone, MessageSquare, Pencil, Send, Trash2, Webhook } from "lucide-react";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { toast } from "sonner";

import { ApiError } from "@/api/client";

import {
  useChannels,
  useDeleteChannel,
  useNotificationCatalog,
  useNotifySettings,
  useSaveNotifySettings,
  useTestChannel,
  useUpdateChannel,
  type NotificationChannel,
} from "@/api/notifications";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { ChannelModal } from "@/components/settings/notifications/ChannelModal";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Skeleton } from "@/components/ui/skeleton";
import { Switch } from "@/components/ui/switch";

// icon | name + kind | switch | Test | edit | delete. Narrow: the controls take a second line at the same columns.
const ROW_GRID = "grid-cols-[1rem_minmax(0,1fr)] @xl:grid-cols-[1rem_minmax(0,1fr)_2rem_5.5rem_2rem_2rem]";
const CONTROLS = "col-start-2 grid grid-cols-[2rem_minmax(0,5.5rem)_2rem_2rem] items-center gap-2 @xl:contents";

function KindIcon({ kind }: { kind: string }) {
  const cls = "size-4 text-muted-foreground";
  if (kind === "apprise") return <Megaphone className={cls} aria-hidden />;
  if (kind.includes("mail") || kind === "smtp") return <Mail className={cls} aria-hidden />;
  if (kind.includes("webhook")) return <Webhook className={cls} aria-hidden />;
  if (["telegram", "discord", "slack", "matrix"].includes(kind)) return <MessageSquare className={cls} aria-hidden />;
  if (kind.includes("push") || kind === "ntfy" || kind === "pushover") return <Send className={cls} aria-hidden />;
  return <Bell className={cls} aria-hidden />;
}

function Row({ ch, kindLabel, onEdit }: { ch: NotificationChannel; kindLabel: string; onEdit: () => void }) {
  const update = useUpdateChannel();
  const del = useDeleteChannel();
  const test = useTestChannel();
  const { t } = useTranslation();
  const [confirming, setConfirming] = useState(false);

  function sendTest() {
    test.mutate(ch.id, {
      onSuccess: (r) =>
        r.ok ? toast.success(t("settingsNotifCard.testSent", { name: ch.name })) : toast.error(r.error ?? t("settingsNotifCard.testFailed")),
      onError: (e) => toast.error(e instanceof ApiError ? e.detail : t("settingsNotifCard.testFailed")),
    });
  }

  return (
    <li className="@container">
      <div className={`grid items-center gap-x-3 gap-y-2 rounded-md border p-3 ${ROW_GRID}`}>
      <KindIcon kind={ch.kind} />
      <div className="min-w-0">
        <div className="truncate font-medium" title={ch.name}>{ch.name}</div>
        <div className="text-xs text-muted-foreground">
          {kindLabel} · {t("settingsNotifCard.eventCount", { count: ch.events.length })}
        </div>
      </div>
      <div className={CONTROLS}>
        <Switch
          aria-label={t("settingsNotifCard.enable", { name: ch.name })}
          checked={ch.enabled}
          disabled={update.isPending}
          onCheckedChange={(enabled) => update.mutate({ id: ch.id, body: { enabled } })}
        />
        <Button size="sm" variant="outline" className="w-full" disabled={test.isPending} onClick={sendTest} aria-label={t("settingsNotifCard.testAria", { name: ch.name })}>
          <Send className="size-4" /> {t("settingsNotifCard.test")}
        </Button>
        <Button size="sm" variant="outline" className="w-full" onClick={onEdit} aria-label={t("settingsNotifCard.editAria", { name: ch.name })}>
          <Pencil className="size-4" />
        </Button>
        <Button
          size="sm"
          variant="outline"
          className="w-full"
          disabled={del.isPending}
          onClick={() => setConfirming(true)}
          aria-label={t("settingsNotifCard.deleteAria", { name: ch.name })}
        >
          <Trash2 className="size-4" />
        </Button>
      </div>
      </div>
      <ConfirmDialog
        open={confirming}
        onOpenChange={setConfirming}
        title={t("notifications.deleteTitle", { name: ch.name })}
        description={t("notifications.deleteDesc")}
        confirmLabel={t("common.delete")}
        cancelLabel={t("common.cancel")}
        destructive
        onConfirm={() => del.mutate(ch.id)}
      />
    </li>
  );
}

function HmsRenotify({ clearS, afterS }: { clearS: number; afterS: number }) {
  const { t } = useTranslation();
  const save = useSaveNotifySettings();
  const [clear, setClear] = useState(String(clearS));
  const [after, setAfter] = useState(String(afterS));
  const valid = [clear, after].every((v) => v !== "" && Number.isInteger(Number(v)) && Number(v) >= 0);
  return (
    <div className="space-y-2 rounded-md border p-3">
      <p className="text-sm font-medium">{t("settingsNotifCard.faultTitle")}</p>
      <p className="text-xs text-muted-foreground">
        {t("settingsNotifCard.faultDesc")}
      </p>
      <div className="flex flex-wrap items-end gap-3">
        <div className="flex flex-col gap-1.5">
          <Label htmlFor="hms-clear">{t("settingsNotifCard.renotifyClear")}</Label>
          <Input id="hms-clear" type="number" min={0} value={clear} onChange={(e) => setClear(e.target.value)} />
        </div>
        <div className="flex flex-col gap-1.5">
          <Label htmlFor="hms-after">{t("settingsNotifCard.renotifyEpisode")}</Label>
          <Input id="hms-after" type="number" min={0} value={after} onChange={(e) => setAfter(e.target.value)} />
        </div>
        <Button
          variant="outline"
          disabled={!valid || save.isPending}
          onClick={() =>
            save.mutate(
              { hms_renotify_clear_s: Number(clear), hms_renotify_after_s: Number(after) },
              { onSuccess: () => toast.success(t("settingsNotifCard.saved")), onError: (e) => toast.error(e instanceof ApiError ? e.detail : t("settingsNotifCard.saveError")) },
            )
          }
        >
          {t("common.save")}
        </Button>
      </div>
    </div>
  );
}

export function NotificationsCard() {
  const { t } = useTranslation();
  const prefs = useNotifySettings();
  const list = useChannels();
  const catalog = useNotificationCatalog();
  const [editing, setEditing] = useState<NotificationChannel | "new" | null>(null);

  if (list.isLoading || catalog.isLoading) return <Skeleton className="h-40 w-full rounded-xl" />;
  const kinds = catalog.data?.kinds ?? [];

  return (
    <Card>
      <CardHeader>
        <CardTitle>{t("settingsNotifCard.channels")}</CardTitle>
        <CardDescription>{t("settingsNotifCard.channelsDesc")}</CardDescription>
      </CardHeader>
      <CardContent className="space-y-4">
        {list.isError && (
          <p role="alert" className="text-sm text-destructive">
            {t("settingsNotifCard.loadError")}
          </p>
        )}
        {(list.data ?? []).length === 0 && <p className="text-sm text-muted-foreground">{t("settingsNotifCard.none")}</p>}
        <ul className="space-y-3">
          {(list.data ?? []).map((ch) => (
            <Row
              key={ch.id}
              ch={ch}
              kindLabel={kinds.find((k) => k.kind === ch.kind)?.label ?? ch.kind}
              onEdit={() => setEditing(ch)}
            />
          ))}
        </ul>
        <Button variant="outline" onClick={() => setEditing("new")}>
          {t("settingsNotifCard.add")}
        </Button>
        {prefs.data && (
          <HmsRenotify
            key={`${prefs.data.hms_renotify_clear_s}-${prefs.data.hms_renotify_after_s}`}
            clearS={prefs.data.hms_renotify_clear_s}
            afterS={prefs.data.hms_renotify_after_s}
          />
        )}
        {editing && catalog.data && (
          <ChannelModal
            catalog={catalog.data}
            channel={editing === "new" ? undefined : editing}
            onClose={() => setEditing(null)}
          />
        )}
      </CardContent>
    </Card>
  );
}
