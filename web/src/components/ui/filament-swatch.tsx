import { cn } from "@/lib/utils"
import { normalizeHex } from "@/components/ui/filament-chip"

const SIZE = { sm: "size-3", md: "size-3.5" } as const

/** Small rounded-square filament colour. Fixed size, so rows never shift. */
export function FilamentSwatch({
  color,
  size = "md",
  className,
}: {
  color?: string | null
  size?: keyof typeof SIZE
  className?: string
}) {
  const hex = normalizeHex(color)
  return (
    <span
      aria-hidden="true"
      data-slot="filament-swatch"
      className={cn(
        SIZE[size],
        "inline-block shrink-0 rounded-[3px] border",
        hex ? "border-foreground/30" : "border-dashed border-muted-foreground/40 bg-muted",
        className,
      )}
      style={hex ? { backgroundColor: hex } : undefined}
    />
  )
}
