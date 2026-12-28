/** Small pieces shared by the docs rows and the key box. */
import { Fragment } from "react";
import { CheckIcon } from "lucide-react";
import { useTranslation } from "react-i18next";

import { cn } from "@/lib/utils";

const METHOD_TONES: Record<string, string> = {
  GET: "bg-state-printing/15 text-state-printing",
  POST: "bg-success/15 text-success",
  PUT: "bg-warning/15 text-warning",
  PATCH: "bg-warning/15 text-warning",
  DELETE: "bg-destructive/15 text-destructive",
};

export function MethodBadge({ method }: { method: string }) {
  return (
    <span className={cn("rounded-md text-center font-mono text-xs leading-6 font-semibold", METHOD_TONES[method])}>
      {method}
    </span>
  );
}

/** `held`: the key has it; `lacking`: it doesn't; `plain`: there is no key. */
export function ScopeChip({
  state,
  check = false,
  className,
  children,
}: {
  state: "held" | "lacking" | "plain";
  check?: boolean;
  className?: string;
  children: React.ReactNode;
}) {
  const { t } = useTranslation();
  return (
    <span
      data-state={state}
      className={cn(
        "inline-flex h-6 items-center justify-center gap-1 rounded-md border text-xs whitespace-nowrap",
        state === "held" && "border-primary/50 bg-primary/15 text-foreground",
        state === "lacking" && "border-dashed text-muted-foreground",
        state === "plain" && "text-muted-foreground",
        className,
      )}
    >
      {children}
      {/* Its room is kept, so what follows never moves. */}
      {check && <CheckIcon className={cn("size-3.5 shrink-0", state !== "held" && "invisible")} aria-hidden />}
      {state !== "plain" && (
        <span className="sr-only"> ({state === "held" ? t("apiDocs.chipHeld") : t("apiDocs.chipLacking")})</span>
      )}
    </span>
  );
}

/** Words in single (or double) backticks as code. */
export function Prose({ text }: { text: string }) {
  return text.split(/(``[^`]+``|`[^`]+`)/).map((part, i) => (
    <Fragment key={i}>
      {i % 2 ? <code className="font-mono text-[0.93em]">{part.replace(/^`+|`+$/g, "")}</code> : part}
    </Fragment>
  ));
}

/** Paragraphs and "- " lists, built as elements: never HTML. A
 * single paragraph is left inline. */
export function Description({ text }: { text: string }) {
  const blocks: { list: boolean; lines: string[] }[] = [];
  let open = false;
  for (const raw of text.split("\n")) {
    const line = raw.trim();
    const last = blocks.at(-1);
    if (!line) open = false;
    else if (line.startsWith("- ")) {
      if (open && last?.list) last.lines.push(line.slice(2));
      else blocks.push({ list: true, lines: [line.slice(2)] });
      open = true;
    } else if (open && last) {
      // A wrapped line carries on the paragraph or the list item.
      if (last.list && !/^\s/.test(raw)) blocks.push({ list: false, lines: [line] });
      else last.lines[last.lines.length - 1] += ` ${line}`;
    } else {
      blocks.push({ list: false, lines: [line] });
      open = true;
    }
  }
  if (blocks.length === 1 && !blocks[0].list) return <Prose text={blocks[0].lines[0]} />;
  return (
    <div className="space-y-2">
      {blocks.map((block, i) =>
        block.list ? (
          <ul key={i} className="list-disc space-y-1 pl-5">
            {block.lines.map((line, j) => (
              <li key={j}>
                <Prose text={line} />
              </li>
            ))}
          </ul>
        ) : (
          <p key={i}>
            <Prose text={block.lines[0]} />
          </p>
        ),
      )}
    </div>
  );
}

/** A path that wraps at its slashes. */
export function Path({ path }: { path: string }) {
  return (
    <code className="min-w-0 font-mono text-[0.93em] [overflow-wrap:anywhere]">
      {path.split("/").map((part, i) => (
        <Fragment key={i}>
          {i > 0 && (
            <>
              <wbr />/
            </>
          )}
          {part}
        </Fragment>
      ))}
    </code>
  );
}
