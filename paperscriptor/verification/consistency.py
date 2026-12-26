"""Consistency between the parts of one manuscript: abstract, methods, results, tables, captions, discussion and
appendix.

No results file is needed. The paper's own tables act as a second source of results, and statements are compared
with each other by the same logical keys the results check uses (model, split, metric and any other dimension):

- prose and captions against the tables (a number, a difference or a comparison the table doesn't give);
- prose against prose (the same key with two values, e.g. the abstract still has an old number);
- counts: participants, samples and folds, seeds or runs; enrolled, analyzed and other stages and different cohorts
  are kept apart, and a later stage can't have more people than an earlier one;
- optimization settings (learning rate, batch size, epochs and others) written with different values;
- dataset names written in different ways ("CIFAR-10" and "CIFAR10");
- metric direction ("MAE (higher is better)", "improves MAE from 2.7 to 3.1");
- superiority claims ("outperforms all baselines", "best results") the tables or results don't support.

Each finding is a claim of type "consistency": its anchor is the place most likely to be wrong (the summary sections
and the odd one out first), and "mentions" lists the places it disagrees with. Every check is a fixed rule; no model
is called. When the key is incomplete or the rule can't tell, the finding asks for review instead of failing.
"""

import bisect
import hashlib
import json
import os
import re
from decimal import Decimal

from ..evidence import measures as meaning
from .extract import NUMBER_WORDS, Scan, _group_end, blank_latex, blank_latex_comments_only
from .numerical import (SPLIT_ALIASES, Evidence, _evidence_ref, check_scan, dec, norm, num, show,
                        utf16_len)

CONSISTENCY_VERSION = 1
_BOUNDED = {"accuracy", "acc", "f1", "f1_score", "macro_f1", "micro_f1", "precision", "recall", "sensitivity",
            "tpr", "auc", "auroc", "roc_auc", "rouge_l", "em", "exact_match", "specificity", "iou", "miou", "jaccard", "dice",
            "ndcg", "mrr"}
SUMMARY_SECTIONS = ("abstract", "introduction", "conclusion", "conclusions", "discussion", "summary", "front matter")
_DECIDED = ("direct", "derived", "contradicted")


# ---------------------------------------------------------------- sections

_HEAD_RE = re.compile(r"\\(?P<cmd>chapter|section)\*?\s*(?:\[[^\]]*\])?\s*\{(?P<name>[^{}]*(?:\{[^{}]*\}[^{}]*)*)\}"
                      r"|\\begin\{abstract\}|\\end\{abstract\}|\\abstract\s*\{|\\appendix(?![A-Za-z])"
                      r"|\\(?:input|include|subfile)\s*\{(?P<inc>[^}]+)\}")


def _plain(s: str) -> str:
    s = re.sub(r"\\[A-Za-z]+\*?", " ", s or "")
    return re.sub(r"\s+", " ", re.sub(r"[{}$~]", " ", s)).strip()


class Sections:
    """The section each position of each file belongs to, following \\input from the main file."""

    def __init__(self, scan: Scan):
        self.marks: dict = {}
        self.scan = scan
        self._walk(scan.main, "Front matter", False, 0)

    def _resolve(self, parent: str, target: str) -> str | None:
        target = target.strip().replace("\\", "/")
        if not target.lower().endswith(".tex"):
            target += ".tex"
        for cand in (target, os.path.normpath(os.path.join(os.path.dirname(parent), target)).replace("\\", "/")):
            if cand in self.scan.files:
                return cand
        return None

    def _walk(self, path: str, current: str, appendix: bool, depth: int) -> None:
        text = self.scan.files.get(path)
        if text is None or path in self.marks or depth > 20:
            return
        marks = [(0, current)]
        self.marks[path] = marks
        blank, _ = blank_latex_comments_only(text)
        before = current
        for m in _HEAD_RE.finditer(blank):
            g = m.group(0)
            if m.group("cmd"):
                name = _plain(m.group("name")) or m.group("cmd").capitalize()
                current = f"Appendix: {name}" if appendix else name
            elif g.startswith("\\begin{abstract"):
                before, current = current, "Abstract"
            elif g.startswith("\\end{abstract"):
                current = before
            elif g.startswith("\\abstract"):
                marks.append((m.start(), "Abstract"))
                marks.append((_group_end(blank, m.end() - 1), current))
                continue
            elif g.startswith("\\appendix"):
                appendix, current = True, "Appendix"
            else:
                child = self._resolve(path, m.group("inc"))
                if child:
                    self._walk(child, current, appendix, depth + 1)
                continue
            marks.append((m.start(), current))
        marks.sort(key=lambda x: x[0])

    def at(self, path: str, pos: int) -> str:
        marks = self.marks.get(path) or [(0, "")]
        i = bisect.bisect_right([p for p, _ in marks], pos) - 1
        return marks[max(0, i)][1]


def _is_summary(section: str) -> bool:
    return section.lower().split(":")[-1].strip().split(" ")[0] in SUMMARY_SECTIONS or \
        section.lower() in SUMMARY_SECTIONS


# ---------------------------------------------------------------- anchors and findings

