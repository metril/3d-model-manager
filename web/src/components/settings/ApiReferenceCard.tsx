/** Pointer to the API docs page for the scoped-key surface. */
import { Link } from "@tanstack/react-router";
import { ExternalLinkIcon } from "lucide-react";
import { Trans, useTranslation } from "react-i18next";

import { Button } from "@/components/ui/button";
import { Card, CardAction, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";

export function ApiReferenceCard() {
  const { t } = useTranslation();
  return (
    <Card>
      <CardHeader>
        <CardTitle>{t("apiKeys.reference")}</CardTitle>
        <CardDescription>
          <Trans i18nKey="apiKeys.referenceDesc" components={{ code: <code /> }} />
        </CardDescription>
        <CardAction>
          <Button asChild size="sm">
            <Link to="/api-docs">
              <ExternalLinkIcon aria-hidden /> {t("apiKeys.openDocs")}
            </Link>
          </Button>
        </CardAction>
      </CardHeader>
    </Card>
  );
}
