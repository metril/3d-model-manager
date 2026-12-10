import { useState } from "react";
import { useTranslation } from "react-i18next";
import { toast } from "sonner";

import { api, ApiError } from "@/api/client";
import type { FileOut } from "@/api/types";
import { rememberLastSlicer, type SlicerOption } from "@/lib/slicers";

interface SlicerLinkResponse {
  url: string;
  expires_at: string;
}

/** Hands a file to a desktop slicer through a signed, short-lived download URL and the slicer's
 * `<scheme>://open?file=<url>` deep link. Shared by `OpenInSlicerButton` and the explorer rows. */
export function useOpenInSlicer(file: Pick<FileOut, "id" | "rel_path">): {
  openIn: (slicer: SlicerOption) => Promise<void>;
  pending: boolean;
} {
  const { t } = useTranslation();
  const [pending, setPending] = useState(false);

  async function openIn(slicer: SlicerOption) {
    rememberLastSlicer(slicer.id);
    setPending(true);
    try {
      const { url } = await api.post<SlicerLinkResponse>(`/files/${file.id}/slicer-link`);
      toast(t("mdSlicer.opening", { slicer: slicer.label }), {
        description: t("mdSlicer.hint", { slicer: slicer.label }),
      });
      window.location.assign(`${slicer.scheme}://open?file=${encodeURIComponent(url)}`);
    } catch (error) {
      toast.error(error instanceof ApiError ? error.detail : t("mdSlicer.couldNotOpen", { path: file.rel_path }));
    } finally {
      setPending(false);
    }
  }

  return { openIn, pending };
}