class _Ctx:
    def __init__(self, scan: Scan, claims: list, obs: list):
        self.obs = obs                # the results, which carry the author's word on what is better
        self.scan = scan
        self.sections = Sections(scan)
        self.by_path: dict = {}
        for u in scan.units:
            self.by_path.setdefault(u.path, []).append(u)
        for units in self.by_path.values():
            units.sort(key=lambda u: u.start)
        self.claims = claims
        self.findings: list = []

    def unit_at(self, path: str, pos: int):
        for u in self.by_path.get(path, []):
            if u.start <= pos < u.end:
                return u
        return None

    def anchor(self, path: str, start: int, end: int, where: str = "") -> dict:
        text = self.scan.files[path]
        line_start = text.rfind("\n", 0, start) + 1
        u = self.unit_at(path, start)
        if u is not None:
            sentence = u.raw
            if u.kind == "cell":  # "Gated fusion (ours) · Test F1: 0.840"
                layers = dict(u.layers)
                label = " · ".join(x for x in (_plain(layers.get("row", "")), _plain(layers.get("header", ""))) if x)
                sentence = f"{label}: {_plain(u.raw)}" if label else u.raw
            where = where or {"cell": "table", "caption": "caption"}.get(u.kind, "text")
        else:
            line_end = text.find("\n", start)
            sentence = text[line_start:line_end if line_end >= 0 else len(text)]
            where = where or "text"
        return {"path": path, "start": start, "end": end, "line": text.count("\n", 0, start) + 1,
                "ch": utf16_len(text[line_start:start]), "len16": utf16_len(text[start:end]),
                "text": text[start:end], "sentence": re.sub(r"\s+", " ", sentence).strip()[:400],
                "section": self.sections.at(path, start), "where": where}

    def add(self, kind: str, status: str, reason: str, anchor: dict, message: str, mentions: list,
            context: dict | None = None, **extra) -> None:
        basis = f"{kind}|{anchor['path']}|{anchor['sentence']}|{anchor['text']}|{reason}"
        f = {"claim_id": "k_" + hashlib.sha256(basis.encode()).hexdigest()[:12], "type": "consistency",
             "kind": kind, "status": status, "reason": reason, "anchor": anchor, "message": message,
             "mentions": mentions[:6], "context": context or {}, "evidence": [], "calculation": None,
             "context_hash": hashlib.sha256(anchor["sentence"].encode()).hexdigest()[:16]}
        f.update(extra)
        self.findings.append(f)


def _where_text(a: dict) -> str:
    place = {"table": "the table", "caption": "a caption"}.get(a.get("where") or "", "")
    return f"{a['section'] or 'the paper'}" + (f" ({place})" if place else "")


def _overlaps(a: dict, b: dict) -> bool:
    return a["path"] == b["path"] and a["start"] < b["end"] and b["start"] < a["end"]


# ---------------------------------------------------------------- 1. the paper's tables as a source of results

_GENERIC_ROWS = {"", "mean", "average", "avg", "avg.", "total", "std", "sd", "median", "min", "max", "overall", "all",
                 "sum", "n", "metric", "model", "method", "value", "setting"}
_BASE = Evidence([])
_SPREAD = re.compile(r"\b(?:SD|s\.d\.|std\.?|stdev|standard deviation|SE|SEM|s\.e\.|standard error|CI|"
                     r"confidence interval|"
                     r"IQR|var(?:iance)?|range|spread|dispersion)\b|±|\\pm", re.I)


def _label(s: str) -> tuple[str, bool]:
    ours = bool(re.search(r"\bours\b|\bproposed\b", s or "", re.I))
    s = re.sub(r"\(\s*(?:ours|proposed)\s*\)|\bours\b", " ", _plain(s), flags=re.I)
    return re.sub(r"[*†‡^_]+", "", re.sub(r"\s+", " ", s)).strip(" .:;,"), ours


def _one(values: list):
    return values[0] if len(set(values)) == 1 else None


def _splits(text: str) -> list:
    out = []
    for split, words in SPLIT_ALIASES.items():
        if any(re.search(r"(?<![\w-])" + re.escape(w) + r"(?![\w-])", text or "", re.I) for w in words):
            out.append(split)
    return out


def table_observations(scan: Scan, sections: Sections) -> tuple[list, dict, set]:
    """Observations read from the paper's own tables, the cell anchor of each, and the row labels marked "ours"."""
    obs, where, ours = [], {}, set()
    for u in scan.units:
        if u.kind != "cell" or not u.numbers:
            continue
        layers = dict(u.layers)
        head, row, caption = layers.get("header", ""), layers.get("row", ""), layers.get("caption", "")
        nums = u.numbers
        if len(nums) > 1 and not re.search(r"\\pm|±", u.text):
            continue
        n = nums[0]
        if _SPREAD.search(head) or _SPREAD.fullmatch(_plain(row)):
            continue  # a column of spreads (SD, CI) is not a column of results
        mh = [names for _, _, names in _BASE.metric_mentions(head)]
        mc = [names for _, _, names in _BASE.metric_mentions(caption)]
        metric_names = _one(mh) if mh else (_one(mc) if mc else None)
        if not metric_names:
            continue
        label, is_ours = _label(row)
        if label.lower() in _GENERIC_ROWS or len(label) > 40 or not re.search(r"[A-Za-z]", label):
            continue
        metric = metric_names[0]
        column = _label(head)[0]
        dims = {"model": label} if mh else {"row": label, "column": column}
        if is_ours:
            ours.add(label)
        split = _one(_splits(head)) or (_one(_splits(caption)) if len(_splits(caption)) == 1 else None)
        if split:
            dims["split"] = split
        v = dec(n.value)
        unit = "percent" if n.percent or re.search(r"\\%|%|percent", head) else ""
        if not unit and metric in _BOUNDED:
            unit = "percent" if v is not None and abs(v) > Decimal("1.5") else "fraction"
        oid = f"tbl:{u.path}:{n.start}"
        line = scan.files[u.path].count("\n", 0, n.start) + 1
        o = {"id": oid, "snapshot_id": "", "source_id": "", "metric": metric, "dims": dims, "_column": column,
                    "raw_value": n.text, "decimal_value": n.value, "unit": unit,
             "spread": nums[1].value if len(nums) == 2 else None,
             "pointer": f"table in {sections.at(u.path, n.start) or 'the paper'}, {u.path}:{line}"}
        obs.append(o)
        where[oid] = (u.path, n.start, n.end)
    # one model with two columns of the same metric ("F1 IID", "F1 Flip"): the column header tells them apart
    by_key: dict = {}
    for o in obs:
        by_key.setdefault(json.dumps([o["metric"], o["dims"]], sort_keys=True), []).append(o)
    for copies in by_key.values():
        if len({o["_column"] for o in copies}) > 1:
            for o in copies:
                o["dims"]["column"] = o["_column"]
    for o in obs:
        del o["_column"]
    # the same key twice: keep one copy of equal values; drop keys whose copies disagree (which table is right?)
    seen: dict = {}
    for o in obs:
        seen.setdefault(json.dumps([o["metric"], o["dims"]], sort_keys=True), []).append(o)
    kept = []
    for copies in seen.values():
        values = {dec(o["decimal_value"]) for o in copies}
        if len(values) == 1:
            kept.append(copies[0])
    return kept, where, ours


