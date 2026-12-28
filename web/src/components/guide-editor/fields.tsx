import { useState, type ComponentProps, type FormEvent, type ReactNode } from "react";
import { useTranslation } from "react-i18next";

import { Button } from "@/components/ui/button";
import { DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { FormDialog } from "@/components/ui/form-dialog";
import { Input } from "@/components/ui/input";
import { nativeSelectClass } from "@/components/ui/native-select";
import { Textarea } from "@/components/ui/textarea";
import { cn } from "@/lib/utils";

/** The one compact control width; anything else fills. */
export const COMPACT = "w-[110px]";

/** Label before control, at one label width. */
export function Row({ label, htmlFor, children }: { label: string; htmlFor?: string; children: ReactNode }) {
  return (
    <div className="grid grid-cols-[5rem_minmax(0,1fr)] items-start gap-2">
      <label htmlFor={htmlFor} className="flex h-8 items-center text-muted-foreground">
        {label}
      </label>
      <div className="flex min-w-0 flex-wrap items-center gap-2">{children}</div>
    </div>
  );
}

/** Keeps what is typed; reports only numbers in range (`null`: emptied). */
export function NumberInput({
  value,
  onValue,
  min = 0,
  max,
  integer,
  optional,
  unit,
  className,
  ...props
}: Omit<ComponentProps<typeof Input>, "value" | "onChange" | "min" | "max"> & {
  value: number | null | undefined;
  onValue: (value: number | null) => void;
  /** With `positive` numbers pass a tiny minimum. */
  min?: number;
  max: number;
  integer?: boolean;
  optional?: boolean;
  unit?: string;
}) {
  const [text, setText] = useState(value == null ? "" : String(value));
  const [seen, setSeen] = useState(value);
  if (seen !== value) {
    setSeen(value);
    if ((text === "" ? null : Number(text)) !== (value ?? null)) setText(value == null ? "" : String(value));
  }
  return (
    <span className={cn("relative block shrink-0", COMPACT, className)}>
      <Input
        {...props}
        inputMode={integer ? "numeric" : "decimal"}
        className={cn("text-right tabular-nums", unit && "pr-10", props["aria-invalid"] && "aria-invalid:border-amber-500 aria-invalid:ring-0 dark:aria-invalid:border-amber-500")}
        value={text}
        onChange={(event) => {
          const next = event.target.value;
          setText(next);
          if (next.trim() === "") {
            if (optional) onValue(null);
            return;
          }
          const n = Number(next);
          if (Number.isFinite(n) && n >= min && n <= max && (!integer || Number.isInteger(n))) onValue(n);
        }}
        onBlur={() => setText(value == null ? "" : String(value))}
      />
      {unit && (
        <span aria-hidden className="pointer-events-none absolute inset-y-0 right-2.5 flex items-center text-xs text-muted-foreground">
          {unit}
        </span>
      )}
    </span>
  );
}

export interface Field {
  placeholder?: string;
  /** Words offered while typing. */
  list?: string[];
  key: string;
  label: string;
  type?: "text" | "textarea" | "number" | "select";
  options?: { value: string; label: string }[];
  required?: boolean;
  maxLength?: number;
}

/** A small form over string values; `onSubmit` may refuse by returning a message. */
export function EditDialog({
  title,
  description,
  fields,
  initial,
  submitLabel,
  onSubmit,
  onClose,
  busy,
  extra,
}: {
  /** Below the fields, inside the form. */
  extra?: ReactNode;
  title: string;
  description?: string;
  fields: Field[] | ((values: Record<string, string>) => Field[]);
  initial: Record<string, string>;
  submitLabel?: string;
  /** `touched`: the fields changed since the form opened. */
  onSubmit: (values: Record<string, string>, touched: ReadonlySet<string>) => string | void | Promise<string | void>;
  onClose: () => void;
  busy?: boolean;
}) {
  const { t } = useTranslation();
  const [values, setValues] = useState(initial);
  const [opened] = useState(initial);
  const [error, setError] = useState<string | null>(null);
  const shown = typeof fields === "function" ? fields(values) : fields;
  const touched = new Set(Object.keys(values).filter((k) => values[k] !== opened[k]));
  const dirty = touched.size > 0;

  async function submit(event: FormEvent) {
    event.preventDefault();
    // Portalled, but React still bubbles it to any form around the trigger.
    event.stopPropagation();
    const refused = await onSubmit(values, touched);
    if (refused) setError(refused);
    else onClose();
  }

  return (
    <FormDialog open onOpenChange={(open) => !open && onClose()} dirty={dirty} busy={busy} className="sm:max-w-md">
      <form onSubmit={submit} className="grid min-w-0 gap-3">
        <DialogHeader>
          <DialogTitle>{title}</DialogTitle>
          {description && <DialogDescription>{description}</DialogDescription>}
        </DialogHeader>
        <div className="grid max-h-[60svh] gap-2 overflow-y-auto p-0.5">
          {shown.map((field) => {
            const id = `edit-${field.key}`;
            const common = {
              id,
              value: values[field.key] ?? "",
              required: field.required,
              onChange: (e: { target: { value: string } }) => {
                setError(null);
                setValues((v) => ({ ...v, [field.key]: e.target.value }));
              },
            };
            return (
              <Row key={field.key} label={field.label} htmlFor={id}>
                {field.type === "select" ? (
                  <select {...common} className={cn(nativeSelectClass, "w-full min-w-0")}>
                    {field.options!.map((o) => (
                      <option key={o.value} value={o.value}>
                        {o.label}
                      </option>
                    ))}
                  </select>
                ) : field.type === "textarea" ? (
                  <Textarea {...common} maxLength={field.maxLength} />
                ) : (
                  <Input
                    {...common}
                    maxLength={field.maxLength}
                    placeholder={field.placeholder}
                    list={field.list ? `${id}-list` : undefined}
                    className={field.type === "number" ? COMPACT : undefined}
                    inputMode={field.type === "number" ? "decimal" : undefined}
                  />
                )}
                {field.list && (
                  <datalist id={`${id}-list`}>
                    {field.list.map((v) => (
                      <option key={v} value={v} />
                    ))}
                  </datalist>
                )}
              </Row>
            );
          })}
          {extra}
        </div>
        {error && (
          <p role="alert" className="text-destructive">
            {error}
          </p>
        )}
        <DialogFooter showCloseButton closeLabel={t("common.cancel")}>
          <Button type="submit" disabled={busy}>
            {submitLabel ?? t("guideEditor.done")}
          </Button>
        </DialogFooter>
      </form>
    </FormDialog>
  );
}

