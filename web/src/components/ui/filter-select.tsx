/** The one control of a filter panel: a dropdown, or a box of the same size to type in. */
import { nativeSelectClass } from "@/components/ui/native-select";
import { cn } from "@/lib/utils";

const BASE = cn(nativeSelectClass, "w-full min-w-0 text-ellipsis");
/** A filter that is on: seen by colour, never by size. */
const ON = "border-primary/60 bg-primary/15 text-primary dark:bg-primary/15";

export function FilterSelect({ label, value, onChange, options, on = value !== "", disabled }: {
  label: string;
  value: string;
  onChange: (value: string) => void;
  options: [value: string, name: string][];
  /** Whether it narrows the list; by default, any value but "". */
  on?: boolean;
  disabled?: boolean;
}) {
  return (
    <div className="px-2">
      <select aria-label={label} title={options.find(([v]) => v === value)?.[1]} data-filter className={cn(BASE, "[&>option]:bg-card [&>option]:text-foreground", on && ON)} value={value} disabled={disabled} onChange={(e) => onChange(e.target.value)}>
        {options.map(([v, name]) => <option key={v} value={v}>{name}</option>)}
      </select>
    </div>
  );
}

export function FilterInput({ label, placeholder, value, invalid, onChange }: { label: string; placeholder: string; value: string; invalid: boolean; onChange: (value: string) => void }) {
  return (
    <input data-filter inputMode="decimal" aria-label={label} aria-invalid={invalid || undefined} maxLength={12} placeholder={placeholder} value={value} onChange={(e) => onChange(e.target.value)}
        className={cn(BASE, "tabular-nums placeholder:text-muted-foreground aria-invalid:border-destructive", value && ON)} />
  );
}