def _scaled_equal(c: dict) -> bool:
    """A value that matches the table after percent/fraction scaling: the units are unclear, not the number."""
    r = c.get("reported") or {}
    ev = (c.get("evidence") or [{}])[0]
    a, v = dec(r.get("value")), dec(ev.get("decimal"))
    if a is None or v is None:
        return False
    places = r.get("decimals", 0)
    return any(show(v * k, places) == a for k in (Decimal(100), Decimal("0.01"), Decimal(1)))


def _unclear(claims: list) -> set:
    """Claims whose sentence gives the same metric and context to more than one number ("87.2% and 79.4%, compared
    with 86.5% and 76.2%"): the check can't tell which number is which, so none of them is compared."""
    seen: dict = {}
    for c in claims:
        if c["type"] == "value":
            k = json.dumps([c["anchor"]["path"], c["anchor"]["sentence"], c.get("context")], sort_keys=True)
            seen.setdefault(k, []).append(c["claim_id"])
    return {i for ids in seen.values() if len(ids) > 1 for i in ids}


def _against_tables(cx: _Ctx, tev: Evidence, where: dict, decided: list) -> list:
    sub = Scan(main=cx.scan.main, files=cx.scan.files, units=[u for u in cx.scan.units if u.kind != "cell"])
    tclaims = check_scan(sub, tev)
    unclear = _unclear(tclaims)
    for c in tclaims:
        chance = c["reason"] == "within_variation"
        if (c["status"] != "contradicted" and not chance) or any(_overlaps(c["anchor"], d) for d in decided):
            continue
        if c["claim_id"] in unclear:
            continue
        if c["type"] == "value" and _scaled_equal(c):
            continue
        refs = [where[e["observation_id"]] for e in c.get("evidence") or [] if e["observation_id"] in where]
        if c["type"] == "comparison":
            refs = [where[i] for i in (c.get("calculation") or {}).get("operands", []) if i in where] or refs
        mentions = [cx.anchor(p, s, e, "table") for p, s, e in refs]
        a = cx.anchor(c["anchor"]["path"], c["anchor"]["start"], c["anchor"]["end"])
        table = _where_text(mentions[0]) if mentions else "the table"
        if chance:
            cx.add("table", "review", "within_variation", a, f"{table[:1].upper()}{table[1:]}: {c['message']}", mentions,
                   c.get("context"), reported=c.get("reported"), evidence=c.get("evidence") or [], claim_type=c["type"])
            continue
        if c["type"] == "value":
            got = ", ".join(e["value"] for e in c.get("evidence") or [])
            message = f"The table in {mentions[0]['section'] if mentions else 'the paper'} gives {got}."
        elif c["type"] == "difference":
            got = (c.get("calculation") or {}).get("result", "")
            message = f"The numbers in {table} give a different difference" + (f": {got}." if got else ".")
        else:
            calc = (c.get("calculation") or {}).get("expression", "")
            message = f"The numbers in {table} don't support this comparison" + (f" ({calc})." if calc else ".")
        cx.add("table", "contradicted", "table_mismatch", a, message, mentions, c.get("context"),
               reported=c.get("reported"), evidence=c.get("evidence") or [], claim_type=c["type"])
    return tclaims


# ---------------------------------------------------------------- 2. prose against prose

def _norm_value(r: dict) -> tuple[Decimal, int] | None:
    v = dec(r.get("value"))
    if v is None:
        return None
    places = r.get("decimals", 0)
    return (v / 100, places + 2) if r.get("percent") else (v, places)


def _same(a: tuple, b: tuple) -> bool:
    places = min(a[1], b[1])
    return show(a[0], places) == show(b[0], places)


def _pick_odd(groups: list) -> list:
    """The clusters most likely wrong: the smallest, or the one in a summary section when sizes tie."""
    if len(groups) < 2:
        return []
    groups = sorted(groups, key=lambda g: (len(g), -sum(_is_summary(x[1]["section"]) for x in g)))
    return groups[:-1]


