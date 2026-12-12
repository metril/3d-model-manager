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
  return (
    <Card className={fill ? "h-full min-h-64" : undefined}>
      <CardHeader>
        <CardTitle>{t("mdCards.files")}</CardTitle>
      </CardHeader>
      <CardContent className={fill ? "min-h-0 flex-1" : undefined}>
        <FileExplorer model={model} onViewIn3D={onViewIn3D} fill={fill} />
      </CardContent>
    </Card>
  );
}
