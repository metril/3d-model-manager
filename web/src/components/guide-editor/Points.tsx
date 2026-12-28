import { PlusIcon, XIcon } from "lucide-react";
import { useTranslation } from "react-i18next";

import type { GuideVector } from "@/api/types";
import { Button } from "@/components/ui/button";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { COMPACT, NumberInput } from "./fields";

const midpoint = (a: GuideVector, b: GuideVector) => a.map((v, i) => (v + b[i]) / 2) as GuideVector;

/** A path's points, edited as numbers. */
export function Points({ path, disabled = false, onChange }: { path: GuideVector[]; disabled?: boolean; onChange: (path: GuideVector[]) => void }) {
  const { t } = useTranslation();
  return (
    <Popover>
      <PopoverTrigger asChild>
        <Button type="button" variant="outline" className={COMPACT} disabled={disabled} title={disabled ? t("guideEditor.pickOne") : undefined}>
          {t("guideEditor.pointCount", { count: path.length })}
        </Button>
      </PopoverTrigger>
      <PopoverContent align="end" className="max-h-80 w-80 max-w-[calc(100vw-1rem)] overflow-y-auto">
        <div className="grid grid-cols-[1rem_repeat(3,minmax(0,1fr))_1.75rem] items-center gap-1 text-xs text-muted-foreground">
          <span />
          <span>X</span>
          <span>Y</span>
          <span>Z</span>
          <span />
          {path.map((point, i) => (
            <div key={i} className="contents">
              <span>{i + 1}</span>
              {point.map((v, axis) => (
                <NumberInput
                  key={axis}
                  className="w-full"
                  aria-label={t("guideEditor.pointAxis", { n: i + 1, axis: "XYZ"[axis] })}
                  min={-100000}
                  max={100000}
                  value={v}
                  onValue={(n) =>
                    n !== null && onChange(path.map((p, k) => (k === i ? (p.map((c, a) => (a === axis ? n : c)) as GuideVector) : p)))
                  }
                />
              ))}
              <Button
                type="button"
                variant="ghost"
                size="icon-sm"
                disabled={path.length <= 2}
                aria-label={t("guideEditor.removePoint", { n: i + 1 })}
                onClick={() => onChange(path.filter((_, k) => k !== i))}
              >
                <XIcon />
              </Button>
            </div>
          ))}
        </div>
        <Button
          type="button"
          variant="outline"
          disabled={path.length >= 10}
          onClick={() => onChange([...path.slice(0, -1), midpoint(path[path.length - 2], path[path.length - 1]), path[path.length - 1]])}
        >
          <PlusIcon />
          {t("guideEditor.addPoint")}
        </Button>
      </PopoverContent>
    </Popover>
  );
}