def _between_statements(cx: _Ctx, base: list, specific_ok: bool, need_model: bool) -> None:
    keyed: dict = {}
    cells = {(u.path, u.start, u.end) for u in cx.scan.units if u.kind == "cell"}
    unclear = _unclear(base)
    per_metric: dict = {}
    for c in base:  # sentences that give one metric several numbers are left to the table check
        if c["type"] == "value":
            k = json.dumps([c["anchor"]["path"], c["anchor"]["sentence"], (c.get("context") or {}).get("metric")])
            per_metric.setdefault(k, []).append(c["claim_id"])
    unclear |= {i for ids in per_metric.values() if len(ids) > 1 for i in ids}
    for c in base:
        if c["type"] != "value" or c["status"] in _DECIDED or c.get("reason") == "attributed_result" or c.get("variant"):
            continue
        r = c["reported"]
        if c["claim_id"] in unclear or not re.search(r"\d", r.get("text", "")):
            continue
        ctx = c.get("context") or {}
        if r.get("approximate") or any(isinstance(v, list) for v in ctx.values()):
            continue
        dims = {k: v for k, v in ctx.items() if k != "metric"}
        in_cell = any(p == c["anchor"]["path"] and s <= c["anchor"]["start"] < e for p, s, e in cells)
        if not dims or not ctx.get("metric") or ((need_model or in_cell) and "model" not in dims):     # a cell's row says which model: here the results don't know it
            continue
        nv = _norm_value(r)
        if nv is None:
            continue
        a = cx.anchor(c["anchor"]["path"], c["anchor"]["start"], c["anchor"]["end"])
        keyed.setdefault(json.dumps(ctx, sort_keys=True), []).append((nv, a, c))
    for key, items in keyed.items():
        clusters: list = []
        for it in items:
            for cl in clusters:
                if _same(cl[0][0], it[0]):
                    cl.append(it)
                    break
            else:
                clusters.append([it])
        ctx = json.loads(key)
        what = ", ".join(str(v) for k, v in ctx.items() if k != "metric") + f" {metric_name(ctx['metric'])}"
        status = "contradicted" if specific_ok and len(ctx) >= 3 else "review"
        for odd in _pick_odd(clusters):
            others = [it for cl in clusters if cl is not odd for it in cl]
            for _, a, c in odd:
                o = others[0][1]
                message = f"{_where_text(o)} gives {o['text']} for {what.strip()}."
                if len(others) > 1:
                    message += f" {len(others)} other places disagree with this one."
                cx.add("value", status, "inconsistent_value", a, message, [x[1] for x in others], ctx,
                       reported=c["reported"])


# ---------------------------------------------------------------- 3. counts

_HUMAN = (r"participants?|patients?|subjects?|respondents?|individuals?|volunteers?|people|persons|children|adults|"
          r"cases|controls|users|annotators|raters|clinicians|students|infants|women|men|mice|animals")
_ITEMS = (r"samples|examples|images|instances|documents|sentences|utterances|recordings|records|observations|"
          r"questions|items|videos|scans|slides|articles|tweets|posts|dialogues|conversations")
_REPEATS = r"folds?|seeds?|runs?|repetitions?|restarts?"
_WORDS = "|".join(NUMBER_WORDS)
_NUM = rf"(?<![\w.,\\])(?P<num>\d{{1,3}}(?:,\d{{3}})+|\d+|{_WORDS})(?![.,]\d)"
_GAP_STOP = {"of", "the", "and", "or", "per", "from", "in", "to", "with", "for", "more", "other", "additional",
             "extra", "new", "remaining", "than", "at", "on", "by", "each", "every", "a", "an", "these", "those",
             "were", "was", "are", "is", "we", "who", "that", "which"}
_COUNT_RE = re.compile(_NUM + rf"(?P<gap>(?:[\s~$]|\\,)*(?:(?:[a-z][\w-]*)\s+){{0,2}}?)(?P<noun>{_HUMAN}|{_ITEMS})\b",
                       re.I)
_REPEAT_RE = re.compile(_NUM + rf"(?P<gap>[\s~$-]*(?:(?:random|independent|different|distinct|outer|inner|cross)"
                        rf"[\s-]+)?)(?P<noun>{_REPEATS})\b", re.I)
_EXCLUDE_BEFORE = re.compile(r"(?:\bof|\bout of|\bsubset of|\bfirst|\btop|\blast|\brandom(?:ly)?|\bsampled?|\bper|"
                             r"\beach|\bevery|\bup to|\bat least|\bat most|\bfewer than|\bless than|\bmore than|"
                             r"\bover|\bunder|\bthan|\babout|\bapproximately|\baround|\bnearly|\balmost|\bonly|"
                             r"\bthese|\bthe remaining|\bremaining|\badditional|~|<|>|≤|≥|\\le|\\ge|\\leq|\\geq|"
                             r"\\approx|±|\\pm|\\sim)\s*\$?\s*$", re.I)
_PER_AFTER = re.compile(r"^\s*(?:per|each|for each|in each|from each|a day|per day)\b", re.I)
_ITEM_CONTEXT = re.compile(r"\b(?:dataset|data set|corpus|benchmark|contains?|consists?|comprises?|comprising|"
                           r"totals?|in total|collected|annotated|labell?ed)\b", re.I)
STAGES = {"screened": 0, "assessed": 0, "eligible": 1, "enrolled": 2, "recruited": 2, "randomized": 2,
          "randomised": 2, "included": 3, "completed": 4, "analyzed": 4, "analysed": 4, "excluded": -1,
          "withdrew": -1, "withdrawn": -1, "dropped": -1, "lost": -1, "outer": 0, "inner": 0, "nested": 0}
_STAGE_RE = re.compile(r"\b(" + "|".join(STAGES) + r")\b", re.I)
_COHORT_RE = re.compile(r"(?<![\w-])(?:(?P<w>(?i:training|train|test|testing|validation|held-out|development|dev))"
                        r"\s+(?i:set|split|data|partition|subset)\b"
                        r"|(?P<g>(?i:external|internal|control|treatment|intervention|placebo|replication|discovery|"
                        r"pilot))\s+(?i:cohort|group|arm|set|sample|study|condition)\b"
                        r"|(?i:cohort|group|arm|site|centre|center|wave|study|experiment)\s+(?P<n>[A-Z0-9][\w-]*)"
                        r"|(?P<p>[A-Z0-9][\w-]*)\s+(?i:cohort|group|arm))")
_CLAUSE_SPLIT = re.compile(r"[;,:()]|\band\b|\bwhile\b|\bbut\b|\bwhereas\b|\bof whom\b|\bof which\b|\bafter\b|"
                           r"\bbefore\b", re.I)
_PLAIN_ADJ = {"unique", "distinct", "separate", "individual", "different", "random", "independent", "adult", "healthy",
              "human", "labelled", "labeled", "annotated", "real", "synthetic", "simulated"}
_COHORT_WORD = {"train": "training", "testing": "test", "held-out": "test", "dev": "development"}


