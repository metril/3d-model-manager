import { splitMiddle } from "@/lib/split-middle"
import { cn } from "@/lib/utils"

/** CSS-only middle truncation for file names: `head…tail.ext`. The head
 * ellipsizes, the tail (incl. extension) never shrinks. Full text is exposed
 * via `title` and an sr-only copy. The parent must allow this to shrink (min-w-0). */
function MiddleTruncate({
  text,
  tailChars = 12,
  title,
  className,
}: {
  text: string
  tailChars?: number
  title?: string
  className?: string
}) {
  const { head, tail } = splitMiddle(text, tailChars)
  return (
    <span data-slot="middle-truncate" className={cn("flex min-w-0", className)} title={title ?? text}>
      {tail ? (
        <>
          <span className="sr-only">{text}</span>
          <span aria-hidden="true" className="min-w-0 truncate">
            {head}
          </span>
          <span aria-hidden="true" className="shrink-0 whitespace-pre">
            {tail}
          </span>
        </>
      ) : (
        <span className="min-w-0 truncate">{head}</span>
      )}
    </span>
  )
}

export { MiddleTruncate }
