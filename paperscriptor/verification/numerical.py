"""Checking the numbers of a scanned manuscript against the evidence store.

A number becomes a claim when its unit names a measure (F1, recall, MAE...) or it counts something the evidence
counts ("5-fold"). The claim's context (model, dataset, split, aggregation and any other dimension of the evidence)
comes from the sentence, else the table cell's row and column header, else the caption. Observations are filtered
by metric and context first; only then are values compared. More than one remaining observation means review, never a
guess, unless they are repeated runs of one experiment: those give their mean, and a test (variation.py). Values are compared as Decimals at the precision the paper shows (ROUND_HALF_UP). The only calculations are
fraction-to-percent conversion, differences in percentage points, relative change against a positive baseline, and
comparisons ("outperforms") using the metric's direction, all between the two models the sentence names.

Statuses: direct, derived, review, contradicted.
"""

import hashlib
import re
from dataclasses import replace
from typing import Any
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from ..evidence import measures as meaning
from ..evidence.mapping import DIMENSIONS, INAPPLICABLE, UNKNOWN
from . import variation

ALIASES_VERSION = 5
FORMULA_VERSION = 2

# phrase -> metric names it can mean (only those present in the evidence count)
METRIC_ALIASES = [
    (r"macro[- ]?(?:averaged? )?f[-_]?\$?_?\{?1\}?\$?(?:[- ]scores?)?", ("macro_f1", "macro-f1", "f1_macro")),
    (r"micro[- ]?(?:averaged? )?f[-_]?\$?_?\{?1\}?\$?(?:[- ]scores?)?", ("micro_f1", "micro-f1", "f1_micro")),
    (r"\bf[-_]?\$?_?\{?1\}?\$?(?:[- ]scores?)?(?![\w])|f-measure", ("f1", "f1_score")),
    (r"\brecall\b|\bsensitivity\b|true positive rate|\btpr\b", ("recall", "sensitivity", "tpr")),
    (r"\bprecision\b", ("precision",)),
    (r"\baccuracy\b|\bacc\.", ("accuracy", "acc")),
    (r"\bauroc\b|roc[- ]auc|\bauc\b", ("auc", "auroc", "roc_auc")),
    (r"\bmae\b|mean absolute error", ("mae",)),
    (r"\brmse\b|root mean squared? error", ("rmse",)),
    (r"\bmse\b|(?<!root )mean squared? error", ("mse",)),
    (r"\\rho\b|spearman(?:'s)?(?: rank)?(?: correlation)?|\bcorrelation\b", ("rho", "spearman", "pearson", "r")),
    (r"\bbleu\b", ("bleu",)),
    (r"\brouge[-_ ]?l\b", ("rouge_l", "rouge-l")),
    (r"\bperplexity\b|\bppl\b", ("perplexity", "ppl")),
    (r"\blatency\b", ("latency", "latency_ms")),
    (r"\bthroughput\b", ("throughput",)),
    (r"\bloss\b", ("loss",)),
    (r"\bwer\b|word error rate", ("wer",)),
    (r"\bexact match\b|\bem\b", ("em", "exact_match")),
    (r"\bm?iou\b|intersection over union|\bjaccard\b", ("iou", "miou", "jaccard")),
    (r"\bdice\b(?:[- ]coefficient|[- ]scores?)?", ("dice",)),
    (r"\bn?dcg(?:@\d+)?\b", ("ndcg",)),
    (r"\bmrr\b|mean reciprocal rank", ("mrr",)),
    (r"\bspecificity\b", ("specificity",)),
]
COUNT_NOUNS = {"fold": "folds", "folds": "folds", "seed": "seeds", "seeds": "seeds", "run": "runs", "runs": "runs",
               "repetition": "repetitions", "repetitions": "repetitions"}
_COUNT_AFTER = re.compile(r"[- ]?(fold|folds|seeds?|runs?|repetitions?)\b", re.I)
SPLIT_ALIASES = {"test": ("test", "testing", "held-out", "held out"), "validation": ("validation", "val", "dev",
                 "development"), "train": ("train", "training")}
AGGREGATION_WORDS = ("mean", "average", "averaged", "median", "pooled", "best", "maximum", "max")
_BETTER = r"outperform(?:s|ed|ing)?|beats?|surpass(?:es|ed)?|exceeds?|exceeded|improves? (?:on|over|upon)|" \
          r"is better than|better than|leads?|led|ahead of"
_WORSE = r"underperform(?:s|ed)?|trails?|trailed|falls? behind|lags? behind|is worse than|worse than"
_HIGHER = r"higher (?:[\w$\\{}-]+ ){0,3}than"
_LOWER = r"lower (?:[\w$\\{}-]+ ){0,3}than"
_COMPARE_RE = re.compile(rf"\b(?:(?P<better>{_BETTER})|(?P<worse>{_WORSE})|(?P<higher>{_HIGHER})|(?P<lower>{_LOWER}))\b",
                         re.I)
_DELTA_BEFORE = re.compile(r"(?:\bby|(?:improvement|gain|increase|reduction|decrease|drop|change|difference|"
                           r"margin|lead|advantage)s?\s+(?:of\s+)?)\s*(?:about|approximately|roughly|nearly)?\s*\$?\s*$",
                           re.I)
_RELATIVE = re.compile(r"\brelative", re.I)
_COST_BEFORE = re.compile(r"\b(?:costs?|costing|gains?|gaining|loses?|losing|adds?|adding|drops?|dropping)\s*"
                          r"(?:about|approximately|roughly|nearly)?\s*\$?\s*$", re.I)
