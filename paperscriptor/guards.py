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
# Measure guard: a number attached to a named measure (F1 0.82, 5 folds, rho = -0.42) must match what the
# materials give for that same measure. The number guard above can't see these errors, because each number
# exists somewhere in the materials: swapped F1 and recall, a flipped sign, ten folds instead of five.
# This is a heuristic. It does not know the dataset, split or model of a claim (the evidence checks do).
# --------------------------------------------------------------------------- #
_MEASURES = [  # (canonical name, pattern); longer names first so "macro-F1" isn't read as "F1"
    ("macro_f1", r"macro[- ]?f[- ]?1(?:[- ]score)?"),
    ("micro_f1", r"micro[- ]?f[- ]?1(?:[- ]score)?"),
    ("f1", r"f[- ]?1(?:[- ]score)?|f[- ]measure"),
    ("precision", r"precision"),
    ("recall", r"recall|sensitivity"),
    ("accuracy", r"accuracy"),
    ("auc", r"auroc|roc[- ]auc|auc"),
    ("rmse", r"rmse|root[- ]mean[- ]squared[- ]error"),
    ("mae", r"mae|mean[- ]absolute[- ]error"),
    ("mse", r"mse|mean[- ]squared[- ]error"),
    ("rho", r"\\rho|ρ|rho|spearman(?:'s)?(?:[- ]correlation)?|correlation(?:[- ]coefficient)?"),
    ("bleu", r"bleu"),
]
_COUNTS = [("folds", r"folds?"), ("seeds", r"(?:random )?seeds?"), ("runs", r"runs"), ("epochs", r"epochs?")]
_WORDS = {w: i for i, w in enumerate("zero one two three four five six seven eight nine ten eleven twelve thirteen "
                                     "fourteen fifteen sixteen seventeen eighteen nineteen twenty".split())}
_MEASURE_RE = re.compile(r"(?<![\w\\])(?:" + "|".join(f"(?P<{n}>{p})" for n, p in _MEASURES) + r")(?![\w])", re.I)
_SIGNED = r"(?P<v>[-+−]?\s?\d+(?:\.\d+)?)(?P<pct>\s*\\?%)?"
_COUNT_RE = re.compile(r"(?<![\w.])(?P<v>\d+|" + "|".join(_WORDS) + r")(?:\s*-\s*|\s+)(?P<m>" +
                       "|".join(p for _, p in _COUNTS) + r")\b", re.I)
_VALUE_AFTER = re.compile(r"(?P<gap>[^.;\n\d\-−+]{0,28}?)" + _SIGNED)
_VALUE_BEFORE = re.compile(_SIGNED + r"[ ~]{0,2}$")
# a value after these words is a change, not the measure itself ("F1 improves by 4.0 points")
_CHANGE_WORDS = re.compile(r"\b(?:by|gain|gains|improv\w*|drop\w*|increas\w*|decreas\w*|differen\w*|delta|reduc\w*|"
                           r"rais\w*|lower\w*|higher|better|worse|points?|times|x)\b|[,;(]|\band\b", re.I)
_LABELS = {"rho": "correlation", "macro_f1": "macro-F1", "micro_f1": "micro-F1", "f1": "F1", "mae": "MAE",
           "rmse": "RMSE", "mse": "MSE", "auc": "AUC", "bleu": "BLEU"}


def _canon(name: str) -> str | None:
    """Canonical measure or count name of a column or metric cell ('F1-score' -> 'f1', 'fold' -> 'folds')."""
    name = (name or "").strip().lower()
    for n, p in _COUNTS:
        if re.fullmatch(p, name):
            return n
    m = _MEASURE_RE.fullmatch(name)
    return next(k for k, v in m.groupdict().items() if v) if m else None


def _clean(text: str) -> str:
    """Prose for the measure guard: no LaTeX keys, labels or lengths; math signs made plain."""
    text = _NOT_PROSE.sub(" ", text or "")
    text = re.sub(r"(?<!\\)%.*", "", text)  # comments (an escaped \% stays)
    return text.replace("$", "").replace("{,}", ",").replace("\\,", "").replace("−", "-").replace("~", " ")


def _number(raw: str, pct: bool) -> tuple[float, int, bool]:
    raw = raw.replace(" ", "").replace("−", "-")
    return float(raw), (len(raw.split(".")[1]) if "." in raw else 0), pct


