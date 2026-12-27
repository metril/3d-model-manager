/** AI tools that signed in over MCP. Admins see everyone's. */
import { useState } from "react";
import { useTranslation } from "react-i18next";

import { ApiError } from "@/api/client";
import { useConnections, useRemoveConnection, type Connection } from "@/api/oauth";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { areaLabelKey } from "@/components/settings/apiKeyAreas";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import { formatDate } from "@/lib/format";
import { cleanName } from "@/lib/untrusted";

export function ConnectionsCard() {
  const { t } = useTranslation();
  const q = useConnections();
  return (
    <Card>
      <CardHeader>
        <CardTitle>{t("mcpOAuth.connections.title")}</CardTitle>
        <CardDescription>{t("mcpOAuth.connections.desc")}</CardDescription>
      </CardHeader>
      <CardContent>
        {q.isLoading ? (
          <Skeleton className="h-16 w-full rounded-lg" />
        ) : q.isError ? (
          <p role="alert" className="text-sm text-destructive">
            {q.error instanceof ApiError ? q.error.detail : t("mcpOAuth.connections.loadError")}
          </p>
        ) : !q.data?.length ? (
          <p className="text-sm text-muted-foreground">{t("mcpOAuth.connections.none")}</p>
        ) : (
          <ul className="divide-y divide-border">
            {q.data.map((c) => (
              <Row key={c.id} connection={c} />
            ))}
          </ul>
        )}
      </CardContent>
    </Card>
  );
}

function Row({ connection: c }: { connection: Connection }) {
  const { t } = useTranslation();
  const [confirming, setConfirming] = useState(false);
  const remove = useRemoveConnection();
  const name = cleanName(c.client_name);
  const user = c.mine ? null : c.username;
  return (
    <li className="flex flex-col gap-2 py-3 first:pt-0 last:pb-0 sm:flex-row sm:items-center sm:justify-between">
      <div className="min-w-0 [overflow-wrap:anywhere]">
        <p className="text-sm font-medium text-foreground">
          {c.client_host}
          {user ? <span className="font-normal text-muted-foreground"> · {t("mcpOAuth.connections.user", { user })}</span> : null}
        </p>
        {name ? (
          <p className="text-xs text-muted-foreground">
            {t("mcpOAuth.consent.callsItself")} “<bdi>{name}</bdi>”
          </p>
        ) : null}
        <p className="text-xs text-muted-foreground">{c.scopes.map((s) => t(areaLabelKey(s))).join(" · ")}</p>
        <p className="text-xs text-muted-foreground">
          {t("mcpOAuth.connections.connected", { date: formatDate(c.created_at) })} ·{" "}
          {c.last_used_at
            ? t("apiKeys.lastUsed", { date: formatDate(c.last_used_at) })
            : t("apiKeys.neverUsed")}
        </p>
        {remove.isError ? (
          <p role="alert" className="mt-1 text-xs text-destructive">
            {remove.error instanceof ApiError ? remove.error.detail : t("mcpOAuth.connections.removeError")}
          </p>
        ) : null}
      </div>
      <Button
        type="button"
        size="sm"
        variant="outline"
        className="shrink-0 self-start sm:self-center"
        aria-label={t("mcpOAuth.connections.removeLabel", { host: c.client_host })}
        disabled={remove.isPending}
        onClick={() => setConfirming(true)}
      >
        {t("common.remove")}
      </Button>
      <ConfirmDialog
        open={confirming}
        onOpenChange={setConfirming}
        title={t("mcpOAuth.connections.removeTitle", { host: c.client_host })}
        description={
          user
            ? t("mcpOAuth.connections.removeDescOther", { user })
            : t("mcpOAuth.connections.removeDesc")
        }
        confirmLabel={t("common.remove")}
        cancelLabel={t("common.cancel")}
        destructive
        onConfirm={() => remove.mutate(c.id)}
      />
    </li>
  );
}
