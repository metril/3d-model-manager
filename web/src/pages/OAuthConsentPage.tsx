/**
 * `/oauth/consent?request=…`: a person approves or denies an AI tool that wants to
 * connect over MCP. Everything the tool says about itself is untrusted text.
 */
import { useState, type ReactNode } from "react";
import { TriangleAlertIcon } from "lucide-react";
import { useTranslation } from "react-i18next";

import { useAuth, useLogout } from "@/api/auth";
import { ApiError } from "@/api/client";
import { useConsentDecision, useConsentRequest, type ConsentRequest, type OAuthScope } from "@/api/oauth";
import { areaLabelKey } from "@/components/settings/apiKeyAreas";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import { SwitchRow } from "@/components/ui/switch-row";
import { useDocumentTitle } from "@/hooks/useDocumentTitle";
import { isFramed } from "@/lib/framed";
import { loginUrlFor } from "@/lib/redirect";
import { cleanName } from "@/lib/untrusted";

type State = "expired" | "decided" | "unreadable" | "enroll" | "failed";

function stateOf(error: unknown): State {
  if (!(error instanceof ApiError)) return "failed";
  if (error.status === 404) return "expired";
  if (error.status === 409) return "decided";
  if (error.status === 502) return "unreadable";
  if (error.status === 403 && (error.detail === "enroll_2fa" || error.code === "2fa_enrollment_required")) return "enroll";
  return "failed";
}

/** The host without a leading `www.`. Deciding more than that takes a public suffix list. */
const site = (host: string) => host.replace(/^www\./, "");

function Shell({ title, children }: { title: ReactNode; children?: ReactNode }) {
  return (
    <main className="flex min-h-svh items-center justify-center p-4">
      <Card className="w-full max-w-md">
        <CardHeader>
          <p className="text-xs text-muted-foreground">3D Model Manager</p>
          <h1 className="text-xl font-semibold [overflow-wrap:anywhere]">{title}</h1>
        </CardHeader>
        {children ? <CardContent className="space-y-4 text-sm">{children}</CardContent> : null}
      </Card>
    </main>
  );
}

function Stop({ state, onRetry }: { state: State; onRetry?: () => void }) {
  const { t } = useTranslation();
  return (
    <Shell title={t(`mcpOAuth.consent.${state}.title`)}>
      <p role="alert">{t(`mcpOAuth.consent.${state}.body`)}</p>
      <div className="flex flex-wrap gap-2">
        {onRetry ? (
          <Button type="button" onClick={onRetry}>
            {t("common.retry")}
          </Button>
        ) : null}
        <Button asChild variant="outline">
          <a href="/">{t(state === "enroll" ? "mcpOAuth.consent.setUp2fa" : "mcpOAuth.consent.openApp")}</a>
        </Button>
      </div>
    </Shell>
  );
}

export function OAuthConsentPage() {
  const { t } = useTranslation();
  useDocumentTitle(t("mcpOAuth.consent.documentTitle"));
  // Never draw the buttons where another page could lay something over them.
  if (isFramed()) {
    return (
      <Shell title={t("mcpOAuth.consent.framed.title")}>
        <p role="alert">{t("mcpOAuth.consent.framed.body")}</p>
      </Shell>
    );
  }
  return <Consent />;
}

function Consent() {
  const [id] = useState(() => new URLSearchParams(window.location.search).get("request") ?? "");
  const valid = /^[A-Za-z0-9_-]+$/.test(id);
  const me = useAuth().data;
  const mustEnroll = me?.must_enroll_2fa === true;
  const query = useConsentRequest(id, valid && !mustEnroll);

  if (mustEnroll) return <Stop state="enroll" />;
  if (!valid) return <Stop state="expired" />;
  if (query.data) return <Ask request={query.data} />;
  if (query.isError) {
    const state = stateOf(query.error);
    const retry = state === "failed" || state === "unreadable" ? () => void query.refetch() : undefined;
    return <Stop state={state} onRetry={retry} />;
  }
  return (
    <main className="flex min-h-svh items-center justify-center p-4" aria-busy="true">
      <Skeleton className="h-96 w-full max-w-md rounded-xl" />
    </main>
  );
}

