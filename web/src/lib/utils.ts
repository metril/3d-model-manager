import { clsx, type ClassValue } from "clsx"
import { extendTailwindMerge } from "tailwind-merge"

// A later `text-*` size keeps an earlier `leading-*`, as it does in Tailwind's
// own CSS; by default tailwind-merge drops it and the line height changes.
const twMerge = extendTailwindMerge({
  override: { conflictingClassGroups: { "font-size": [] } },
})

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs))
}
