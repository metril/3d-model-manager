import { useTranslation } from "react-i18next";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { FileExplorer } from "@/components/model-detail/explorer/FileExplorer";
import type { FileOut, ModelDetail } from "@/api/types";

/** Right-column card hosting the file explorer. `onViewIn3D` hands a file
 * off to the studio surface above (docs are never studio-viewable). */
export function FilesDocsCard({
  model,
  onViewIn3D,
  fill,
}: {
  model: ModelDetail;
  onViewIn3D?: (file: FileOut) => void;
  /** Fill the host panel (the explorer list is then the only scroller). */
  fill?: boolean;
}) {
  const { t } = useTranslation();
  // Docked: the tab and the explorer breadcrumb already say "Files", so skip the card frame.
  if (fill)
    return (
      <div className="h-full min-h-64">
        <h2 className="sr-only">{t("mdCards.files")}</h2>
        <FileExplorer model={model} onViewIn3D={onViewIn3D} fill />
      </div>
    );
  return (
    <Card>
      <CardHeader>
        <CardTitle>{t("mdCards.files")}</CardTitle>
      </CardHeader>
      <CardContent>
        <FileExplorer model={model} onViewIn3D={onViewIn3D} />
      </CardContent>
    </Card>
  );
}
