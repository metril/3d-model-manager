import { useNavigate } from "@tanstack/react-router";
import { useTranslation } from "react-i18next";

import type { ModelDetail } from "@/api/types";
import { AddToProjectButton } from "@/components/guide/AddToProjectButton";
import { PartsCsvButton } from "@/components/guide/PartsCsvButton";
import { GuideCard } from "@/components/guide/GuideCard";
import { GuideWarnings } from "@/components/guide/GuideWarnings";
import { PartsList } from "@/components/guide/PartsList";

export function BillOfMaterialsCard({ model }: { model: ModelDetail }) {
  const { t } = useTranslation();
  const navigate = useNavigate();
  return (
    <GuideCard
      model={model}
      title={t("mdPanels.billOfMaterials")}
      action={(guide) => (
        <div className="flex flex-wrap justify-end gap-2">
          <AddToProjectButton guide={guide} />
          <PartsCsvButton revisionId={guide.revision_id} />
        </div>
      )}
    >
      {(guide) => (
        <>
          <GuideWarnings guide={guide} />
          <PartsList
            model={model}
            guide={guide}
            onStep={(step) => void navigate({ to: "/models/$slug/guide", params: { slug: model.slug }, search: { step } })}
          />
        </>
      )}
    </GuideCard>
  );
}
