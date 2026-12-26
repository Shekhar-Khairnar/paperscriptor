"""What a measure's numbers mean: their unit, and whether a high or a low value is better.

Results are compared, averaged and ranked only in one unit: 0.92 (fraction) and 80 (percent) are 92% and 80%. Units
that can't be converted into each other are refused, never guessed. Which way is better comes from the author when they
said so (kept in evidence/measures.json), else from the words in the measure's name; for a name that says nothing
clear there is no answer, and then nothing is called the best."""

import json
import os
import re
from decimal import Decimal

from .. import journal

FILE = "measures.json"
BETTER = ("higher", "lower", "")          # "": the author says that neither is better

_UNITS: dict[str, tuple[str, str]] = {}   # unit -> (what it measures, its size)
for _what, _sizes in {
    "share": {"fraction": "1", "ratio": "1", "coefficient": "1", "proportion": "1", "percent": "0.01", "%": "0.01", "pct": "0.01", "percentage": "0.01"},
    "time": {"ns": "1e-9", "us": "1e-6", "µs": "1e-6", "ms": "0.001", "millisecond": "0.001", "milliseconds": "0.001", "s": "1", "sec": "1",
             "secs": "1", "second": "1", "seconds": "1", "min": "60", "mins": "60", "minute": "60", "minutes": "60", "h": "3600", "hr": "3600",
             "hrs": "3600", "hour": "3600", "hours": "3600", "day": "86400", "days": "86400"},
    "bytes": {"byte": "1", "bytes": "1", "kb": "1e3", "mb": "1e6", "gb": "1e9", "tb": "1e12", "kib": "1024", "mib": "1048576", "gib": "1073741824"},
}.items():
    _UNITS |= {u: (_what, size) for u, size in _sizes.items()}

_LOWER = set("error errors err loss losses mae rmse nrmse mse mape smape wer cer ter eer perplexity ppl nll latency runtime duration delay time fid kid lpips "
             "brier ece hausdorff hd95 assd regret fpr fnr cost".split())
_HIGHER = set("f1 fscore accuracy acc precision recall sensitivity specificity auc auroc auprc ap map bleu rouge meteor chrf bertscore ndcg dcg mrr hit "
              "hits iou miou jaccard dice r2 psnr ssim kappa mcc throughput fps em tpr tnr ppv npv success correlation rho spearman pearson kendall "
              "reward win".split())
_TURNS = set("drop gap decrease increase reduction degradation difference diff delta change improvement gain correction detection variance std".split())


class UnitError(ValueError):
    """Results whose units can't be brought together; the message names the units."""


def _kind(unit: str) -> tuple[str, Decimal]:
    kind, size = _UNITS.get(unit, (unit, "1"))
    return kind, Decimal(size)


def plain(unit: str | None) -> str | None:
    """"%", "pct" and "Percentage" are all percent; every other unit stays as the file has it."""
    return "percent" if _kind((unit or "").strip().lower()) == ("share", Decimal("0.01")) else unit


def is_fraction(unit: str, values) -> bool:
    """Can these values be shown in percent by multiplying them by 100? Without a unit, only when none is above 1."""
    return _kind(unit) == ("share", 1) or not unit and all(abs(v) <= 1 for v in values)


def _unit(o: dict) -> str:
    unit = (o["unit"] or "").strip().lower()
    return "" if unit == "count" else unit


def convert(value, unit: str, to: str) -> str:
    """A value in another unit of the same kind, exactly."""
    (a, size), (b, target) = _kind(unit.strip().lower()), _kind(to.strip().lower())
    if a != b:
        raise UnitError(f"{unit or 'no unit'} and {to or 'no unit'}")
    return format((Decimal(str(value)) * size / target).normalize(), "f")


def common(found: list[dict]) -> list[dict]:
    """Results of one measure, all in one unit. A converted result keeps the one it comes from as "original"."""
    if len({o["unit"] for o in found}) < 2:
        return found
    full = [o for o in found if o["decimal_value"] is not None]
    units = list(dict.fromkeys(_unit(o) for o in full))
    kinds = {_kind(u)[0] for u in units if u}
    bare = [abs(Decimal(str(o["decimal_value"]))) for o in full if not _unit(o)]
    # a value without a unit beside fractions is one too when it can be; beside a percent nobody can tell 0.9 from 0.9%
    if len(kinds) > 1 or bare and kinds and not (all(_kind(u) == ("share", 1) for u in units if u) and max(bare) <= 1):
        raise UnitError(" and ".join(u or "no unit" for u in units[:4]))
    named = [u for u in units if u]
    to = "" if not named else named[0] if kinds != {"share"} else "percent" if all(_kind(u)[1] != 1 for u in named) else "fraction"
    out = []
    for o in found:
        value = o["decimal_value"]
        same = value is None or _kind(_unit(o) or to) == _kind(to)
        out.append({**o, "unit": to, "decimal_value": value if same else convert(value, _unit(o), to), "original": o.get("original", o)})
    return out


def tidy(observations: list[dict]) -> list[dict]:
    """common() for each measure; one whose units don't go together stays as it is."""
    by: dict[str, list[dict]] = {}
    for o in observations:
        by.setdefault(o["metric"], []).append(o)
    out: list[dict] = []
    for found in by.values():
        try:
            out += common(found)
        except UnitError:
            out += found
    return out


def spread(o: dict, one: dict) -> float:
    """The spread that stands in o, in the unit of the result it belongs to."""
    return float(convert(o["decimal_value"], o["unit"] or one.get("original", one)["unit"] or "", one["unit"] or ""))


# --------------------------------------------------------------------------- #
# Which way is better
# --------------------------------------------------------------------------- #
def direction(metric: str) -> str:
    """"higher", "lower", or "" when the name doesn't settle it ("accuracy_drop", "score")."""
    words = re.split(r"[^a-z0-9²]+", re.sub(r"(?<=[a-z])(?=[A-Z][a-z])", "_", metric).lower().replace("r²", "r2"))
    words += [w.rstrip("0123456789") for w in words]
    if set(words) & _TURNS:
        return ""
    low = bool(set(words) & _LOWER)
    high = bool(set(words) & _HIGHER) or words[0] == "r" or "exact match" in " ".join(words) or "f 1" in " ".join(words)
    return "" if low == high else "lower" if low else "higher"


def better(metric: str, observations: list[dict]) -> str:
    """The author's word on a measure, which its results carry, else what its name says."""
    for o in observations:
        if o["metric"] == metric and "better" in o:
            return o["better"]
    return direction(metric)


def own(folder: str) -> dict[str, str]:
    """{measure: what the author said is better} of a project's evidence folder."""
    try:
        with open(os.path.join(folder, FILE), encoding="utf-8") as f:
            return {str(m): b for m, b in json.load(f).items() if b in BETTER}
    except (OSError, ValueError, AttributeError):
        return {}


def say(folder: str, metric: str, value: str | None) -> None:
    """Keep the author's word on a measure; None goes back to what its name says."""
    keep(folder, {**{m: b for m, b in own(folder).items() if m != metric}, **({} if value is None else {metric: value})})


def keep(folder: str, said: dict[str, str]) -> None:
    path = os.path.join(folder, FILE)
    with open(path + ".part", "w", encoding="utf-8") as f:
        json.dump(said, f, indent=1, ensure_ascii=False)
    journal.patiently(os.replace, path + ".part", path)
