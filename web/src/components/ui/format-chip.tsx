import { Badge } from "@/components/ui/badge";
import { cn } from "@/lib/utils";
import type { FileOut } from "@/api/types";

type ChipTone = "mesh" | "cad" | "project" | "sliced" | "doc" | "image" | "other";

const TONES: Record<ChipTone, string> = {
  mesh: "bg-sky-500/15 text-sky-800 dark:text-sky-300",
  cad: "bg-violet-500/15 text-violet-800 dark:text-violet-300",
  project: "bg-amber-500/15 text-amber-800 dark:text-amber-300",
  sliced: "bg-emerald-500/15 text-emerald-800 dark:text-emerald-300",
  doc: "bg-slate-500/15 text-slate-700 dark:text-slate-300",
  image: "bg-pink-500/15 text-pink-800 dark:text-pink-300",
  other: "bg-muted text-muted-foreground",
};

function toneOf(file: Pick<FileOut, "kind" | "format">): ChipTone {
  if (file.format === "3mf") return "project";
  switch (file.kind) {
    case "mesh":
    case "cad":
    case "doc":
    case "image":
    case "sliced":
      return file.kind;
    case "gcode":
      return "sliced";
    default:
      return "other";
  }
}

function formatLabel(format: string): string {
  if (format === "gcode_3mf") return "GCODE";
  return format.toUpperCase();
}

/** Small extension chip, tinted by file kind. */
export function FormatChip({ file, className }: { file: Pick<FileOut, "kind" | "format">; className?: string }) {
  return (
    <Badge variant="ghost" data-tone={toneOf(file)} className={cn("h-[18px] px-1.5 font-mono text-[10px] uppercase", TONES[toneOf(file)], className)}>
      {formatLabel(file.format)}
    </Badge>
  );
}
