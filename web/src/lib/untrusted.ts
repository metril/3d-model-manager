const MAX = 60;

/**
 * A name chosen by a stranger, made safe to show: no control, bidi or other invisible
 * characters, no piles of combining marks, one line, at most 60 characters.
 */
export function cleanName(name: string): string {
  const flat = name
    .replace(/[\s\p{Zl}\p{Zp}]+/gu, " ")
    .replace(/[\p{C}\p{Default_Ignorable_Code_Point}]/gu, "")
    .replace(/(\p{M}{2})\p{M}+/gu, "$1")
    .replace(/ {2,}/g, " ")
    .trim();
  const chars = [...flat];
  return chars.length > MAX ? `${chars.slice(0, MAX - 1).join("").trimEnd()}…` : flat;
}
