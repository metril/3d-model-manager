import { useState } from "react";
import { useTranslation } from "react-i18next";

import { useAuth } from "@/api/auth";
import { useAdoptServer } from "@/components/settings/useAdoptServer";
import { ApiError } from "@/api/client";
import { useBackups, useOpsSettings, useRestoreSettings, useRunBackup, useSaveOpsSettings } from "@/api/ops";
import type { BackupRun, GitProvider } from "@/api/types";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { SwitchRow } from "@/components/ui/switch-row";
import { EMPTY_VALUE } from "@/lib/format";
import { cn } from "@/lib/utils";

const errText = (e: unknown, fb: string) => (e instanceof ApiError ? e.detail : fb);
const NONE = "none";

// status | kind | when | size | git | location | restore. Narrow: two columns of the same cells.
const RUN_GRID = "grid-cols-2 @min-[50rem]:grid-cols-[4.5rem_5.5rem_10.5rem_4.5rem_6rem_minmax(6rem,1fr)_9rem]";

function fmtSize(n: number | null) {
  if (n == null) return EMPTY_VALUE;
  return n > 1_048_576 ? `${(n / 1_048_576).toFixed(1)} MB` : `${Math.max(1, Math.round(n / 1024))} KB`;
}

function RunRow({ run, isAdmin }: { run: BackupRun; isAdmin: boolean }) {
  const { t } = useTranslation();
  const restore = useRestoreSettings();
  return (
    <li className={cn("grid items-center gap-x-3 gap-y-1 rounded-md border px-3 py-2 text-sm", RUN_GRID)}>
      <span className="font-medium">{t(`settingsBackups.status.${run.status}`, { defaultValue: run.status })}</span>
      <span className="text-muted-foreground">{t(`settingsBackups.kind.${run.kind}`, { defaultValue: run.kind })}</span>
      <span className="col-span-full text-muted-foreground tabular-nums @min-[50rem]:col-span-1">{new Date(run.created_at).toLocaleString()}</span>
      <span className="text-muted-foreground tabular-nums @min-[50rem]:text-right">{fmtSize(run.size_bytes)}</span>
      <span className="text-muted-foreground @min-[50rem]:pl-4">{run.git_pushed
          ? t(run.git_dump_skipped ? "settingsBackups.pushedNoDump" : "settingsBackups.pushed")
          : EMPTY_VALUE}</span>
      <span className="col-span-full min-w-0 @min-[50rem]:col-span-1">
        {run.location ? (
          <span className="block truncate text-xs text-muted-foreground" title={run.location}>{run.location}</span>
        ) : (
          <span className="text-xs text-muted-foreground">{EMPTY_VALUE}</span>
        )}
        {run.error ? <span className="block text-xs text-destructive">{run.error}</span> : null}
      </span>
      <span className="col-span-full @min-[50rem]:col-span-1 @min-[50rem]:justify-self-end">
        {isAdmin && run.status === "ok" ? (
          <ConfirmDialog
            trigger={
              <Button type="button" size="sm" variant="outline" className="w-[9rem]">
                {t("settingsBackups.restoreBtn")}
              </Button>
            }
            title={t("settingsBackups.restoreTitle")}
            description={t("settingsBackups.restoreDesc")}
            confirmLabel={t("settingsBackups.restoreConfirm")}
            destructive
            onConfirm={() => restore.mutate(run.id)}
          />
        ) : null}
      </span>
      {restore.isSuccess ? <span className="col-span-full text-xs text-success">{t("settingsBackups.restored", { count: restore.data.restored })}</span> : null}
      {restore.isError ? (
        <span role="alert" className="col-span-full text-xs text-destructive">
          {errText(restore.error, t("settingsBackups.restoreFailed"))}
        </span>
      ) : null}
    </li>
  );
}

