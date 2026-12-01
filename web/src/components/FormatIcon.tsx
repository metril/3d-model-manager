import { createElement } from "react";
import type { LucideProps } from "lucide-react";

import type { BlobFormat } from "@/api/types";
import { formatIcon } from "@/lib/formatMeta";

/** Renders the icon for a blob format (stable lookup, no component created in render). */
export function FormatIcon({ format, ...props }: { format: BlobFormat | undefined } & LucideProps) {
  return createElement(formatIcon(format), props);
}
