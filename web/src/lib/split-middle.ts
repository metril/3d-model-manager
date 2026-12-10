/** Split `text` into a shrinkable head and a fixed tail. The tail is the last
 * `tailChars` characters, grown to include the whole extension (from the last
 * `.`) when that is longer. Returns an empty tail when the text is too short
 * to need splitting. */
export function splitMiddle(text: string, tailChars: number): { head: string; tail: string } {
  const ext = /(\.[a-z0-9]{1,5}){1,2}$/i.exec(text)
  const extLen = ext && ext.index > 0 ? ext[0].length : 0
  const n = Math.max(tailChars, extLen)
  if (text.length <= n) return { head: text, tail: "" }
  return { head: text.slice(0, text.length - n), tail: text.slice(text.length - n) }
}