_PARAM_BEFORE = re.compile(r"\\(?:sigma|alpha|beta|lambda|gamma|tau|epsilon|varepsilon|eta|mu|theta|delta)\s*=\s*"
                           r"\$?\s*$|\b(?:k|T|lr)\s*=\s*\$?\s*$")
# words for a setting; the columns of a parameter sweep add their own names (Evidence.settings)
_SETTING_WORDS = r"threshold|cut-?off|temperature|learning rate|dropout rate|weight decay|batch size|beam size"
_SYMBOL = r"\\(?:sigma|alpha|beta|lambda|gamma|tau|epsilon|varepsilon|eta|mu|theta|delta)(?![A-Za-z])"
_PLACED_BEFORE = re.compile(r"(?:\b(?:at|with|for|using)\s*|[=@]\s*)\$?\s*$", re.I)
_DIGITS = re.compile(r"(?<![\w.])(?:\d+(?:\.\d+)?|\.\d+)(?![\w])")
_NAMED_BY_BEFORE = re.compile(r"\b(?:seed|fold|run|split|epoch|step|checkpoint)s?\s*(?:=|:|#|no\.?)?\s*\$?\s*$", re.I)
_UNIT_AFTER = re.compile(r"\s*(?:\\,|~|\\ )?\s*(?:ms|s|sec|seconds?|minutes?|min|h|hours?|days?|GB|MB|KB|TB|GiB|MiB|"
                         r"GHz|MHz|M|B|K|k|params?|parameters|tokens?|px|pixels?|W|kWh|FLOPs?)\b")
_UNIT_METRICS = {"latency", "latency_ms", "throughput", "loss", "perplexity", "ppl"}
_POINTS_DELTA = re.compile(r"\s*(?:\\%|%)?\s*(?:[\w-]+\s+){0,2}?(?:percentage\s+)?points?\s+(?:higher|lower|better|"
                           r"worse|more|less|above|below|ahead|behind)\b", re.I)
_FROM_BEFORE = re.compile(r"\bfrom\s*\$?\s*$", re.I)
_TO_AFTER = re.compile(r"\s*\$?\s*(?:\([^)]*\)\s*)?to\s*\$?\s*[-−]?\.?\d", re.I)
_LEVEL_AFTER = re.compile(r"\s*(?:\\%|%|percent)?[\s~-]*(?:(?:bootstrap(?:ped)?|two-sided)\s+)?(?:confidence|credible|prediction|CIs?\b|intervals?\b)", re.I)
_SIGNIFICANCE = re.compile(r"\bsignificant(?:ly)?\b|\bp\s*[<=≤]|\bp-value", re.I)


# an ablation: "fusion without gate", "fusion w/o gate", "Without the gate, fusion ..."
_ABLATED = re.compile(r"^(?:(?P<base>.+?)[\s_(,-]+)?(?:without|w/?o|no|minus)[\s_-]+(?P<part>[^()]+?)\)?$", re.I)
_WITHOUT = r"(?:without|w/?o|no|removing|dropping|omitting|minus)"
_VARIANT = re.compile(r"\b(?:without|w/o|removing|dropping|omitting|replacing|disabling|ablat\w+)(?![\w-])", re.I)
_CLAUSES = re.compile(r";|,\s+(?:and|but|while|whereas|compared|against|versus|vs)\b|\b(?:but|while|whereas|compared (?:with|to)|against|versus|vs)\b", re.I)


def norm(s: str) -> str:
    return re.sub(r"[\s_\-]+", " ", (s or "").strip().lower())


def dec(s) -> Decimal | None:
    try:
        return None if s is None else Decimal(str(s))
    except InvalidOperation:
        return None


def num(s) -> Decimal:
    """A decimal already known to be valid (checked before the call)."""
    v = dec(s)
    if v is None:
        raise ValueError(f"not a number: {s!r}")
    return v


def places_of(v: Decimal) -> int:
    """Decimal places of a finite value (0 for NaN or infinity)."""
    e = v.as_tuple().exponent
    return -e if isinstance(e, int) and e < 0 else 0


def show(d: Decimal, places: int) -> Decimal:
    return d.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)


