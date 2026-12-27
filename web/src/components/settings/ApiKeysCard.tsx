/**
 * Scoped API keys for the `/api/ext/v2` remote-control surface (backend
 * `app/api/ext_v2.py`): list, create (in a dialog; the secret is shown once),
 * rotate (new secret in place, old one dies at once), extend and revoke.
 */
import { useState } from "react";
import { PlusIcon } from "lucide-react";
import { Trans, useTranslation } from "react-i18next";

import { ApiError } from "@/api/client";
import { useApiKeys, useExtendApiKey, useRevokeApiKey, useRotateApiKey, type ApiKeyOut } from "@/api/apiKeys";
import { useAuth } from "@/api/auth";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { ExpiryText } from "@/components/ExpiryText";
import { CreateKeyDialog, MintedKey, type Minted } from "@/components/settings/CreateKeyDialog";
import { ExtendKeyDialog } from "@/components/settings/ExtendKeyDialog";
import { Button } from "@/components/ui/button";
import { Card, CardAction, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { FormDialog } from "@/components/ui/form-dialog";
import { Skeleton } from "@/components/ui/skeleton";
import { useExpiry } from "@/hooks/useExpiry";
import { formatDate } from "@/lib/format";

export function ApiKeysCard() {
  const { t } = useTranslation();
  const keys = useApiKeys();
  const [creating, setCreating] = useState(false);
  // Secret from a rotate, shown in the same reveal dialog as a fresh key.
  const [rotated, setRotated] = useState<Minted | null>(null);
  return (
    <Card>
      <CardHeader>
        <CardTitle>{t("apiKeys.title")}</CardTitle>
        <CardDescription>
          <Trans i18nKey="apiKeys.desc" components={{ code: <code /> }} />
        </CardDescription>
        <CardAction>
          <Button type="button" size="sm" onClick={() => setCreating(true)}>
            <PlusIcon /> {t("apiKeys.create")}
          </Button>
        </CardAction>
      </CardHeader>
      <CardContent>
        {keys.isLoading ? (
          <Skeleton className="h-16 w-full rounded-lg" />
        ) : keys.isError ? (
          <p role="alert" className="text-sm text-destructive">
            {keys.error instanceof ApiError ? keys.error.detail : t("apiKeys.loadError")}
          </p>
        ) : (
          <KeyList keys={keys.data ?? []} onRotated={setRotated} />
        )}
      </CardContent>
      <CreateKeyDialog open={creating} onOpenChange={setCreating} />
      <FormDialog
        open={rotated !== null}
        onOpenChange={(o) => {
          if (!o) setRotated(null);
        }}
        busy
        showCloseButton={false}
        className="sm:max-w-lg"
      >
        {rotated && (
          <>
            <DialogHeader>
              <DialogTitle>{t("apiKeys.rotated", { label: rotated.label })}</DialogTitle>
              <DialogDescription>{t("apiKeys.copyNow")}</DialogDescription>
            </DialogHeader>
            <MintedKey secret={rotated.key} scopes={rotated.scopes} onDismiss={() => setRotated(null)} />
          </>
        )}
      </FormDialog>
    </Card>
  );
}

function KeyList({ keys, onRotated }: { keys: ApiKeyOut[]; onRotated: (v: Minted) => void }) {
  const { t } = useTranslation();
  if (keys.length === 0) return <p className="text-sm text-muted-foreground">{t("apiKeys.none")}</p>;
  return (
    <ul className="divide-y divide-border">
      {keys.map((k) => (
        <KeyRow key={k.id} apiKey={k} onRotated={onRotated} />
      ))}
    </ul>
  );
}

function KeyRow({ apiKey, onRotated }: { apiKey: ApiKeyOut; onRotated: (v: Minted) => void }) {
  const { t } = useTranslation();
  const [confirming, setConfirming] = useState(false);
  const [rotating, setRotating] = useState(false);
  const me = useAuth().data?.id;
  const revoke = useRevokeApiKey();
  const rotate = useRotateApiKey();
  const rotatePending = rotate.isPending && rotate.variables === apiKey.id;
  const rotateFailed = rotate.isError && rotate.variables === apiKey.id;
  const pending = revoke.isPending && revoke.variables === apiKey.id;
  const failed = revoke.isError && revoke.variables === apiKey.id;
  // When the Extend dialog was opened; null while closed.
  const [extendingAt, setExtendingAt] = useState<number | null>(null);
  const extend = useExtendApiKey();
  const extendPending = extend.isPending && extend.variables?.id === apiKey.id;
  const extendFailed = extend.isError && extend.variables?.id === apiKey.id;
  const { kind } = useExpiry(apiKey.expires_at);
  const expired = kind === "expired";
  return (
    <li className="flex flex-col gap-2 py-3 first:pt-0 last:pb-0 sm:flex-row sm:items-center sm:justify-between">
      <div className="min-w-0 break-words">
        <p className="text-sm font-medium text-foreground">
          {apiKey.label}{" "}
          {apiKey.key_prefix && <code className="text-xs text-muted-foreground">{apiKey.key_prefix}…</code>}
        </p>
        <p className="text-xs text-muted-foreground">
          {apiKey.scopes.join(", ")}
          {" · "}
          {apiKey.printer_ids ? t("apiKeys.printersCount", { count: apiKey.printer_ids.length }) : t("apiKeys.allPrinters")} ·{" "}
          {t("apiKeys.perMin", { n: apiKey.rate_limit_per_min })}
        </p>
        <p className="text-xs text-muted-foreground">
          {t("apiKeys.created_at", { date: formatDate(apiKey.created_at) })} ·{" "}
          {apiKey.last_used_at ? t("apiKeys.lastUsed", { date: formatDate(apiKey.last_used_at) }) : t("apiKeys.neverUsed")} ·{" "}
          <ExpiryText expiresAt={apiKey.expires_at} />
        </p>
        {failed && (
          <p role="alert" className="mt-1 text-xs text-destructive">
            {revoke.error instanceof ApiError ? revoke.error.detail : t("apiKeys.revokeError")}
          </p>
        )}
        {extendFailed && (
          <p role="alert" className="mt-1 text-xs text-destructive">
            {extend.error instanceof ApiError ? extend.error.detail : t("apiKeys.extendError")}
          </p>
        )}
        {rotateFailed && (
          <p role="alert" className="mt-1 text-xs text-destructive">
            {rotate.error instanceof ApiError ? rotate.error.detail : t("apiKeys.rotateError")}
          </p>
        )}
      </div>
      <div className="flex shrink-0 flex-wrap gap-2">
        {!expired && apiKey.expires_at !== null && apiKey.user_id === me && (
          <Button
            type="button"
            size="sm"
            variant="outline"
            className="w-20"
            disabled={extendPending || rotatePending || pending}
            onClick={() => setExtendingAt(Date.now())}
          >
            {extendPending ? t("apiKeys.extending") : t("apiKeys.extend")}
          </Button>
        )}
        {!expired && apiKey.user_id === me && (
          <Button
            type="button"
            size="sm"
            variant="outline"
            className="w-20"
            disabled={rotatePending || pending}
            onClick={() => setRotating(true)}
          >
            {rotatePending ? t("apiKeys.rotating") : t("apiKeys.rotate")}
          </Button>
        )}
        <Button
          type="button"
          size="sm"
          variant="outline"
          className="w-20"
          disabled={pending || rotatePending}
          onClick={() => setConfirming(true)}
        >
          {pending ? t("apiKeys.revoking") : t("apiKeys.revoke")}
        </Button>
      </div>
      <ExtendKeyDialog
        label={apiKey.label}
        expiresAt={apiKey.expires_at}
        openedAt={extendingAt}
        onClose={() => setExtendingAt(null)}
        onExtend={(days) => extend.mutate({ id: apiKey.id, expires_in_days: days })}
      />
      <ConfirmDialog
        open={rotating}
        onOpenChange={setRotating}
        title={t("apiKeys.rotateTitle", { label: apiKey.label })}
        description={t("apiKeys.rotateDesc")}
        confirmLabel={t("apiKeys.rotate")}
        cancelLabel={t("common.cancel")}
        destructive
        onConfirm={() =>
          rotate.mutate(apiKey.id, { onSuccess: (r) => onRotated(r) })
        }
      />
      <ConfirmDialog
        open={confirming}
        onOpenChange={setConfirming}
        title={t("apiKeys.revokeTitle", { label: apiKey.label })}
        description={t("apiKeys.revokeDesc")}
        confirmLabel={t("apiKeys.revoke")}
        cancelLabel={t("common.cancel")}
        destructive
        onConfirm={() => revoke.mutate(apiKey.id)}
      />
    </li>
  );
}
