/** Choose files or drop them. */
import { useRef, useState } from "react";
import { UploadIcon } from "lucide-react";
import { useTranslation } from "react-i18next";

import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";

export function FileDrop({ onFiles, disabled, single }: { onFiles: (files: File[]) => void; disabled?: boolean; single?: boolean }) {
  const { t } = useTranslation();
  const [over, setOver] = useState(false);
  const input = useRef<HTMLInputElement>(null);
  const take = (list: FileList | null) => {
    if (list?.length && !disabled) onFiles(single ? [list[0]] : [...list]);
  };
  return (
    <div
      className={cn("flex min-w-0 flex-col items-center gap-1 rounded-lg border border-dashed border-input p-3 text-center", over && "bg-muted")}
      onDragOver={(e) => {
        e.preventDefault();
        setOver(true);
      }}
      onDragLeave={() => setOver(false)}
      onDrop={(e) => {
        e.preventDefault();
        e.stopPropagation();
        setOver(false);
        take(e.dataTransfer.files);
      }}
    >
      <Button type="button" variant="outline" size="sm" disabled={disabled} onClick={() => input.current?.click()}>
        <UploadIcon />
        {t(single ? "hardwareImport.chooseFile" : "hardwarePage.chooseFiles")}
      </Button>
      <span className="text-xs text-muted-foreground">{t(single ? "hardwareImport.dropHint" : "hardwarePage.dropHint")}</span>
      <input
        ref={input}
        type="file"
        multiple={!single}
        hidden
        aria-label={t(single ? "hardwareImport.chooseFile" : "hardwarePage.chooseFiles")}
        onChange={(e) => {
          take(e.target.files);
          e.target.value = "";
        }}
      />
    </div>
  );
}
