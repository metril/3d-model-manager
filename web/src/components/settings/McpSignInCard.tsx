/** Admin: whether AI tools may connect to `/mcp` by signing in, and what is missing if not. */
import { Link } from "@tanstack/react-router";
import { TriangleAlertIcon } from "lucide-react";
import { useTranslation } from "react-i18next";
import { toast } from "sonner";

import { ApiError } from "@/api/client";
import { useServerSettings, useUpdateServerSettings } from "@/api/serverSettings";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import { SwitchRow } from "@/components/ui/switch-row";

export function McpSignInCard() {
  const { t } = useTranslation();
  const q = useServerSettings();
  const save = useUpdateServerSettings();
  if (q.isLoading) return <Skeleton className="h-32 w-full rounded-xl" />;
  const data = q.data;
  return (
    <Card>
      <CardHeader>
        <CardTitle>{t("mcpOAuth.signIn.title")}</CardTitle>
        <CardDescription>{t("mcpOAuth.signIn.desc")}</CardDescription>
      </CardHeader>
      <CardContent className="space-y-3">
        {!data ? (
          <p role="alert" className="text-sm text-destructive">
            {t("settings.server.loadError")}
          </p>
        ) : (
          <>
            <SwitchRow
              label={t("mcpOAuth.signIn.label")}
              checked={data.config.mcp_oauth_enabled}
              disabled={save.isPending}
              onCheckedChange={(on) =>
                save.mutate(
                  { mcp_oauth_enabled: on },
                  { onError: (e) => toast.error(e instanceof ApiError ? e.detail : t("settings.server.saveError")) },
                )
              }
            />
            {data.mcp_oauth_status === "ready" || data.mcp_oauth_status === "off" ? (
              <p role="status" className="text-sm text-muted-foreground">
                {t(`mcpOAuth.signIn.status.${data.mcp_oauth_status}`)}
              </p>
            ) : (
              // The switch is on but sign-in can't work (fully) until the Public URL is right.
              <div role="status" className="flex gap-2 rounded-md border border-warning/50 bg-warning/10 p-3 text-sm">
                <TriangleAlertIcon aria-hidden className="size-4 shrink-0 translate-y-0.5 text-warning" />
                <p>
                  {t(`mcpOAuth.signIn.status.${data.mcp_oauth_status}`)}{" "}
                  <Link to="/settings" search={{ tab: "server" }} className="font-medium underline">
                    {t("mcpOAuth.signIn.setUrl")}
                  </Link>
                </p>
              </div>
            )}
          </>
        )}
      </CardContent>
    </Card>
  );
}
