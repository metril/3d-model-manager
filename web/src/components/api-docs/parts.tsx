/** Small pieces shared by the docs rows and the key box. */
import { Fragment } from "react";
import { CheckIcon } from "lucide-react";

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
      {check && state === "held" && <CheckIcon className="size-3.5" aria-hidden />}
      {children}
    </span>
  );
}

/** Backticked words as code. */
export function Prose({ text }: { text: string }) {
  return text
    .split("`")
    .map((part, i) => <Fragment key={i}>{i % 2 ? <code className="font-mono text-[0.93em]">{part}</code> : part}</Fragment>);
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
