"""Three-way merge of a text file, line by line: two people edited the same starting text (base). Changes to
different lines are combined; changes to the same lines are a conflict, which the person saving decides."""

import difflib
import hashlib


def text_hash(text: str) -> str:
    """Identifies a file's content: sent with every read and save so the editor knows what it started from."""
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:16]


def _hunks(base: list[str], other: list[str]) -> list[tuple[int, int, list[str]]]:
    """(start, end, new lines): the base lines start..end replaced by the new ones."""
    sm = difflib.SequenceMatcher(None, base, other, autojunk=False)
    return [(i1, i2, other[j1:j2]) for tag, i1, i2, j1, j2 in sm.get_opcodes() if tag != "equal"]


def merge3(base: str, ours: str, theirs: str) -> str | None:
    """Ours and theirs together, or None when both changed the same lines differently."""
    if ours == theirs or base == theirs:
        return ours
    if base == ours:
        return theirs
    lines = base.splitlines(keepends=True)
    hunks = sorted(_hunks(lines, ours.splitlines(keepends=True)) + _hunks(lines, theirs.splitlines(keepends=True)),
                   key=lambda h: (h[0], h[1]))
    out, pos, prev = [], 0, None
    for hunk in hunks:
        start, end, new = hunk
        if prev is not None and (start < pos or start == prev[0]):
            if hunk == prev:      # both made the same change
                continue
            return None
        out += lines[pos:start] + new
        pos, prev = end, hunk
    return "".join(out + lines[pos:])
