"""Check that every titled code listing in a chapter matches the file at that chapter's tag.

Usage: python tools/check_listings.py concepts/03-streaming.md ch03

A listing is a fenced block with a title, e.g. ```python title="gatey/app.py".
It matches when its text appears, as a whole, in the file as committed at the tag
(so excerpts of a file are allowed). Prints OK or one line per mismatch; exits 1
on any mismatch.
"""

from __future__ import annotations

import re
import subprocess
import sys

_BLOCK = re.compile(r'^```[a-z]*\s+title="([^"]+)"\n(.*?)\n```$', re.M | re.S)


def titled_blocks(markdown: str) -> list[tuple[str, str]]:
    return [(m.group(1), m.group(2)) for m in _BLOCK.finditer(markdown)]


def mismatch(file_text: str, block: str) -> str | None:
    """None if the block appears in the file; otherwise a short description of where it diverges."""
    if block in file_text:
        return None
    lines = block.splitlines()
    for i in range(len(lines), 0, -1):  # the longest leading run of the block that does appear
        if "\n".join(lines[:i]) in file_text:
            return f"diverges at listing line {i + 1}: {lines[i]!r}" if i < len(lines) else "whitespace differs"
    return f"first line not found in file: {lines[0]!r}"


def main(argv: list[str]) -> int:
    chapter, tag = argv[1], argv[2]
    with open(chapter, encoding="utf-8") as f:
        blocks = titled_blocks(f.read())
    bad = 0
    for path, block in blocks:
        shown = subprocess.run(["git", "show", f"{tag}:{path}"], capture_output=True, text=True)
        problem = shown.stderr.strip() if shown.returncode else mismatch(shown.stdout, block)
        if problem:
            bad += 1
            print(f"MISMATCH {chapter} [{path} @ {tag}]: {problem}")
    if bad:
        return 1
    print(f"OK {len(blocks)} listings in {chapter} match {tag}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
