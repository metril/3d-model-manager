/** The count of a step's open comments (or the guide's), opening them. */
import { useState } from "react";
import { MessageSquareIcon } from "lucide-react";
import { useTranslation } from "react-i18next";

import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import { CommentsDialog } from "./CommentsDialog";

export function CommentsButton({
  revisionId,
  stepId,
  count = 0,
  large = false,
  onStep,
}: {
  revisionId: number;
  /** Absent: the whole guide's. */
  stepId?: string;
  count?: number;
  large?: boolean;
  /** Goes to a step named in the whole guide's list. */
  onStep?: (stepId: string) => void;
}) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  return (
    <>
      <Button
        type="button"
        variant="outline"
        size={large ? "default" : "sm"}
        // One width, whatever the count.
        className={cn("w-16 shrink-0 tabular-nums", large && "h-10")}
        aria-label={t(stepId ? "guideComments.stepButton" : "guideComments.guideButton", { count })}
        title={t("guideComments.title")}
        onClick={() => setOpen(true)}
      >
        <MessageSquareIcon />
        {count > 999 ? "999+" : count}
      </Button>
      {open && (
        <CommentsDialog revisionId={revisionId} stepId={stepId} onStep={onStep} onClose={() => setOpen(false)} />
      )}
    </>
  );
}