def measure_pairs(text: str) -> list[tuple[str, float, int, bool]]:
    """(measure, value, decimals, is_percent) for each number written next to a named measure or a count noun."""
    text = _clean(text)
    out = []
    for m in _COUNT_RE.finditer(text):
        raw = m.group("v").lower()
        out.append((_canon(m.group("m")) or "folds", float(_WORDS[raw] if raw in _WORDS else raw), 0, False))
    hits = [(m.start(), m.end(), next(k for k, v in m.groupdict().items() if v)) for m in _MEASURE_RE.finditer(text)]
    for i, (start, end, name) in enumerate(hits):
        nxt = hits[i + 1][0] if i + 1 < len(hits) else len(text)
        after = _VALUE_AFTER.match(text, end, nxt)
        if after and not _CHANGE_WORDS.search(after.group("gap")):
            out.append((name, *_number(after.group("v"), bool(after.group("pct")))))
            continue
        before = _VALUE_BEFORE.search(text[max(hits[i - 1][1] if i else 0, start - 16):start])
        if before:
            out.append((name, *_number(before.group("v"), bool(before.group("pct")))))
    return out


def table_pairs(text: str) -> list[tuple[str, float, int, bool]]:
    """Measure values from delimited tables (CSV/TSV) inside text: long format (a metric column and a value column)
    or wide format (one column per measure)."""
    out, lines, i = [], (text or "").splitlines(), 0
    num = re.compile(r"[-+−]?\d+(?:\.\d+)?%?")
    while i < len(lines):
        line = lines[i]
        delim = "\t" if "\t" in line else ("," if "," in line else None)
        head = [h.strip().strip('"').lower() for h in line.split(delim)] if delim else []
        columns = {j: _canon(h) for j, h in enumerate(head) if _canon(h)}
        long_fmt = "metric" in head and "value" in head
        i += 1
        if not columns and not long_fmt:
            continue
        while i < len(lines) and lines[i].strip() and lines[i].count(delim) == line.count(delim):
            cells = [c.strip().strip('"') for c in lines[i].split(delim)]
            pairs = [(columns[j], cells[j]) for j in columns if j < len(cells)]
            if long_fmt:
                pairs.append((_canon(cells[head.index("metric")]), cells[head.index("value")]))
            out += [(n, *_number(v.rstrip("%"), v.endswith("%"))) for n, v in pairs if n and num.fullmatch(v)]
            i += 1
    return out


def _same(v: float, d: int, pct: bool, s: float) -> bool:
    """Is the stated value v (with d decimals) the source value s, rounded, or s as a percentage?"""
    for cand in (s, s * 100) if (pct or abs(v) > 1 >= abs(s)) else (s,):
        if abs(round(cand, d) - v) <= 0.5 * 10 ** -d + 1e-9:
            return True
    return False


def measure_mismatches(new_text: str, old_text: str, materials: str) -> list[str]:
    """Measures that new_text adds with a value the materials give for a different measure, with the opposite sign,
    or (for counts such as folds) with a different count. Measures the materials don't mention are not judged here
    (the number guard covers invented values)."""
    known: dict[str, list[float]] = {}
    for name, v, _d, pct in measure_pairs(materials) + table_pairs(materials):
        known.setdefault(name, []).append(v / 100 if pct and abs(v) > 1 else v)
    old = {(n, round(v, d)) for n, v, d, _ in measure_pairs(old_text)}
    out = []
    for name, v, d, pct in measure_pairs(new_text):
        vals = known.get(name)
        if not vals or (name, round(v, d)) in old or any(_same(v, d, pct, s) for s in vals):
            continue
        label = _LABELS.get(name, name)
        shown = f"{v:.{d}f}{'%' if pct else ''}"
        given = ", ".join(dict.fromkeys(f"{s:g}" for s in vals))
        if name in dict(_COUNTS):
            why = f"{int(v)} {label} (your materials give {given})"
        elif any(_same(-v, d, pct, s) for s in vals):
            why = f"{label} {shown} (your materials give {given}: the sign differs)"
        else:
            other = next((n for n, vv in known.items() if n != name and any(_same(v, d, pct, s) for s in vv)), None)
            why = (f"{label} {shown} (that is the {_LABELS.get(other, other)} in your materials; {label} there is {given})"
                   if other else f"{label} {shown} (your materials give {label} {given})")
        if why not in out:
            out.append(why)
    return out


def number_issues(new_text: str, old_text: str, sources: str, materials: str | None = None) -> list[str]:
    """Everything the number and measure guards flag in new_text. sources: everything the text may draw on (the
    materials and the paper); materials: the author's notes and results alone, used to judge measure values.
    Bare numbers come from the number guard; entries with an explanation come from the measure guard."""
    mismatched = measure_mismatches(new_text, old_text, sources if materials is None else materials)
    bare = [n for n in unsupported_numbers(new_text, old_text, sources)
            if not any(re.search(rf"(?<![\d.]){re.escape(n)}(?![\d])", m) for m in mismatched)]
    return bare + mismatched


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
