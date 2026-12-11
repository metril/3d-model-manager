/** API reference: endpoints and curl examples for the scoped-key surface. */
import { Trans, useTranslation } from "react-i18next";

import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { ENDPOINTS, curlFor } from "@/components/settings/apiKeysDocs";

export function ApiReferenceCard() {
  const { t } = useTranslation();
  const origin = typeof window === "undefined" ? "" : window.location.origin;
  return (
    <Card>
      <CardHeader>
        <CardTitle>{t("apiKeys.reference")}</CardTitle>
      </CardHeader>
      <CardContent>
        <details className="rounded-lg border border-border p-3">
          <summary className="cursor-pointer text-sm font-medium">{t("apiKeys.referenceToggle")}</summary>
          <div className="mt-3 space-y-3 text-xs text-muted-foreground">
            <p>
              <Trans
                i18nKey="apiKeys.docsAuth"
                components={{
                  code: <code />,
                  hdr: <code>X-API-Key: &lt;key&gt;</code>,
                  bearer: <code>Authorization: Bearer &lt;key&gt;</code>,
                }}
              />
            </p>
            <ul className="space-y-3">
              {ENDPOINTS.map((e) => (
                <li key={`${e.method} ${e.path}`} className="min-w-0 [overflow-wrap:anywhere]">
                  <p className="text-foreground">
                    <span className="font-mono font-semibold">{e.method}</span>{" "}
                    <span className="font-mono">/api/ext/v2{e.path.split("?")[0]}</span>{" "}
                    <span className="rounded bg-muted px-1">{e.scope}</span> — {e.desc}
                  </p>
                  <pre className="mt-1 overflow-x-auto rounded bg-muted p-2 font-mono">{curlFor(e, origin)}</pre>
                </li>
              ))}
            </ul>
            <p>
              <Trans
                i18nKey="apiKeys.docsEvents"
                components={{
                  code: <code />,
                  strong: <strong />,
                  sig: <code>X-TDMM-Signature: sha256=HMAC_SHA256(secret, timestamp + &quot;.&quot; + body)</code>,
                }}
              />
            </p>
          </div>
        </details>
      </CardContent>
    </Card>
  );
}
