/** "Edit" or "Create guide", for people who may change the model's guide. */
import { Link } from "@tanstack/react-router";
import { PencilIcon, PlusIcon } from "lucide-react";
import { useTranslation } from "react-i18next";

import { useAuth } from "@/api/auth";
import { useGuideOutline } from "@/api/guides";
import type { ModelDetail } from "@/api/types";
import { Button } from "@/components/ui/button";
import { can, isOwnerOrAdmin } from "@/lib/permissions";

export function EditGuideButton({ model, create = false, large = false }: { model: ModelDetail; create?: boolean; large?: boolean }) {
  const { t } = useTranslation();
  const me = useAuth().data;
  const guide = useGuideOutline(model.current_revision?.id).data;
  const allowed =
    guide?.can_edit ??
    (model.current_revision != null && can(me, "library:write") && isOwnerOrAdmin(me, model.created_by_user_id));
  if (!allowed) return null;
  return (
    <Button asChild variant="outline" size={large || create ? "default" : "sm"} className={large ? "h-10" : undefined}>
      <Link to="/models/$slug/guide/edit" params={{ slug: model.slug }}>
        {create ? <PlusIcon /> : <PencilIcon />}
        {t(create ? "guideEditor.create" : "common.edit")}
      </Link>
    </Button>
  );
}