class Evidence:
    """The active observations of a project, indexed for claim matching."""

    def __init__(self, observations: list, all_splits: bool = False):
        """all_splits: read every split name in the text (test, validation, train), even those the observations lack,
        so "validation F1" is never matched to a test value. Always on when the observations have a split."""
        self.obs = [o for o in observations]
        self.metrics = sorted({o["metric"] for o in self.obs})
        self.dims: dict = {}
        for o in self.obs:
            for k, v in o["dims"].items():
                if k != "metric" and v not in (UNKNOWN, INAPPLICABLE):
                    self.dims.setdefault(k, set()).add(v)
        self._dim_res: dict = {}
        for d, values in self.dims.items():
            ablated = {v: m for v in values if (m := _ABLATED.match(v))} if d not in ("split", "aggregation", "seed", "fold", "run") else {}
            parts = [norm(m["part"]) for m in ablated.values()]
            pats = []
            for v in sorted(values, key=len, reverse=True):
                if d in ("seed", "fold", "run") and re.fullmatch(r"\d+", v):
                    # a bare number names a seed or fold only after its word ("seed 1"), never "Table 1"
                    pats.append((re.compile(rf"(?<![\w-]){d}s?\s*(?:=|:|#|no\.?)?\s*{v}(?![\w.-])", re.I), v))
                    continue
                words = SPLIT_ALIASES.get(v.lower(), (v,)) if d == "split" else (v,)
                digits = dec(v) is not None    # a layer count of 1 isn't in "1.20 ms"
                for w in words:
                    pats.append((re.compile((r"(?<![\w.-])" if digits else r"(?<![\w-])") + re.escape(norm(w)).replace(r"\ ", r"[\s_\-]+") +
                                            (r"(?![\w-]|\.\d)" if digits else r"(?![\w-])"), re.I), v))
                if v in ablated:
                    base, part = (re.escape(norm(x or "")).replace(r"\ ", r"[\s_\-]+") for x in ablated[v].group("base", "part"))
                    left_out = rf"{_WITHOUT}[\s~]+(?:(?:the|a|an|its|our|any)[\s~]+)?{part}(?![\w-])"
                    if base:
                        pats.append((re.compile(rf"(?<![\w-]){base}[\s~(]+{left_out}", re.I), v))
                        pats.append((re.compile(rf"(?<![\w-]){left_out},?[\s~]+(?:(?:the|our)[\s~]+)?{base}(?![\w-])", re.I), v))
                    if parts.count(norm(ablated[v]["part"])) == 1:
                        pats.append((re.compile(rf"(?<![\w-]){left_out}", re.I), v))
            if d == "aggregation":
                for w in AGGREGATION_WORDS:
                    if not any(norm(w) == norm(v) for v in values):
                        pats.append((re.compile(rf"\b{w}\b", re.I), w))
            if d == "split":
                self._other_splits(pats, values)
            self._dim_res[d] = pats
        if all_splits and "split" not in self._dim_res:
            self._dim_res["split"] = []
            self._other_splits(self._dim_res["split"], set())
        self._metric_res = []
        have = {norm(m): m for m in self.metrics}
        for pat, names in METRIC_ALIASES:
            hits = tuple(dict.fromkeys(have[norm(n)] for n in names if norm(n) in have))  # "micro_f1" once
            # a measure the evidence lacks is still a claim: it needs review, never a silent pass
            self._metric_res.append((re.compile(pat, re.I), hits or (names[0],)))
        covered = {m for _, hits in self._metric_res for m in hits}
        for m in self.metrics:  # any other metric of the evidence, by its own name
            if m not in covered and len(m) > 1 and m not in COUNT_NOUNS.values():
                self._metric_res.append((re.compile(r"(?<![\w-])" + re.escape(norm(m)).replace(r"\ ", r"[\s_\-]+")
                                                    + r"(?![\w-])", re.I), (m,)))
        # the columns of a parameter sweep ("tau": 0.3, 0.5, 0.7): numbers that name a result and are none themselves
        self.settings = {d: values for d, values in self.dims.items() if d not in DIMENSIONS
                         and all((v := dec(x)) is not None and v.is_finite() for x in values) and not self.metric_mentions(norm(d))}
        own_names = [re.escape(norm(d)).replace(r"\ ", r"[\s_\-]+") for d in self.settings]
        word = rf"(?<![\w\\-])(?:{'|'.join([*own_names, _SETTING_WORDS])})"
        noun, gap, num_ = rf"(?:{word}s?(?![\w-])|{_SYMBOL})", r"[\s~$]*", r"(?:\d+(?:\.\d+)?|\.\d+)"
        self._setting_name = re.compile(rf"[\s$({{]*(?:(?!(?:no|not|without|with|w)\b)[\w-]+\s+){{0,2}}{noun}(?:[\s~$(){{}}]|{_SYMBOL})*", re.I)
        self._setting_before = re.compile(
            rf"{noun}{gap}(?:\)?{gap}(?:(?:is\s+|was\s+)?(?:set|fixed|equal)\s+(?:to|at)|of|at|=)(?:\s+(?:about|around))?{gap})?$"
            rf"|\b(?:when|if|where|while|once)\s+(?:(?:the|our|a)\s+)?\$?{noun}{gap}(?:is|was){gap}$", re.I)
        self._settings_before = re.compile(
            rf"(?:{word}s|{_SYMBOL}{gap}\\in){gap}(?:(?:of|from|between|at|=)\s+)?[\s~$\\{{]*"
            rf"(?:{num_}{gap}(?:,\s*(?:and\s|or\s)?|and|or|to|through|--?|–){gap})+$", re.I)
        self._setting_after = re.compile(rf"[\s~$]+{word}s?(?![\w-])(?!{gap}(?:=|of\b|at\b|\d|\.\d))", re.I)

    def names_setting(self, text: str) -> bool:
        """A column header or a row label of settings ("Threshold", "Margin threshold $\\tau$"), not of results ("F1 at
        threshold") or of a variant ("No temperature", "+ dropout")."""
        return bool(self._setting_name.fullmatch(text)) and not self.metric_mentions(text)

    def is_setting(self, text: str, start: int, end: int) -> bool:
        """The words around the number at start:end call it a setting ("a threshold of 0.5"), so it is no result."""
        before = text[max(0, start - 80):start]
        if _PARAM_BEFORE.search(before) or self._setting_before.search(before) or self._setting_after.match(text[end:]):
            return True
        value = dec(text[start:end])
        return bool(self._settings_before.search(before)) and any(dec(v) == value for vs in self.settings.values() for v in vs)

    @staticmethod
    def _other_splits(pats: list, values: set) -> None:
        have = {norm(v) for v in values}
        for split, words in SPLIT_ALIASES.items():
            if split not in have and not any(norm(w) in have for w in words):
                for w in words:
                    pats.append((re.compile(r"(?<![\w-])" + re.escape(w).replace(r"\ ", r"[\s_\-]+") + r"(?![\w-])",
                                            re.I), split))

    def metric_mentions(self, text: str) -> list:
        """[(start, end, (metric names))], longest first where they overlap."""
        found = []
        for rx, names in self._metric_res:
            for m in rx.finditer(text):
                found.append((m.start(), m.end(), names))
        found.sort(key=lambda x: (x[0], -(x[1] - x[0])))
        out, last = [], -1
        for s, e, names in found:
            if s >= last:
                out.append((s, e, names))
                last = e
        return out

    def dim_mentions(self, text: str) -> dict:
        """{dimension: [(start, value)]} in order of appearance."""
        out = {}
        for d, pats in self._dim_res.items():
            hits: list = []
            used: list = []
            for rx, v in pats:
                for m in rx.finditer(text):
                    if not any(a <= m.start() < b for a, b in used):
                        hits.append((m.start(), v))
                        used.append((m.start(), m.end()))
            if hits:
                out[d] = sorted(hits)
        return out

    def count_metric(self, noun: str) -> str | None:
        target = COUNT_NOUNS.get(noun.lower())
        for m in self.metrics:
            if target and norm(m).replace(" ", "") in (target, target[:-1], "n" + target, "num" + target,
                                                       "number of " + target):
                return m
        return None

    def candidates(self, metric: str, context: dict) -> list:
        out = []
        for o in self.obs:
            if o["metric"] != metric:
                continue
            if all(o["dims"].get(d) in allowed for d, allowed in context.items()):
                out.append(o)
        return out


    def pool(self, metric: str, found: list) -> variation.Pool | None:
        """Results that fit one context, as one result with its repeated runs and its spread."""
        out = variation.pool(found)
        if out and out.spread is None and out.one:
            dims = {k: v for k, v in out.one["dims"].items() if k != "metric"}
            same = [o for o in self.obs if variation.spread_of(o["metric"]) == metric and o["decimal_value"] is not None
                    and {k: v for k, v in o["dims"].items() if k != "metric"} == dims]
            try:
                out.spread = meaning.spread(same[0], out.one) if len(same) == 1 else None
            except meaning.UnitError:
                out.spread = None
        return out

    def better(self, metric: str) -> str:
        return meaning.better(metric, self.obs)


