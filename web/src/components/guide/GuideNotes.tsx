import { useMemo } from "react";

import type { GuideNote } from "@/api/types";
import { MARKDOWN_CLASSNAME, renderMarkdown } from "@/lib/markdown";
import { cn } from "@/lib/utils";

function Note({ note }: { note: GuideNote }) {
  const html = useMemo(() => renderMarkdown(note.text), [note.text]);
  return (
    <section className="min-w-0 space-y-1">
      <h3 className="text-sm font-semibold break-words">{note.title}</h3>
      <div className={cn(MARKDOWN_CLASSNAME, "break-words")} dangerouslySetInnerHTML={{ __html: html }} />
    </section>
  );
}

export function GuideNotes({ notes }: { notes: GuideNote[] }) {
  return notes.map((note) => <Note key={note.id} note={note} />);
}