function Ask({ request }: { request: ConsentRequest }) {
  const { t } = useTranslation();
  const decide = useConsentDecision(request.id);
  const logout = useLogout();
  // All areas start on; the person's role decides what can be on at all.
  const [off, setOff] = useState<ReadonlySet<OAuthScope>>(new Set());
  const [badRedirect, setBadRedirect] = useState(false);
  const isOn = (a: ConsentRequest["areas"][number]) => a.allowed && (a.required || !off.has(a.scope));
  const blocked = request.areas.some((a) => a.required && !a.allowed);
  const name = cleanName(request.client_name);

  const state = decide.isError ? stateOf(decide.error) : null;
  if (state && state !== "failed" && state !== "unreadable") return <Stop state={state} />;
  if (badRedirect) return <Stop state="failed" />;
  // The browser is leaving. Whether the tool takes over can't be seen from here, so the
  // words stay true if the page is still on screen.
  if (decide.isSuccess) {
    const done = decide.variables.allow ? "allowed" : "denied";
    return (
      <Shell title={t(`mcpOAuth.consent.${done}.title`)}>
        <p role="status">{t(`mcpOAuth.consent.${done}.body`)}</p>
      </Shell>
    );
  }

  const busy = decide.isPending || logout.isPending;

  function answer(allow: boolean) {
    decide.mutate(
      { allow, nonce: request.nonce, scopes: allow ? request.areas.filter(isOn).map((a) => a.scope) : [] },
      {
        onSuccess: ({ redirect_to }) => {
          if (/^https?:\/\//i.test(redirect_to)) window.location.assign(redirect_to);
          else setBadRedirect(true);
        },
      },
    );
  }

  function switchAccount() {
    const back = loginUrlFor(`${window.location.pathname}${window.location.search}`);
    logout.mutate(undefined, { onSuccess: () => window.location.assign(back) });
  }

  return (
    <Shell title={t("mcpOAuth.consent.title", { host: request.client_host })}>
      {name ? (
        <p className="text-muted-foreground [overflow-wrap:anywhere]">
          {t("mcpOAuth.consent.callsItself")} “<bdi>{name}</bdi>”
        </p>
      ) : null}
      <dl className="space-y-1">
        <div>
          <dt className="inline text-muted-foreground">{t("mcpOAuth.consent.sendsBack")} </dt>
          <dd className="inline font-medium [overflow-wrap:anywhere]">{request.redirect_host}</dd>
        </div>
        <div>
          <dt className="inline text-muted-foreground">{t("mcpOAuth.consent.account")} </dt>
          <dd className="inline font-medium [overflow-wrap:anywhere]">
            <bdi>{request.user.username}</bdi>
          </dd>{" "}
          <Button type="button" variant="link" className="h-auto p-0" disabled={busy} onClick={switchAccount}>
            {t("mcpOAuth.consent.notYou")}
          </Button>
        </div>
      </dl>
      {!request.loopback && site(request.client_host) !== site(request.redirect_host) ? (
        <p role="note" className="rounded-md border p-3 text-muted-foreground [overflow-wrap:anywhere]">
          {t("mcpOAuth.consent.otherHost", { client: request.client_host, redirect: request.redirect_host })}
        </p>
      ) : null}
      {request.loopback ? (
        <div role="note" className="flex gap-2 rounded-md border border-warning/50 bg-warning/10 p-3">
          <TriangleAlertIcon aria-hidden className="size-4 shrink-0 translate-y-0.5 text-warning" />
          <p>{t("mcpOAuth.consent.loopback")}</p>
        </div>
      ) : null}
      <fieldset className="space-y-3">
        <legend className="mb-2 font-medium">{t("mcpOAuth.consent.allows")}</legend>
        {request.areas.map((a) => (
          <SwitchRow
            key={a.scope}
            // The reason a switch is fixed has to stay readable.
            className="[&_p]:opacity-100"
            label={t(areaLabelKey(a.scope))}
            description={
              !a.allowed
                ? t("mcpOAuth.consent.notYours")
                : a.required
                  ? t("mcpOAuth.consent.libraryHint")
                  : undefined
            }
            checked={isOn(a)}
            disabled={a.required || !a.allowed || busy}
            onCheckedChange={(on) =>
              setOff((cur) => {
                const next = new Set(cur);
                if (on) next.delete(a.scope);
                else next.add(a.scope);
                return next;
              })
            }
          />
        ))}
      </fieldset>
      <p className="text-muted-foreground">{t("mcpOAuth.consent.never")}</p>
      {decide.isError ? (
        <p role="alert" className="text-destructive">
          {decide.error instanceof ApiError && decide.error.status === 403
            ? t("mcpOAuth.consent.refused")
            : t("mcpOAuth.consent.sendFailed")}
        </p>
      ) : null}
      <div className="grid grid-cols-2 gap-3">
        <Button type="button" variant="outline" size="lg" disabled={busy} onClick={() => answer(false)}>
          {t("mcpOAuth.consent.deny")}
        </Button>
        <Button type="button" size="lg" disabled={busy || blocked} onClick={() => answer(true)}>
          {t("mcpOAuth.consent.allow")}
        </Button>
      </div>
    </Shell>
  );
}