def _ordered_values(hits: list) -> list:
    seen = []
    for _, v in hits:
        if v not in seen:
            seen.append(v)
    return seen


def _row_settings(ev: Evidence, unit) -> tuple[dict, set]:
    """The settings a table gives for a cell in another column of its row, or above it: ({dim: set}, unclear dims)."""
    found: dict = {}
    unclear: set = set()
    for name, text in unit.beside:
        digits = _DIGITS.findall(text) if ev.names_setting(name) else []
        if len(digits) != 1:
            continue
        value, plain = dec(digits[0]), norm(re.sub(r"[\\${}]", " ", name))
        dims = [d for d in ev.settings if re.search(rf"(?<!\w){re.escape(norm(d))}(?!\w)", plain)] or list(ev.settings)
        hits = [(d, v) for d in dims for v in ev.settings[d] if dec(v) == value]
        if len(hits) == 1:
            found[hits[0][0]] = {hits[0][1]}
        elif not hits and len(dims) == 1:
            found[dims[0]] = {digits[0]}       # a setting the results don't have
        else:
            unclear.update(dims)
    return found, unclear


def _setting_hits(ev: Evidence, text: str, hits: list) -> list:
    """The numbers of a sentence or caption that name a setting: those its words call one, else those at a place for
    one ("at 0.5"). A result that happens to equal a setting ("recall is 0.7") names none."""
    called = [h for h in hits if (m := _DIGITS.match(text, h[0])) and ev.is_setting(text, m.start(), m.end())]
    return called or [h for h in hits if _PLACED_BEFORE.search(text[max(0, h[0] - 20):h[0]])]


def _context_for(ev: Evidence, unit, index: int, same_metric: list) -> tuple[dict, dict, set]:
    """(context constraints {dim: set}, where each came from {dim: layer}, dimensions the text leaves unclear) for the
    index-th of same_metric numbers. Unclear: a number equals a setting, and the words don't say if it is one."""
    context, source = {}, {}
    n = same_metric[index]
    beside, unclear = _row_settings(ev, unit)
    layers = [("sentence" if unit.kind == "sentence" else unit.kind, unit.text)] if unit.kind != "cell" else []
    layers += list(unit.layers)
    for name, text in layers:
        mentions = ev.dim_mentions(text)
        for d, hits in mentions.items():
            if d in context or d in unclear:
                continue
            if d in ev.settings and name in ("sentence", "caption"):
                hits = _setting_hits(ev, text, hits)
                if not hits:
                    unclear.add(d)
                    continue
            values = _ordered_values(hits)
            own = [v for p, v in hits if n is not None and text is unit.text and n.start <= unit.start + p < n.end]
            if own and len(values) == 1:
                unclear.add(d)                 # a number is never its own context
                continue
            if len(values) == 1:
                context[d] = {values[0]}
            elif name in ("sentence", "caption") and len(values) == len(same_metric) and index < len(values) and values[index] not in own:
                context[d] = {values[index]}   # "fusion ... 0.820, compared with 0.780 for the baseline"
            else:
                context[d] = set(values)
            source[d] = name
        if name == "cell":             # its own row comes before the caption
            for d in beside.keys() - context.keys():
                context[d], source[d] = beside[d], "row"
    return context, source, unclear


