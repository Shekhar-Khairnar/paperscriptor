"""Safety checks for AI edits: numbers that come from nowhere, and per-change records that can be undone."""

import difflib
import re

# --------------------------------------------------------------------------- #
# Number guard
# --------------------------------------------------------------------------- #
# Parts of LaTeX whose digits are not claims: keys, labels, file names, lengths, options and column specs.
_NOT_PROSE = re.compile(
    r"\\(?:cite[a-zA-Z]*|[cC]ref|autoref|ref|eqref|pageref|label|input|include|includegraphics|bibliography\w*|url|href"
    r"|[vh]space|setlength|addtolength|usepackage|documentclass|begin|end|hypersetup|graphicspath|resizebox|scalebox"
    r"|rule|multicolumn|multirow|cline|cmidrule)\*?(?:\[[^\]]*\])*(?:\{[^{}]*\})*"
    r"|\[(?:width|height|scale|angle|trim|page)[^\]]*\]"
    r"|\d+(?:\.\d+)?\s*(?:pt|mm|cm|em|ex|in|bp)\b")
_NUMBER = re.compile(r"(?<![\w.])(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d+))?(?![\w])")


def numbers_in(text: str) -> list[tuple[float, int]]:
    """Numbers stated in prose, as (value, decimals). Signs are ignored; small counts (0-10) and years are skipped,
    because they are almost never invented results and appear everywhere."""
    text = _NOT_PROSE.sub(" ", text or "")
    text = text.replace("{,}", ",").replace("\\,", "")
    out = []
    for m in _NUMBER.finditer(text):
        whole, frac = m.group(1).replace(",", ""), m.group(2)
        value = float(f"{whole}.{frac}" if frac else whole)
        if not frac and (value <= 10 or (1900 <= value <= 2099 and len(whole) == 4)):
            continue
        out.append((value, len(frac) if frac else 0))
    return out


def _close(x: float, decimals: int, candidate: float) -> bool:
    return abs(round(candidate, decimals) - x) <= 0.5 * 10 ** -decimals + 1e-9


def derivable(x: float, decimals: int, known: list[float]) -> bool:
    """Is x one of the known numbers, or a difference, sum, ratio or percentage change of two of them?"""
    if any(abs(k - x) < 1e-9 for k in known):
        return True
    for i, a in enumerate(known):
        for b in known[i + 1:]:
            cands = [abs(a - b), a + b]
            for p, q in ((a, b), (b, a)):
                if q:
                    cands += [p / q, 100 * p / q, abs(100 * (p - q) / q)]
            if any(_close(x, decimals, c) for c in cands):
                return True
    return False


def unsupported_numbers(new_text: str, old_text: str, sources: str, cap: int = 300) -> list[str]:
    """Numbers that new_text adds which are neither in old_text, nor in the sources, nor derivable from two of them."""
    old_vals = [v for v, _ in numbers_in(old_text)]
    src_vals = [v for v, _ in numbers_in(sources)]
    every = set(old_vals) | set(src_vals)
    # pairs: the text being changed first, then the sources in order; capped to keep the pair search fast
    pairs = list(dict.fromkeys(old_vals + src_vals))[:cap]
    bad = []
    for v, d in numbers_in(new_text):
        if v in every or derivable(v, d, pairs):
            continue
        s = f"{v:.{d}f}"
        if s not in bad:
            bad.append(s)
    return bad


# --------------------------------------------------------------------------- #
# Change records (one per changed block of lines), so a single change can be undone
# --------------------------------------------------------------------------- #
CONTEXT = 2


def hunks(old_files: dict, new_files: dict) -> list[dict]:
    """[{id, file, line, old, new, before, after, created}] for every changed block of lines."""
    out = []
    for path in sorted(new_files, key=str.lower):
        b_text = new_files[path]
        a_text = old_files.get(path)
        if a_text == b_text:
            continue
        if a_text is None:
            out.append({"id": len(out) + 1, "file": path, "line": 1, "old": "", "new": b_text,
                        "before": [], "after": [], "created": True})
            continue
        a, b = a_text.split("\n"), b_text.split("\n")
        for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
            if tag == "equal":
                continue
            out.append({"id": len(out) + 1, "file": path, "line": j1 + 1,
                        "old": "\n".join(a[i1:i2]), "new": "\n".join(b[j1:j2]),
                        "before": b[max(0, j1 - CONTEXT):j1], "after": b[j2:j2 + CONTEXT], "created": False,
                        "removed": i2 - i1, "added": j2 - j1})
    return out


def _find_block(lines: list, block: list, near: int) -> int | None:
    n = len(block)
    hits = [i for i in range(len(lines) - n + 1) if lines[i:i + n] == block]
    return min(hits, key=lambda i: abs(i - near)) if hits else None


def revert(text: str, change: dict) -> str | None:
    """Put a change back the way it was in text. None if the place can't be found any more (edited since)."""
    lines = text.split("\n")
    new = change["new"].split("\n") if change.get("added", 1) else []
    old = change["old"].split("\n") if change.get("removed", 1) else []
    block = change["before"] + new + change["after"]
    if not block:  # the whole file was emptied
        return change["old"] if not text.strip() else None
    nb = len(change["before"])
    at = _find_block(lines, block, change["line"] - 1 - nb)
    if at is None and new:  # a neighbouring line changed since: find the changed lines on their own
        at = _find_block(lines, new, change["line"] - 1)
        nb = 0
    if at is None:
        return None
    lines[at + nb:at + nb + len(new)] = old
    return "\n".join(lines)