def _int(tok: str) -> int | None:
    t = tok.lower().replace(",", "")
    if t in NUMBER_WORDS:
        return NUMBER_WORDS[t]
    return int(t) if t.isdigit() else None


def _clause(text: str, pos: int) -> str:
    a, b = 0, len(text)
    for m in _CLAUSE_SPLIT.finditer(text):
        if m.end() <= pos:
            a = m.end()
        elif m.start() > pos:
            b = m.start()
            break
    return text[a:b]


def _noun(n: str) -> str:
    n = n.lower()
    return {"people": "persons", "children": "children", "men": "men", "women": "women", "mice": "mice"}.get(
        n, n if n.endswith("s") else n + "s")


def _counts(cx: _Ctx) -> None:
    keyed: dict = {}
    for u in cx.scan.units:
        if u.kind == "cell" or u.cited:
            continue
        for rx, repeat in ((_REPEAT_RE, True), (_COUNT_RE, False)):
            for m in rx.finditer(u.text):
                value = _int(m.group("num"))
                gap = m.group("gap").lower().split()
                if value is None or (not repeat and any(w.strip("$~") in _GAP_STOP for w in gap)):
                    continue
                if _EXCLUDE_BEFORE.search(u.text[max(0, m.start() - 25):m.start()]):
                    continue
                if _PER_AFTER.match(u.text[m.end():]):
                    continue
                noun = _noun(m.group("noun"))
                if not repeat and re.fullmatch(_ITEMS, m.group("noun").lower()) and \
                        not _ITEM_CONTEXT.search(u.text):
                    continue
                clause = _clause(u.text, m.start("num"))
                stages = {s.lower() for s in _STAGE_RE.findall(clause + " " + " ".join(gap))}
                if len(stages) > 1:
                    continue
                stage = next(iter(stages), "")
                if repeat and stage and STAGES[stage] != 0:
                    stage = ""
                coh = _COHORT_RE.search(clause)
                cohort = ""
                if coh:
                    cohort = (coh.group("w") or coh.group("g") or coh.group("n") or coh.group("p") or "").lower()
                    cohort = _COHORT_WORD.get(cohort, cohort)
                # the words before the noun and "in total" tell groups apart: "18,000 training cases" and
                # "3,600 validation cases" are different counts
                skip = _PLAIN_ADJ | set(STAGES)
                quals = [] if repeat else [w.strip("$~").lower() for w in gap
                                           if re.search(r"[a-z]", w) and w.strip("$~").lower() not in skip]
                if re.match(r"\s*(?:in total|overall|altogether)\b", u.text[m.end():], re.I) or \
                        re.search(r"\b(?:total of|in total)\s*\$?\s*$", u.text[max(0, m.start() - 15):m.start()], re.I):
                    quals.append("total")
                if quals:
                    cohort = " ".join([cohort] + quals).strip() if cohort not in quals else cohort
                start = u.start + m.start("num")
                a = cx.anchor(u.path, start, start + len(m.group("num")))
                keyed.setdefault((noun, cohort), []).append((stage, value, a, repeat, u))
    for (noun, cohort), items in keyed.items():
        by_stage: dict = {}
        for it in items:
            by_stage.setdefault(it[0], []).append(it)
        stage_value = {}
        for stage, its in by_stage.items():
            values: dict = {}
            for it in its:
                values.setdefault(it[1], []).append(it)
            units = {id(it[4]) for it in its}
            if len(values) == 1:
                stage_value[stage] = (its[0][1], its[0][2])
                continue
            if len(units) < 2:
                continue
            repeat = its[0][3]
            status = "contradicted" if repeat or stage else "review"
            clusters = [[(None, it[2]) for it in v] for v in values.values()]
            for odd in _pick_odd(clusters):
                others = [x for cl in clusters if cl is not odd for x in cl]
                label = " ".join(x for x in (stage, cohort, noun) if x)
                for _, a in odd:
                    o = others[0][1]
                    message = f"{_where_text(o)} gives {o['text']} {label}."
                    if not repeat and not stage:
                        message += " If these are different groups or stages, say which (enrolled, analyzed)."
                    cx.add("count", status, "inconsistent_count", a, message, [x[1] for x in others],
                           {"count": noun, "stage": stage, "cohort": cohort})
        ranked = sorted(((STAGES[s], s, v) for s, v in stage_value.items() if s and STAGES[s] > 0), key=lambda x: x[0])
        for i, (ra, sa, (va, aa)) in enumerate(ranked):
            for rb, sb, (vb, ab) in ranked[i + 1:]:
                if rb > ra and vb > va:
                    cx.add("count", "contradicted", "stage_order", ab,
                           f"More {noun} {sb} ({vb}) than {sa} ({va}, in {_where_text(aa)}).", [aa],
                           {"count": noun, "stage": sb, "cohort": cohort})


# ---------------------------------------------------------------- 4. optimization settings

SETTINGS = [("learning rate", r"learning[- ]rates?|\blr\b|step[- ]size"),
            ("batch size", r"(?:mini-?)?batch[- ]sizes?"),
            ("epochs", r"\bepochs?\b"),
            ("weight decay", r"weight[- ]decay"),
            ("dropout", r"\bdropout(?:\s+(?:rate|probability))?"),
            ("warm-up steps", r"warm-?up\s+steps"),
            ("momentum", r"\bmomentum\b")]
_VALUE = re.compile(r"(?P<m>\d+(?:\.\d+)?)\s*(?:\\times|×|\\cdot)\s*10\s*\^\s*\{?\s*(?P<e>[-−]?\d+)\s*\}?"
                    r"|10\s*\^\s*\{?\s*(?P<e2>[-−]?\d+)\s*\}?"
                    r"|(?P<f>(?<![\w.])\d*\.?\d+(?:[eE][-+−]?\d+)?)(?![\w.]|\s*(?:\\times|×|\\cdot))")