def _evidence_ref(o: dict) -> dict:
    o = o.get("original", o)      # as the results file has it, not as it was converted for a comparison
    ref = {"observation_id": o["id"], "snapshot_id": o["snapshot_id"], "source_id": o.get("source_id"),
           "value": o["raw_value"], "decimal": o["decimal_value"], "unit": o["unit"], "dims": o["dims"]}
    if o.get("pointer"):
        ref["pointer"] = o["pointer"]
    else:
        ref.update(record=o["record"], column=o["column_name"], line_start=o["line_start"], line_end=o["line_end"])
    return ref


def utf16_len(s: str) -> int:
    return len(s.encode("utf-16-le")) // 2


def _anchor(unit, start: int, end: int, files: dict) -> dict:
    """start/end: code point offsets in the file (Python). ch/len16: the column in its line and the length in UTF-16
    code units, as browser editors count them (an emoji is one code point but two UTF-16 units)."""
    text = files[unit.path]
    line_start = text.rfind("\n", 0, start) + 1
    return {"path": unit.path, "start": start, "end": end, "line": text.count("\n", 0, start) + 1,
            "ch": utf16_len(text[line_start:start]), "len16": utf16_len(text[start:end]),
            "text": text[start:end], "sentence": re.sub(r"\s+", " ", unit.raw).strip()[:400]}


def _claim_id(unit, n_index: int, kind: str) -> str:
    sentence = re.sub(r"\s+", " ", unit.raw).strip()
    basis = f"{unit.path}|{sentence}|{kind}|{n_index}"
    return "c_" + hashlib.sha256(basis.encode()).hexdigest()[:12]


def context_hash(unit) -> str:
    return hashlib.sha256(re.sub(r"\s+", " ", unit.raw).strip().encode()).hexdigest()[:16]


def _compare_value(n, o) -> tuple[str, str, dict]:
    """(status, reason, calculation) for a reported number against one observation."""
    r = num(n.value)
    v = num(o["decimal_value"])
    calc: dict[str, Any] = {"operation": "identity", "operands": [o["id"]], "formula_version": FORMULA_VERSION,
            "rounding": f"ROUND_HALF_UP to {n.decimals} decimal(s)"}
    unit = (o["unit"] or "").lower()
    if n.percent and unit in ("fraction", "", "ratio", "proportion"):
        v = v * 100
        calc.update(operation="fraction_to_percent", expression=f"{o['decimal_value']} × 100 = {v.normalize():f}%")
    elif n.percent and unit not in ("percent", "%", "pct"):
        return "review", "unit_mismatch", calc
    shown = show(v, n.decimals) if n.decimals < places_of(v) else v
    calc["result"] = f"{shown:f}"
    if shown == r:
        return "direct", "unique_context_match" if calc["operation"] == "identity" else "unit_conversion", calc
    if n.approx:
        return "review", "approximate_without_tolerance", calc
    if shown == -r and r != 0:
        return "contradicted", "sign_mismatch", calc
    if unit == "count" or o["metric"] in COUNT_NOUNS.values():
        return "contradicted", "count_mismatch", calc
    return "contradicted", "value_mismatch", calc


def _also_matches(ev: Evidence, n, metric: str, chosen: dict) -> list:
    """Other observations the reported value equals: explains swapped metrics and wrong splits."""
    out = []
    r = num(n.value)
    for o in ev.obs:
        if o is chosen or o["decimal_value"] is None:
            continue
        v = num(o["decimal_value"])
        if n.percent and (o["unit"] or "").lower() in ("fraction", ""):
            v = v * 100
        if (show(v, n.decimals) if n.decimals < places_of(v) else v) == r:
            diff = {k: o["dims"].get(k) for k in set(o["dims"]) | set(chosen["dims"])
                    if o["dims"].get(k) != chosen["dims"].get(k)}
            out.append({"observation_id": o["id"], "differs_in": diff})
    return out[:5]


def _compare_runs(n, runs: list) -> dict:
    """A reported number against repeated runs: it should be their mean (or median), not the best of them."""
    def fits(value) -> bool:
        return _compare_value(n, dict(runs[0], decimal_value=str(value)))[0] == "direct"
    count, avg = variation.repeats_word(runs), variation.mean(runs)
    values = [num(o["decimal_value"]) for o in runs]
    better = meaning.better(runs[0]["metric"], runs)
    out: dict[str, Any] = {"evidence": [_evidence_ref(o) for o in runs[:20]], "calculation": {
        "operation": "mean", "operands": [o["id"] for o in runs], "formula_version": FORMULA_VERSION,
        "expression": f"mean of {count} = {avg:f}", "result": f"{avg:f}"}}
    if fits(avg):
        return dict(out, status="derived", reason="mean_of_runs")
    if fits(variation.middle(runs)):
        return dict(out, status="derived", reason="median_of_runs")
    if better != "higher" and fits(min(values)) or better != "lower" and fits(max(values)):
        return dict(out, status="review", reason="best_of_runs", message=f"This is the best of {count}, not their mean ({avg:f}). "
                    "Report the mean, or say that it is the best run.")
    return dict(out, status="review", reason="not_mean_of_runs", message=f"The mean of {count} is {avg:f}. Say what this number is.")


