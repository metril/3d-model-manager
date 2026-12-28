import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { MinusIcon, PlusIcon } from "lucide-react";
import { useTranslation } from "react-i18next";
import { toast } from "sonner";

import { usePatchStock } from "@/api/hardwareStock";
import type { HardwareStockPart } from "@/api/types";
import { COMPACT } from "@/components/guide-editor/fields";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { failure, makerName } from "@/lib/hardware";
import { cn } from "@/lib/utils";

/** A text field that saves what changed on blur or Enter; Escape puts it back. */
export function SavedInput({
  value,
  onSave,
  className,
  ...props
}: Omit<React.ComponentProps<typeof Input>, "value" | "onChange"> & { value: string; onSave: (text: string) => void }) {
  const [text, setText] = useState(value);
  const [seen, setSeen] = useState(value);
  // What Enter already saved, so that leaving the field does not save it again.
  const sent = useRef<string | null>(null);
  if (seen !== value) {
    setSeen(value);
    setText(value);
  }
  const save = () => {
    if (text !== value && text !== sent.current) onSave(text);
    sent.current = text;
  };
  return (
    <Input
      {...props}
      value={text}
      className={className}
      onChange={(event) => {
        sent.current = null;
        setText(event.target.value);
      }}
      onBlur={save}
      onKeyDown={(event) => {
        if (event.key === "Enter") save();
        if (event.key === "Escape" && text !== value) {
          event.stopPropagation();
          setText(value);
        }
      }}
    />
  );
}

/** `-` amount `+` of one's own row. */
export function Amount({ part, name }: { part: HardwareStockPart; name: string }) {
  const { t } = useTranslation();
  const patch = usePatchStock(part.id);
  const [refused, setRefused] = useState(0);
  const full = `${name}, ${makerName(t, part.source)}`;
  const send = (body: { quantity: number } | { add: number }) =>
    patch.mutate(body, {
      onError: (error) => {
        setRefused((n) => n + 1);
        toast.error(failure(error, t("hardwarePage.saveFailed")));
      },
    });
  const none = part.quantity <= 0;
  return (
    <span className="flex shrink-0 items-center gap-1">
      <Button
        type="button"
        variant="outline"
        size="icon"
        aria-label={t("hardwarePage.less", { name: full })}
        aria-disabled={none || undefined}
        title={none ? t("hardwarePage.noneLeft") : undefined}
        className="aria-disabled:opacity-50"
        onClick={() => !none && send({ add: -Math.min(1, part.quantity) })}
      >
        <MinusIcon />
      </Button>
      <SavedInput
        key={refused}
        inputMode="decimal"
        aria-label={t("hardwarePage.amountOf", { name: full })}
        className={cn("text-right tabular-nums", COMPACT)}
        value={String(part.quantity)}
        onSave={(text) => {
          const n = Number(text.trim().replace(",", "."));
          if (text.trim() && Number.isFinite(n) && n >= 0) send({ quantity: n });
          else {
            setRefused((x) => x + 1);
            toast.error(t("hardwarePage.badAmount"));
          }
        }}
      />
      <Button type="button" variant="outline" size="icon" aria-label={t("hardwarePage.more", { name: full })} onClick={() => send({ add: 1 })}>
        <PlusIcon />
      </Button>
    </span>
  );
}

/** The end of a paged list: reads on as it comes near, or by its button. */
export function LoadMore({ more, loading, failed, onMore }: { more: boolean; loading: boolean; failed: boolean; onMore: () => void }) {
  const { t } = useTranslation();
  const latest = useRef({ loading, failed, onMore });
  useEffect(() => {
    latest.current = { loading, failed, onMore };
  });
  const watch = useCallback((node: HTMLElement | null) => {
    // The node's own window: a panel may be popped out.
    const view = node?.ownerDocument.defaultView;
    if (!node || !view?.IntersectionObserver) return;
    const observer = new view.IntersectionObserver(
      ([entry]) => {
        const now = latest.current;
        if (entry?.isIntersecting && !now.loading && !now.failed) now.onMore();
      },
      { rootMargin: "300px" },
    );
    observer.observe(node);
    return () => observer.disconnect();
  }, []);
  if (!more) return null;
  return (
    <div className="relative flex justify-center">
      {/* Keyed by loading so a short page that stays in view reads on again. The
          button is not: remounting it would drop the focus on it. */}
      <span key={String(loading)} ref={watch} aria-hidden className="pointer-events-none absolute inset-0" />
      <Button type="button" variant="outline" aria-disabled={loading || undefined} onClick={() => !loading && onMore()}>
        {t("hardwarePage.loadMore")}
      </Button>
    </div>
  );
}

export function Heading({ className, children }: { className: string; children: ReactNode }) {
  return <div role="row" className={cn(className, "h-9 border-b border-border text-xs font-medium text-muted-foreground")}>{children}</div>;
}