export function BackupsCard() {
  const { t } = useTranslation();
  const auth = useAuth();
  const isAdmin = auth.can("admin");
  const ops = useOpsSettings();
  const runs = useBackups(isAdmin);
  const save = useSaveOpsSettings();
  const run = useRunBackup();
  const [enabled, setEnabled] = useState(false);
  const [interval, setIntervalH] = useState("24");
  const [provider, setProvider] = useState<string>(NONE);
  const [baseUrl, setBaseUrl] = useState("");
  const [repo, setRepo] = useState("");
  const [branch, setBranch] = useState("main");
  const [token, setToken] = useState("");
  const [pushDump, setPushDump] = useState(true);

  const d = ops.data;
  // Seed the draft once from the first server snapshot; later refetches
  // (focus, the save invalidation, polling) must not clobber in-progress edits.
  const [seeded, setSeeded] = useState(false);
  if (d && !seeded) {
    setSeeded(true);
    setEnabled(d.backup_enabled);
    setIntervalH(String(d.backup_interval_hours));
    setProvider(d.git_provider ?? NONE);
    setBaseUrl(d.git_base_url ?? "");
    setRepo(d.git_repo ?? "");
    setBranch(d.git_branch);
    setPushDump(d.git_push_dump ?? true);
  }

  // Adopt a server change (Schedules edited it) while the draft is untouched.
  useAdoptServer(d?.backup_enabled ?? false, enabled, setEnabled);
  useAdoptServer(String(d?.backup_interval_hours ?? 24), interval, setIntervalH);

  function onSave() {
    const hours = Number(interval) || 24;
    save.mutate(
      {
        // Only what was edited, so a stale form cannot undo a Schedules change.
        ...(d && enabled !== d.backup_enabled ? { backup_enabled: enabled } : {}),
        ...(d && hours !== d.backup_interval_hours ? { backup_interval_hours: hours } : {}),
        git_provider: provider === NONE ? null : (provider as GitProvider),
        git_base_url: baseUrl.trim() || null,
        git_repo: repo.trim() || null,
        git_branch: branch.trim() || "main",
        ...(d && pushDump !== (d.git_push_dump ?? true) ? { git_push_dump: pushDump } : {}),
        // Blank = keep stored token (omit); never echo it back.
        ...(token ? { git_token: token } : {}),
      },
      { onSuccess: () => setToken("") },
    );
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle>{t("settingsBackups.title")}</CardTitle>
        <CardDescription>{t("settingsBackups.desc")}</CardDescription>
      </CardHeader>
      <CardContent className="space-y-4">
        {ops.isLoading ? <p className="text-sm text-muted-foreground">{t("settingsBackups.loading")}</p> : null}
        {ops.isError ? (
          <p role="alert" className="text-sm text-destructive">
            {errText(ops.error, t("settingsBackups.loadError"))}
          </p>
        ) : null}
        <SwitchRow id="bk-enabled" label={t("settingsBackups.scheduled")} checked={enabled} onCheckedChange={setEnabled} />
        <div className="grid gap-3 sm:grid-cols-2">
          <div className="space-y-1.5">
            <Label htmlFor="bk-interval">{t("settingsBackups.interval")}</Label>
            <Input id="bk-interval" type="number" min="1" value={interval} onChange={(e) => setIntervalH(e.target.value)} />
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="bk-provider">{t("settingsBackups.gitProvider")}</Label>
            <Select value={provider} onValueChange={setProvider}>
              <SelectTrigger id="bk-provider" aria-label={t("settingsBackups.gitProvider")}>
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value={NONE}>{t("settingsBackups.none")}</SelectItem>
                <SelectItem value="github">GitHub</SelectItem>
                <SelectItem value="gitlab">GitLab</SelectItem>
                <SelectItem value="gitea">Gitea</SelectItem>
                <SelectItem value="forgejo">Forgejo</SelectItem>
              </SelectContent>
            </Select>
          </div>
          {provider !== NONE ? (
            <>
              {provider === "gitea" || provider === "forgejo" || provider === "gitlab" ? (
                <div className="space-y-1.5">
                  <Label htmlFor="bk-base">{t("settingsBackups.baseUrl")}</Label>
                  <Input id="bk-base" value={baseUrl} onChange={(e) => setBaseUrl(e.target.value)} />
                </div>
              ) : null}
              <div className="space-y-1.5">
                <Label htmlFor="bk-repo">{t("settingsBackups.repo")}</Label>
                <Input id="bk-repo" value={repo} onChange={(e) => setRepo(e.target.value)} />
              </div>
              <div className="space-y-1.5">
                <Label htmlFor="bk-branch">{t("settingsBackups.branch")}</Label>
                <Input id="bk-branch" value={branch} onChange={(e) => setBranch(e.target.value)} />
              </div>
              <div className="space-y-1.5">
                <Label htmlFor="bk-token">{t("settingsBackups.token")}</Label>
                <Input
                  id="bk-token"
                  type="password"
                  autoComplete="off"
                  placeholder={d?.git_token_set ? t("settingsBackups.tokenStored") : ""}
                  value={token}
                  onChange={(e) => setToken(e.target.value)}
                />
              </div>
              <SwitchRow
                id="bk-push-dump"
                className="sm:col-span-2"
                label={t("settingsBackups.pushDump")}
                description={t("settingsBackups.pushDumpHint")}
                checked={pushDump}
                onCheckedChange={setPushDump}
              />
            </>
          ) : null}
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Button type="button" onClick={onSave} disabled={save.isPending || !d}>
            {save.isPending ? t("settingsBackups.saving") : t("common.save")}
          </Button>
          {isAdmin ? (
            <Button type="button" variant="outline" onClick={() => run.mutate()} disabled={run.isPending}>
              {t("settingsBackups.runNow")}
            </Button>
          ) : null}
          {save.isSuccess ? <span className="text-sm text-success">{t("settingsBackups.saved")}</span> : null}
        </div>
        {save.isError ? (
          <p role="alert" className="text-sm text-destructive">
            {errText(save.error, t("settingsBackups.saveError"))}
          </p>
        ) : null}
        {run.isError ? (
          <p role="alert" className="text-sm text-destructive">
            {errText(run.error, t("settingsBackups.runError"))}
          </p>
        ) : null}
        {isAdmin ? (
          runs.data?.length ? (
            <ul className="@container space-y-2">
              {runs.data.map((r) => (
                <RunRow key={r.id} run={r} isAdmin={isAdmin} />
              ))}
            </ul>
          ) : (
            <p className="text-sm text-muted-foreground">{t("settingsBackups.empty")}</p>
          )
        ) : null}
      </CardContent>
    </Card>
  );
}