def _in_percent(unit, n, cands: list) -> bool:
    """A table cell in percent without its own sign: "F1 (\\%)" is in the header or row, or 82.2 stands for a fraction."""
    if unit.kind != "cell" or n.percent or not cands or any((o["unit"] or "").lower() not in ("fraction", "") for o in cands):
        return False
    if any("%" in text for name, text in unit.layers if name in ("header", "row")):
        return True
    return abs(num(n.value)) > Decimal("1.5") and all((o["unit"] or "").lower() == "fraction" for o in cands)


def _unknown_row(unit, ev: Evidence) -> bool:
    """A table row whose name the results don't know ("BERT", from another paper) isn't about the one result that fits."""
    label = next((t for name, t in unit.layers if name == "row"), "") if unit.kind == "cell" else ""
    return bool(re.search(r"[A-Za-z]{2}", label)) and not ev.dim_mentions(label) and not ev.metric_mentions(label)


def _unknown_variant(unit, start: int, context: dict) -> bool:
    """The text speaks of a model with a part left out ("without the gate, fusion ..."), and the results have no such model.

    The number belongs to that variant, so the full model's result says nothing about it."""
    if any(_ABLATED.match(str(v)) for d, vs in context.items() if d != "metric" for v in (vs if isinstance(vs, list) else [vs])):
        return False
    if unit.kind == "cell":
        return any(_VARIANT.search(t) or _ABLATED.match(t.strip()) for name, t in unit.layers if name == "row")
    a, b = 0, len(unit.text)
    for m in _CLAUSES.finditer(unit.text):
        if m.end() <= start:
            a = m.end()
        elif m.start() >= start:
            b = m.start()
            break
    return bool(_VARIANT.search(unit.text[a:b]))


