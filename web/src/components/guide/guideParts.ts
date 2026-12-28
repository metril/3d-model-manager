/** Which 3D components a guide part is, and which steps use it. */
import type { GuideOut, GuidePart, GuideStep } from "@/api/types";

interface Component {
  id: string;
  ref: { path: string; part: string | null };
}

export function partComponents(part: GuidePart, components: Component[]): string[] {
  return components
    .filter((c) => c.ref.path === part.ref.path && c.ref.part === (part.ref.part ?? null))
    .map((c) => c.id);
}

/** A step uses a part it lists, or whose component one of its actions names. */
export function stepsUsing(guide: GuideOut, part: GuidePart, components: Component[]): GuideStep[] {
  const ids = new Set(partComponents(part, components));
  return guide.sections
    .flatMap((s) => s.steps)
    .filter(
      (step) =>
        step.parts.some((p) => p.part === part.id) ||
        step.actions.some((a) => [...a.adds, ...a.moves].some((ref) => ids.has(ref.component))),
    );
}
