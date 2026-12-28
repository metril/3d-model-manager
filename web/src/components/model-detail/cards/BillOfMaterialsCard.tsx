import { useNavigate } from "@tanstack/react-router";
import { useTranslation } from "react-i18next";

import type { ModelDetail } from "@/api/types";
import { GuideCard } from "@/components/guide/GuideCard";
import { GuideWarnings } from "@/components/guide/GuideWarnings";
import { PartsList } from "@/components/guide/PartsList";

export function BillOfMaterialsCard({ model }: { model: ModelDetail }) {
  const { t } = useTranslation();
  const navigate = useNavigate();
  return (
    <GuideCard model={model} title={t("mdPanels.billOfMaterials")}>
      {(guide) => (
        <>
          <GuideWarnings guide={guide} />
          <PartsList
            guide={guide}
            onStep={(step) => void navigate({ to: "/models/$slug/guide", params: { slug: model.slug }, search: { step } })}
          />
        </>
      )}
    </GuideCard>
  );
}