def check_scan(scan, ev: Evidence) -> list:
    """All claims of a scan with their status."""
    claims: list[dict[str, Any]] = []
    has_test = any(re.search(r"p.?val|p$", m) for m in ev.metrics)
    for unit in scan.units:
        first = len(claims)
        mentions = ev.metric_mentions(unit.text)
        layer_metrics = []
        for _name, text in unit.layers:
            mm = {names for _, _, names in ev.metric_mentions(text)}
            if mm:
                layer_metrics = list(mm)
                break
        values: list = []
        deltas: list = []
        named = dict(unit.layers) if unit.kind == "cell" else {}
        in_settings = ev.names_setting(named.get("header") or named.get("row", ""))
        for i, n in enumerate(unit.numbers):
            local = n.start - unit.start
            count = _COUNT_AFTER.match(unit.text[n.end - unit.start:]) if not n.percent else None
            if count and ev.count_metric(count.group(1)):
                values.append((i, n, (ev.count_metric(count.group(1)),)))
                continue
            if count and not n.word:              # "over 5 seeds": how many runs there were, not what they gave
                noun = COUNT_NOUNS.get(count.group(1).lower(), "")
                have = len(ev.dims.get(noun[:-1], ()))
                if have and num(n.value) > have:
                    values.append((i, n, (noun,)))
                continue
            if _LEVEL_AFTER.match(unit.text[n.end - unit.start:]):
                continue                          # "95% confidence interval": the level, not a result
            before = unit.text[max(0, local - 40):local]
            if n.word:
                continue  # "three-run means": a number word is only read as a count
            if _FROM_BEFORE.search(before) and _TO_AFTER.match(unit.text[n.end - unit.start:]):
                continue  # "improves F1 from 0.780 to 0.820": the old value is not the subject's result
            after = unit.text[n.end - unit.start:]
            if not n.word and re.match(r"-[A-Za-z]", after):
                continue  # "60-second window", "8-core CPU": a modifier, not a result
            if re.search(r"(?:\\pm|±)\s*\$?\s*$", before):
                continue  # "0.931 $\\pm$ 0.004": the spread, not a result
            if re.search(r"[A-Za-z][-‐]$", before) or ev.is_setting(unit.text, local, n.end - unit.start) or in_settings:
                continue  # part of a name ("Blur-3", "CIFAR-10") or a setting ("$\\sigma=2.0$", "a threshold of 0.5")
            if n.decimals == 0 and not n.percent and _NAMED_BY_BEFORE.search(before):
                continue  # "with seed 1", "fold 3": names a run, not a result
            if _POINTS_DELTA.match(after) or re.match(r"\s*\$?\s*[\w\\{}-]{1,15}\$?\s+points?\b", after) or \
                    re.search(r"\+\s*\$?\s*$", before):
                continue  # "2.4 points higher than": a difference, not a value
            if not (n.percent or n.pp) and (_DELTA_BEFORE.search(before) or _COST_BEFORE.search(before)):
                continue  # "exceeds it by 8.3 points", "costs 2.5 F1 points": a difference in the metric's units
            if n.pp or (n.percent and (_DELTA_BEFORE.search(before) or _RELATIVE.search(unit.text[local:local + 60]))):
                deltas.append((i, n))
                continue
            names = None
            prev = [m for m in mentions if m[1] <= local]
            nxt = [m for m in mentions if m[0] >= n.end - unit.start]
            gap = unit.text[n.end - unit.start:nxt[0][0]] if nxt else ""
            gap = re.sub(r"\$?\s*(?:\\pm|±)\s*\$?\s*\d*\.?\d+\s*\$?", " ", gap)  # "85.2 $\\pm$ 0.6 micro-F1"
            next_ok = bool(nxt) and len(gap.split()) <= 3 and len(gap.strip(" $~{}")) <= 30 and not re.search(
                r"\d|[,;:()]|\b(?:and|or|vs|while|but|than|with|of|for|to|at|in|on|compared|against)\b", gap)
            # "87.2% foreground IoU and 79.4% boundary F1": a number takes the measure right after it when the measure
            # before it already belongs to an earlier number
            used = bool(prev) and (any(prev[-1][1] <= o.start - unit.start < local for o in unit.numbers) or bool(
                re.search(r"\b(?:and|while|whereas|but)\b|[,;]", unit.text[prev[-1][1]:local])))
            if next_ok and (not prev or used):
                names = nxt[0][2]
            elif prev:
                names = prev[-1][2]
            elif len(layer_metrics) == 1:
                names = layer_metrics[0]
            if names and prev and _UNIT_AFTER.match(after) and not set(names) & _UNIT_METRICS:
                names = None  # "0.931 AUROC at 94 ms": a time or size is not the ratio named before it
            if names:
                values.append((i, n, names))
        by_metric: dict = {}
        for i, n, names in values:
            by_metric.setdefault(names, []).append(n)
        for i, n, names in values:
            same = by_metric[names]
            context, source, unclear = _context_for(ev, unit, same.index(n), same)
            claim: dict[str, Any] = {"claim_id": _claim_id(unit, i, "value"), "type": "value",
                     "anchor": _anchor(unit, n.start, n.end, scan.files),
                     "reported": {"value": n.value, "text": n.text, "percent": n.percent, "decimals": n.decimals,
                                  "approximate": n.approx},
                     "context": {d: sorted(v) if len(v) > 1 else next(iter(v)) for d, v in context.items()},
                     "context_from": source, "context_hash": context_hash(unit), "evidence": [], "calculation": None}
            if len(names) > 1:
                claim["context"]["metric"] = list(names)
                cands = [o for m in names for o in ev.candidates(m, context)]
            else:
                claim["context"]["metric"] = names[0]
                cands = ev.candidates(names[0], context)
            if _in_percent(unit, n, cands):
                n = replace(n, percent=True)
                claim["reported"]["percent"] = True
            runs = ev.pool(names[0], cands) if len(cands) > 1 and len(names) == 1 else None
            if runs and runs.one:
                cands = [runs.one]
            if unit.cited:
                claim.update(status="review", reason="attributed_result")
            elif not cands:
                known = any(m in ev.metrics for m in names)
                claim.update(status="review", reason="no_matching_observation" if known else
                             "fewer_runs" if names[0] in COUNT_NOUNS.values() else "no_evidence_for_metric")
            elif runs and not runs.one:
                claim.update(_compare_runs(n, runs.runs))
            elif len(cands) > 1:
                claim.update(status="review", reason="ambiguous_context")
                claim["candidates"] = [_evidence_ref(o) for o in cands[:10]]
            elif cands[0]["decimal_value"] is None:
                claim.update(status="review", reason="unknown_value", evidence=[_evidence_ref(cands[0])])
            else:
                status, reason, calc = _compare_value(n, cands[0])
                claim.update(status=status, reason=reason, evidence=[_evidence_ref(cands[0])], calculation=calc)
                claim["implied"] = sorted(d for d in ev.dims if d not in context and d != "metric")
                if status == "contradicted" and unclear:
                    claim.update(status="review", reason="ambiguous_context", evidence=[], calculation=None, candidates=[_evidence_ref(cands[0])])
                elif status == "contradicted":
                    claim["also_matches"] = _also_matches(ev, n, names[0], cands[0])
            if claim["status"] == "contradicted" and "model" in ev.dims and "model" not in context and _unknown_row(unit, ev):
                claim.update(status="review", reason="no_matching_observation", evidence=[], calculation=None)
                claim.pop("also_matches", None)
            claims.append(claim)
        claims += _comparisons(unit, ev, mentions, deltas, scan.files, has_test)
        for claim in claims[first:]:
            if claim["status"] not in ("direct", "derived") and claim["evidence"] and _unknown_variant(unit, claim["anchor"]["start"] - unit.start, claim["context"]):
                claim.update(status="review", reason="no_matching_observation", evidence=[], calculation=None, variant=True)
                for key in ("also_matches", "message", "implied"):
                    claim.pop(key, None)
    return claims