_LEAD = re.compile(r"^[\s$=:~{}]*(?:(?:of|was|were|is|are|set to|to|at|equal to|fixed at|=|:)[\s$=:~{}]*){0,3}")
_SWEEP = re.compile(r"\b(?:grid|search(?:ed)?|sweep|swept|tuned|tuning|range|between|among|candidates?|chosen from|"
                    r"selected from|varied|varying|ablat\w*|or)\b|\\\{", re.I)
_PHASE = re.compile(r"\b(pre-?train\w*|fine-?tun\w*|stage\s+\w+|phase\s+\w+|warm-?up|inference|evaluation|"
                    r"deployment|test(?:ing)?\s+time|training)\b", re.I)


def _value_at(text: str, pos: int) -> tuple[Decimal, int, int] | None:
    lead = _LEAD.match(text[pos:])
    m = _VALUE.match(text, pos + (lead.end() if lead else 0))
    if not m:
        return None
    v: Decimal | None
    if m.group("m"):
        v = Decimal(m.group("m")) * Decimal(10) ** int(m.group("e").replace("−", "-"))
    elif m.group("e2"):
        v = Decimal(10) ** int(m.group("e2").replace("−", "-"))
    else:
        v = dec(m.group("f").replace("−", "-"))
    return (v, m.start(), m.end()) if v is not None else None


def _settings(cx: _Ctx) -> None:
    keyed: dict = {}
    for u in cx.scan.units:
        if u.cited:
            continue
        if u.kind == "cell":
            layers = dict(u.layers)
            row, head = _plain(layers.get("row", "")), _label(layers.get("header", ""))[0]
            for name, pat in SETTINGS:
                if re.fullmatch(r"(?:" + pat + r")(?:\s*\(.*\))?", row, re.I):
                    got = _value_at(u.text, 0)
                    if got:
                        col = "" if head.lower() in _GENERIC_ROWS or head.lower() in ("values", "hyperparameter",
                                                                                       "parameter") else head
                        keyed.setdefault((name, col), []).append((got[0], cx.anchor(u.path, u.start + got[1],
                                                                                  u.start + got[2]), u))
            continue
        if _SWEEP.search(u.text):
            continue
        heads = list(re.finditer(r"\\(?:sub)*section\*?\s*\{[^}]*\}", u.text))
        phase = _PHASE.search(u.text, heads[-1].end() if heads else 0)  # not the heading before the sentence
        phase_key = norm(phase.group(1)).split(" ")[0][:8] if phase else ""
        for name, pat in SETTINGS:
            hits = []
            for m in re.finditer(pat, u.text, re.I):
                got = _value_at(u.text, m.end())
                if name in ("epochs", "warm-up steps") and not got:
                    before = re.search(r"(?<![\w.])(\d[\d,]*)\s*(?:training\s+|total\s+)?$", u.text[:m.start()])
                    if before:
                        got = (Decimal(before.group(1).replace(",", "")), before.start(1), before.end(1))
                if got:
                    hits.append(got)
            if len({h[0] for h in hits}) == 1:
                g = hits[0]
                keyed.setdefault((name, phase_key), []).append((g[0], cx.anchor(u.path, u.start + g[1],
                                                                               u.start + g[2]), u))
    for (name, scope), items in keyed.items():
        values: dict = {}
        for v, a, u in items:
            values.setdefault(v.normalize(), []).append((None, a))
        if len(values) < 2:
            continue
        clusters = list(values.values())
        for odd in _pick_odd(clusters):
            others = [x for cl in clusters if cl is not odd for x in cl]
            for _, a in odd:
                o = others[0][1]
                cx.add("setting", "review", "inconsistent_setting", a,
                       f"{_where_text(o)} gives {o['text']} for the {name}" + (f" ({scope})" if scope else "") +
                       ". If both are right, say what each applies to.", [x[1] for x in others],
                       {"setting": name, "scope": scope})


# ---------------------------------------------------------------- 5. dataset names

_DATASET_RE = re.compile(r"(?<![\w-])(?P<name>[A-Z][A-Za-z0-9]*(?:[-‐.][A-Za-z0-9]+)*(?:\s[A-Z0-9][A-Za-z0-9-]*)?)"
                         r"\s+(?:dataset|data\s+set|benchmark|corpus)\b")
_NOT_NAMES = {"the", "this", "that", "our", "each", "a", "an", "every", "synthetic", "public", "new", "full", "whole",
              "same", "first", "second", "original", "training", "test", "validation", "toy", "real", "large", "small"}


