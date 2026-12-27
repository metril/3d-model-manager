// Plural-form rules for the locale checker (shared with its unit test).
const SUFFIX = /_(zero|one|two|few|many|other)$/;
// "file(s)", not the unit "Soak (s)".
const LAZY_PLURAL = /\w\((s|es|ies)\)/;
// A number under any other name, followed by a countable noun.
const BARE_COUNT =
  /\{\{(?!count\b)[^}]+\}\}[ /](?:(?!and\b|or\b|to\b|with\b)[a-z-]+ )?(models|files|prints|spools|tags|items|jobs|printers|plates|copies|objects|parts|slots|errors|warnings|days|hours|minutes|frames|layers|messages|runs|entries|results|profiles|folders|photos|notes|members|collections|projects|filaments)\b/i;
// Keys whose number is never 1.
const NEVER_ONE = new Set([
  "archiveX.compare.max",
  "mdCombine.atMost",
  "plate.seedsTruncated",
  "schedules.every.minutes",
  "schedules.every.hours",
  "schedules.every.days",
  "shell.allCollectionsN",
  "spoolAdmin.toolbar.capBulk",
  "spoolAdmin.toolbar.capLabels",
]);

/** Problems in a (nested) locale object: a plural form without its sibling
 * `_one`/`_other` counterpart, or a `{{count}}` string with no plural forms. */
export function pluralProblems(obj, prefix = "") {
  const out = [];
  for (const [k, v] of Object.entries(obj)) {
    if (v && typeof v === "object") {
      out.push(...pluralProblems(v, `${prefix}${k}.`));
      continue;
    }
    const path = `${prefix}${k}`;
    if (typeof v === "string") {
      if (LAZY_PLURAL.test(v)) out.push(`${path}: "(s)" instead of _one/_other`);
      else if (!SUFFIX.test(k) && !NEVER_ONE.has(path) && BARE_COUNT.test(v))
        out.push(`${path}: a count before a noun needs {{count}} with _one/_other`);
    }
    if (/_(one|other)$/.test(k)) {
      const base = k.replace(/_(one|other)$/, "");
      const sibling = base + (k.endsWith("_one") ? "_other" : "_one");
      if (!(sibling in obj)) out.push(`${path}: missing ${sibling}`);
    } else if (!SUFFIX.test(k) && typeof v === "string" && v.includes("{{count}}")) {
      if (!(`${k}_one` in obj) || !(`${k}_other` in obj)) out.push(`${path}: {{count}} without _one/_other`);
    }
  }
  return out;
}