def _comparisons(unit, ev: Evidence, mentions: list, deltas: list, files: dict, has_test: bool) -> list:
    """Comparative statements ("fusion outperforms the baseline"), their margins and significance wording."""
    out: list = []
    m = _COMPARE_RE.search(unit.text)
    models = ev.dim_mentions(unit.text).get("model", [])
    metrics = {names for _, _, names in mentions}
    pair: Any = None
    if m:
        before = [v for p, v in models if p < m.start()]
        after = [v for p, v in models if p >= m.end()]
        if before and after and before[-1] != after[0]:
            pair = (before[-1], after[0])
    elif len(_ordered_values(models)) == 2 and deltas:
        pair = tuple(_ordered_values(models))
    if not m and not deltas:
        return out
    claim_base: dict[str, Any] = {"context_hash": context_hash(unit), "evidence": [], "calculation": None}
    claim: dict[str, Any] | None
    if m:
        kind = next(k for k in ("better", "worse", "higher", "lower") if m.group(k))
        claim = dict(claim_base, claim_id=_claim_id(unit, 0, "comparison"), type="comparison",
                     anchor=_anchor(unit, unit.start + m.start(), unit.start + m.end(), files),
                     reported={"text": m.group(0), "direction": kind}, context={})
        out.append(claim)
    else:
        claim = None
    resolved: Any = None
    clash = False                 # the two results are in units that can't be compared
    refs: list = []
    verdict: variation.Verdict | None = None
    if pair and len(metrics) == 1 and len(next(iter(metrics))) == 1:
        metric = next(iter(metrics))[0]
        context, _, _ = _context_for(ev, unit, 0, [None])
        context.pop("model", None)
        found = [ev.candidates(metric, dict(context, model={name})) for name in pair]
        try:
            both = meaning.common([*found[0], *found[1]])
            left, right = ev.pool(metric, both[:len(found[0])]), ev.pool(metric, both[len(found[0]):])
        except meaning.UnitError:
            left = right = None
            clash = True
        if left and right:
            a, b = left.value, right.value
            if a and b and a["decimal_value"] is not None and b["decimal_value"] is not None:
                resolved = (metric, a, b)
                refs = [_evidence_ref(o) for p in (left, right) for o in p.refs[:20]]
                verdict = variation.compare(left, right)
        ctx = {d: sorted(v) if len(v) > 1 else next(iter(v)) for d, v in context.items()}
        ctx.update(metric=metric, models=list(pair))
    else:
        ctx = {"models": list(pair) if pair else [], "metric": sorted({x for names in metrics for x in names})}
    if claim is not None:
        claim["context"] = ctx
        if not resolved:
            claim.update(status="review", reason="unit_mismatch" if clash else "comparison_needs_context")
        elif claim["reported"]["direction"] in ("better", "worse") and not ev.better(resolved[0]):
            claim.update(status="review", reason="direction_unknown", evidence=refs)
        else:
            metric, a, b = resolved
            va, vb = num(a["decimal_value"]), num(b["decimal_value"])
            lower_better = ev.better(metric) == "lower"
            kind = claim["reported"]["direction"]
            if kind in ("higher", "lower"):
                holds = va > vb if kind == "higher" else va < vb
            else:
                better = va < vb if lower_better else va > vb
                holds = better if kind == "better" else (va > vb if lower_better else va < vb)
            claim["evidence"] = refs
            claim["calculation"] = {"operation": "compare", "operands": [a["id"], b["id"]], "formula_version":
                                    FORMULA_VERSION, "expression": f"{pair[0]} {a['decimal_value']} vs {pair[1]} "
                                    f"{b['decimal_value']}" + (f" ({ev.better(metric)} is better)" if ev.better(metric) else "")}
            claim.update(status="derived" if holds else "contradicted",
                         reason="comparison_supported" if holds else "comparison_contradicted")
            if verdict and holds:
                claim["message"] = verdict.text
                if verdict.calculation:
                    claim["calculation"]["expression"] += f"; {verdict.calculation}"
                if not verdict.real:
                    claim.update(status="review", reason="within_variation")
        if _SIGNIFICANCE.search(unit.text) and not has_test and not (verdict and verdict.calculation):
            claim.update(status="review" if claim["status"] != "contradicted" else "contradicted",
                         reason="significance_without_test" if claim["status"] != "contradicted" else claim["reason"])
    for i, n in deltas:
        d = dict(claim_base, claim_id=_claim_id(unit, i, "delta"), type="difference",
                 anchor=_anchor(unit, n.start, n.end, files), context=ctx,
                 reported={"value": n.value, "text": n.text, "decimals": n.decimals,
                           "kind": "percentage_points" if n.pp else "relative_percent"})
        out.append(d)
        if unit.cited:
            d.update(status="review", reason="attributed_result")
            continue
        if not resolved:
            d.update(status="review", reason="unit_mismatch" if clash else "comparison_needs_context")
            continue
        metric, a, b = resolved
        va, vb = num(a["decimal_value"]), num(b["decimal_value"])
        d["evidence"] = refs
        unit_a = (a["unit"] or "").lower()
        if unit_a != (b["unit"] or "").lower():
            d.update(status="review", reason="unit_mismatch")
            continue
        if n.pp:
            scale = 100 if unit_a in ("fraction", "") else 1
            if unit_a not in ("fraction", "", "percent", "%"):
                d.update(status="review", reason="unit_mismatch")
                continue
            got = abs(va - vb) * scale
            expr = f"|{a['decimal_value']} − {b['decimal_value']}|{' × 100' if scale == 100 else ''}"
            op = "absolute_difference_pp"
        else:
            if vb <= 0:
                d.update(status="review", reason="nonpositive_baseline")
                continue
            got = abs(va - vb) / vb * 100
            expr = f"|{a['decimal_value']} − {b['decimal_value']}| / {b['decimal_value']} × 100"
            op = "relative_change_percent"
        shown = show(got, n.decimals)
        d["calculation"] = {"operation": op, "operands": [a["id"], b["id"]], "order": list(pair),
                            "formula_version": FORMULA_VERSION, "expression": f"{expr} = {got.normalize():f}",
                            "rounding": f"ROUND_HALF_UP to {n.decimals} decimal(s)", "result": f"{shown:f}"}
        ok = shown == abs(num(n.value))
        d.update(status="derived" if ok else ("review" if n.approx else "contradicted"),
                 reason="calculation_matches" if ok else ("approximate_without_tolerance" if n.approx
                                                          else "calculation_mismatch"))
    return out