def _key_name(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


def _datasets(cx: _Ctx, ev: Evidence) -> None:
    names = set(ev.dims.get("dataset", set()))
    for path, text in cx.scan.files.items():
        blank, _ = blank_latex(text)
        for m in _DATASET_RE.finditer(blank):
            n = m.group("name").strip()
            if n.lower() not in _NOT_NAMES and n.split(" ")[0].lower() not in _NOT_NAMES and len(_key_name(n)) > 2:
                names.add(n)
    by_key: dict = {}
    for n in names:
        if re.search(r"[A-Z].*[A-Z0-9]|\d", n[1:] if n[:1].isupper() else n) and len(_key_name(n)) >= 4:
            by_key.setdefault(_key_name(n), set()).add(n)  # looks like a name: inner capitals or digits
    for key in by_key:
        # every spelling with the same letters and digits: "ToyReviews-2", "ToyReviews2", "Toy Reviews 2"
        rx = re.compile(r"(?<![\w-])" + r"[-‐._ ]?".join(map(re.escape, key)) + r"(?![\w-])", re.I)
        seen: dict = {}
        for path, text in cx.scan.files.items():
            blank, _ = blank_latex(text)
            for m in rx.finditer(blank):
                seen.setdefault(text[m.start():m.end()].lower(), []).append(cx.anchor(path, m.start(), m.end()))
        if len(seen) < 2:
            continue
        ordered = sorted(seen.values(), key=len)
        main = ordered[-1][0]["text"]
        for group in ordered[:-1]:
            cx.add("dataset", "review", "dataset_name_variants", group[0],
                   f"The same dataset is written as {main} elsewhere ({len(ordered[-1])} times). Use one name.",
                   [ordered[-1][0]] + group[1:], {"dataset": main})


# ---------------------------------------------------------------- 6. metric direction

_DIR_RE = re.compile(r"(?P<d>higher|larger|greater|lower|smaller)\s+(?:values?\s+)?(?:is|are|=|means?|indicates?|"
                     r"denotes?)?\s*better")
_ARROW_RE = re.compile(r"^[\s${}()]*(?:\\(?P<a>uparrow|downarrow|Uparrow|Downarrow)|(?P<u>[↑↓]))")
_FROM_TO = re.compile(r"\b(?P<verb>improv\w*|reduc\w*|lower(?:s|ed|ing)?|decreas\w*|increas\w*|rais(?:es|ed|ing)|"
                      r"boost\w*|cut(?:s|ting)?|drop(?:s|ped)?|fell|falls?|rose|rises?|degrad\w*|worsen\w*)\b"
                      r"(?P<mid>[^.;]{0,80}?)\bfrom\s*\$?\s*(?P<a>[-−]?\d+(?:\.\d+)?)\s*(?:\\?%)?\s*\$?\s*"
                      r"(?:\([^)]*\)\s*)?to\s*\$?\s*(?P<b>[-−]?\d+(?:\.\d+)?)", re.I)


_ACRONYMS = {"f1": "F1", "f1_score": "F1", "macro_f1": "macro F1", "micro_f1": "micro F1", "mae": "MAE",
             "rmse": "RMSE", "mse": "MSE", "auc": "AUC", "auroc": "AUROC", "roc_auc": "ROC AUC", "bleu": "BLEU",
             "rouge_l": "ROUGE-L", "wer": "WER", "cer": "CER", "em": "EM", "ppl": "perplexity", "tpr": "TPR",
             "rho": "correlation", "iou": "IoU", "miou": "mIoU", "ndcg": "nDCG", "mrr": "MRR"}


def metric_name(m: str) -> str:
    return _ACRONYMS.get(str(m).lower(), str(m).replace("_", " "))


def _direction(names, obs: list) -> str:
    """Which way is better for a measure with one of these names; "" when they don't agree or nobody knows."""
    known = {d for d in (meaning.better(n, obs) for n in names) if d}
    return known.pop() if len(known) == 1 else ""


def _as_given(o: dict) -> str:
    """A value as the author wrote it, with its unit when it was converted."""
    return f"{o['raw_value']} {o['original']['unit'] or ''}".strip() if "original" in o else o["raw_value"]


def _metric_before(text: str, pos: int, window: int = 60):
    hits = [m for m in _BASE.metric_mentions(text[max(0, pos - window):pos])]
    return hits[-1][2] if hits else None


def _directions(cx: _Ctx) -> None:
    stated: dict = {}
    for path, text in cx.scan.files.items():
        blank, _ = blank_latex(text)
        for m in _DIR_RE.finditer(blank):
            names = _metric_before(blank, m.start())
            if names:
                d = "higher" if m.group("d").lower() in ("higher", "larger", "greater") else "lower"
                stated.setdefault(names[0], []).append((d, cx.anchor(path, m.start(), m.end())))
        for s, e, names in _BASE.metric_mentions(blank):
            am = _ARROW_RE.match(blank[e:e + 20])
            if am:
                arrow = (am.group("a") or am.group("u") or "").lower()
                d = "higher" if arrow in ("uparrow", "↑") else "lower"
                stated.setdefault(names[0], []).append((d, cx.anchor(path, s, e + am.end(), "table")))
    for metric, items in stated.items():
        known = _direction((metric,), cx.obs)
        if known:
            for d, a in items:
                if d != known:
                    cx.add("direction", "contradicted", "direction_wrong", a,
                           f"For {metric_name(metric)}, {known} values are better; this says {d}.", [],
                           {"metric": metric})
        elif len({d for d, _ in items}) > 1:
            clusters = [[(None, a) for d, a in items if d == want] for want in ("higher", "lower")]
            for odd in _pick_odd(clusters):
                others = [x for cl in clusters if cl is not odd for x in cl]
                for _, a in odd:
                    cx.add("direction", "contradicted", "direction_conflict", a,
                           f"{_where_text(others[0][1])} says the opposite direction for {metric_name(metric)}.",
                           [x[1] for x in others], {"metric": metric})
    for u in cx.scan.units:
        if u.kind == "cell" or u.cited:
            continue
        for m in _FROM_TO.finditer(u.text):
            a, b = dec(m.group("a").replace("−", "-")), dec(m.group("b").replace("−", "-"))
            if a is None or b is None or a == b:
                continue
            verb = m.group("verb").lower()
            mentions = _BASE.metric_mentions(m.group("mid"))
            names = mentions[-1][2] if mentions else _metric_before(u.text, m.start())
            direction = _direction(names, cx.obs) if names else ""
            message = ""
            if verb.startswith(("improv", "boost")) and direction:
                better = b < a if direction == "lower" else b > a
                if not better:
                    message = (f"For {metric_name(names[0])}, {direction} values are better, so going from "
                               f"{m.group('a')} to {m.group('b')} is worse, not an improvement.")
            elif verb.startswith(("degrad", "worsen")) and direction:
                worse = b > a if direction == "lower" else b < a
                if not worse:
                    message = (f"For {metric_name(names[0])}, going from {m.group('a')} to {m.group('b')} is an "
                               "improvement.")
            elif verb.startswith(("reduc", "lower", "decreas", "cut", "drop", "fell", "fall")) and b > a:
                message = f"From {m.group('a')} to {m.group('b')} is an increase, not a decrease."
            elif verb.startswith(("increas", "rais", "rose", "rise")) and b < a:
                message = f"From {m.group('a')} to {m.group('b')} is a decrease, not an increase."
            if message:
                s = u.start + m.start("verb")
                cx.add("direction", "contradicted", "direction_from_to", cx.anchor(u.path, s, u.start + m.end("verb")),
                       message, [], {"metric": names[0] if names else ""})


# ---------------------------------------------------------------- 7. superiority claims

_SUPERIOR = re.compile(r"outperform\w*\s+(?:all|every|each)\b(?:(?:\s+[\w-]+){0,3}?\s+(?:baselines?|methods?|models?|"
                       r"competitors?|approaches?|systems?)\b)?|state[- ]of[- ]the[- ]art|\bSOTA\b"
                       r"|\b(?:the\s+)?best\s+(?:overall\s+)?"
                       r"(?:performance|results?|scores?)|achiev\w+\s+the\s+(?:highest|lowest|best|strongest)\b"
                       r"|\bconsistently\s+(?:outperform\w*|better|beats?|superior)|\bsuperior\s+to\s+all\b", re.I)
_NEGATION = re.compile(r"\b(?:not|no|never|fails? to|cannot|can't|without|nor|rather than|unlike)\b", re.I)


def _superiority(cx: _Ctx, obs: list, ours: set) -> None:
    oev = Evidence(obs)
    models = sorted({o["dims"]["model"] for o in obs if "model" in o["dims"]})
    for u in cx.scan.units:
        if u.kind == "cell" or u.cited:
            continue
        m = _SUPERIOR.search(u.text)
        if not m or _NEGATION.search(u.text[max(0, m.start() - 30):m.start()]):
            continue
        a = cx.anchor(u.path, u.start + m.start(), u.start + m.end())
        dims = oev.dim_mentions(u.text)
        named = [v for pos, v in dims.get("model", []) if pos < m.start()] or \
            [v for _, v in dims.get("model", [])]
        subject = named[0] if named else None
        if subject is None and re.search(r"\b(?:we|our|ours|proposed)\b", u.text, re.I) and len(ours) == 1:
            subject = next(iter(ours))
        if subject is None or subject not in models:
            cx.add("superiority", "review", "superiority_unchecked", a,
                   "Which model does this claim describe? No table or results row could be matched to check it.",
                   [], {})
            continue
        metrics = {n for _, _, names in oev.metric_mentions(u.text) for n in names}
        filters = {d: {v for _, v in hits} for d, hits in dims.items() if d not in ("model", "row", "metric")}
        groups: dict = {}
        for o in obs:
            if "model" not in o["dims"] or (metrics and o["metric"] not in metrics):
                continue
            if any(o["dims"].get(d) not in vals for d, vals in filters.items()):
                continue
            key = json.dumps([o["metric"], {k: v for k, v in o["dims"].items() if k != "model"}], sort_keys=True)
            groups.setdefault(key, []).append(o)
        losses, checked = [], 0
        for key, items in groups.items():
            metric = items[0]["metric"]
            direction = _direction((metric,), obs)
            try:
                items = meaning.common(items)
            except meaning.UnitError:
                continue
            mine = [o for o in items if o["dims"]["model"] == subject and dec(o["decimal_value"]) is not None]
            rivals = [o for o in items if o["dims"]["model"] != subject and dec(o["decimal_value"]) is not None]
            if not direction or not mine or not rivals:
                continue
            checked += 1
            v = num(mine[0]["decimal_value"])
            for r in rivals:
                rv = num(r["decimal_value"])
                if (rv < v) if direction == "lower" else (rv > v):
                    losses.append((r, mine[0], metric, json.loads(key)[1]))
        if losses:
            r, me, metric, rest = losses[0]
            where = ", ".join(f"{v}" for k, v in rest.items())
            cx.add("superiority", "contradicted", "superiority_contradicted", a,
                   f"{r['dims']['model']} has a better {metric_name(metric)} "
                   f"({_as_given(r)} against {_as_given(me)}"
                   + (f", {where}" if where else "") + f"), from {r.get('pointer') or 'your results'}.",
                   [], {"model": subject, "metric": metric},
                   evidence=[_evidence_ref(r), _evidence_ref(me)])
        elif not checked:
            cx.add("superiority", "review", "superiority_unchecked", a,
                   f"No table or results row compares {subject} with another model on this; check the claim.",
                   [], {"model": subject})


# ---------------------------------------------------------------- entry point

def check_consistency(scan: Scan, ev: Evidence, claims: list) -> list:
    """Findings of type "consistency" for a scanned manuscript. claims: the results check of the same scan (its
    decided claims are never reported again here)."""
    cx = _Ctx(scan, claims, ev.obs)
    decided = [c["anchor"] for c in claims if c["status"] in _DECIDED and (c.get("evidence") or c["type"] != "value")]
    tobs, where, ours = table_observations(scan, cx.sections)
    tev = Evidence(tobs, all_splits=True)
    tclaims = _against_tables(cx, tev, where, decided) if tobs else []
    _between_statements(cx, claims if ev.obs else tclaims, bool(ev.obs) or bool(tobs), need_model=not ev.obs)
    _counts(cx)
    _settings(cx)
    _datasets(cx, ev)
    _directions(cx)
    _superiority(cx, ev.obs or tobs, ours)
    out: list = []
    contradicted = [c["anchor"] for c in claims if c["status"] == "contradicted"]
    for f in cx.findings:
        if any(_overlaps(f["anchor"], a) for a in contradicted) or \
                any(_overlaps(f["anchor"], g["anchor"]) for g in out):
            continue
        out.append(f)
    order = {"contradicted": 0, "review": 1}
    out.sort(key=lambda f: (order.get(f["status"], 2), f["anchor"]["path"] != scan.main, f["anchor"]["path"],
                            f["anchor"]["start"]))
    return out


__all__ = ["CONSISTENCY_VERSION", "Sections", "check_consistency", "metric_name", "table_observations"]
