import type { GuideNote } from "@/api/types";
import { MARKDOWN_CLASSNAME, renderMarkdown } from "@/lib/markdown";
import { cn } from "@/lib/utils";

export function GuideNotes({ notes }: { notes: GuideNote[] }) {
  return notes.map((note) => (
    <section key={note.id} className="min-w-0 space-y-1">
      <h3 className="text-sm font-semibold break-words">{note.title}</h3>
      <div className={cn(MARKDOWN_CLASSNAME, "break-words")} dangerouslySetInnerHTML={{ __html: renderMarkdown(note.text) }} />
    </section>
  ));
}
