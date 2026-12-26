#!/usr/bin/env python3
"""Offline check of relative links and heading anchors in the Markdown docs.

Usage: check_md_links.py [FILE ...]
With no files it checks README.md, docs/*.md and extension/README.md.
"""

import functools
import re
import sys
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parent.parent

FENCE = re.compile(r"^\s*(`{3,}|~{3,})")
CODE_SPAN = re.compile(r"(`+).+?\1")
# [text](target "title") and ![alt](target); <target> may contain spaces.
INLINE = re.compile(r"\]\(\s*(<[^>]*>|(?:[^()\s]|\([^()\s]*\))+)")
REFERENCE = re.compile(r"^ {0,3}\[[^\]^]+\]:\s*(<[^>]*>|\S+)")
HTML_LINK = re.compile(r"<(?:a|img)\s[^>]*?(?:href|src)=[\"']([^\"']+)", re.IGNORECASE)
HTML_ANCHOR = re.compile(r"<a\s[^>]*?(?:id|name)=[\"']([^\"']+)", re.IGNORECASE)
HEADING = re.compile(r"^ {0,3}#{1,6}\s+(.*?)(?:\s+#+)?\s*$")


def prose_lines(path):
    """Yield (line number, line) for every line outside fenced code blocks."""
    fence = None
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        match = FENCE.match(line)
        if fence:
            if match and match[1].startswith(fence) and line.strip() == match[1]:
                fence = None
        elif match:
            fence = match[1]
        else:
            yield number, line


def slug(heading):
    """GitHub's heading anchor: drop markup and punctuation, hyphenate spaces."""
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", heading)
    text = re.sub(r"<[^>]+>(?=(?:[^`]*`[^`]*`)*[^`]*$)", "", text)
    text = text.replace("`", "").replace("*", "")
    return re.sub(r"[^\w\- ]", "", text.strip().lower()).replace(" ", "-")


@functools.cache
def anchors(path):
    found, counts = set(), {}
    for _, line in prose_lines(path):
        found.update(HTML_ANCHOR.findall(line))
        if match := HEADING.match(line):
            name = slug(match[1])
            seen = counts.get(name, 0)
            counts[name] = seen + 1
            found.add(f"{name}-{seen}" if seen else name)
    return found


def check(path):
    errors = []
    for number, line in prose_lines(path):
        line = CODE_SPAN.sub("", line)
        targets = INLINE.findall(line) + HTML_LINK.findall(line)
        if match := REFERENCE.match(line):
            targets.append(match[1])
        for target in targets:
            target = target.strip("<>")
            if re.match(r"[a-z][a-z0-9+.-]*:|//", target, re.IGNORECASE):
                continue  # external: not checked offline
            file_part, _, anchor = target.partition("#")
            file_part = unquote(file_part.partition("?")[0])
            if not file_part:
                dest = path
            elif file_part.startswith("/"):
                dest = ROOT / file_part.lstrip("/")
            else:
                dest = path.parent / file_part
            if not dest.exists():
                errors.append(f"{path}:{number}: missing file: {target}")
            elif (
                anchor
                and dest.suffix.lower() == ".md"
                and unquote(anchor) not in anchors(dest)
            ):
                errors.append(f"{path}:{number}: missing heading: {target}")
    return errors


def main(argv):
    files = [Path(a) for a in argv] or [
        ROOT / "README.md",
        *sorted((ROOT / "docs").glob("*.md")),
        ROOT / "extension" / "README.md",
    ]
    errors = []
    for path in files:
        errors += check(path) if path.is_file() else [f"{path}: file not found"]
    for error in errors:
        print(error.replace(f"{ROOT}/", ""))
    print(f"{len(files)} files checked, {len(errors)} broken links")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
