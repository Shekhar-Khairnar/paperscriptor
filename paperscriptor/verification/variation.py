"""Is a difference between two models larger than the variation between repeated runs?

Results that differ only in their seed, fold or run are repeats of one experiment. Two models are compared over their
repeats with a t-test: paired when both were run with the same seeds or folds, Welch's otherwise. When the results
give only a mean and its spread, a difference smaller than the spread is pointed out, because a test needs the number
of runs. Folds share training data, so for them the real uncertainty is larger than the interval says."""

import json
import math
import re
from dataclasses import dataclass, field
from decimal import Decimal
from statistics import median

from ..evidence.mapping import INAPPLICABLE, UNKNOWN

REPEATS = ("seed", "fold", "run")
LEVEL = 0.05
MANY = 40         # more runs than this are no advice
_SPREAD_WORDS = r"std|sd|stdev|std_?dev|standard_deviation"
_IS_SPREAD = re.compile(rf"^(?:{_SPREAD_WORDS})$", re.I)
SPREAD_NAME = re.compile(rf"^(?:(?P<a>.+?)[_ \-](?:{_SPREAD_WORDS})|(?:{_SPREAD_WORDS})[_ \-](?P<b>.+))$", re.I)


def spread_of(name: str) -> str | None:
    """The metric whose spread a column holds: "f1_std" and "std_f1" give "f1"."""
    m = SPREAD_NAME.match(name.strip())
    return (m.group("a") or m.group("b")) if m else None


# --------------------------------------------------------------------------- #
# The t distribution
# --------------------------------------------------------------------------- #
def _beta(a: float, b: float, x: float) -> float:
    """The regularized incomplete beta function, by its continued fraction (Lentz's method)."""
    if x <= 0 or x >= 1:
        return 0.0 if x <= 0 else 1.0
    if x > (a + 1) / (a + b + 2):
        return 1.0 - _beta(b, a, 1 - x)
    front = math.exp(math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b) + a * math.log(x) + b * math.log(1 - x)) / a
    tiny, c, d = 1e-300, 1.0, 1 - (a + b) * x / (a + 1)
    d = 1 / (d or tiny)
    f = d
    for m in range(1, 300):
        for num in (m * (b - m) * x / ((a + 2 * m - 1) * (a + 2 * m)),
                    -(a + m) * (a + b + m) * x / ((a + 2 * m) * (a + 2 * m + 1))):
            d, c = 1 / ((1 + num * d) or tiny), (1 + num / c) or tiny
            f *= c * d
        if abs(c * d - 1) < 1e-12:
            break
    return front * f


def p_value(t: float, df: float) -> float:
    """Two-sided."""
    return _beta(df / 2, 0.5, df / (df + t * t))


def critical(df: float) -> float:
    """The t whose two-sided p-value is LEVEL."""
    low, high = 0.0, 1e4
    for _ in range(200):
        mid = (low + high) / 2
        low, high = (mid, high) if p_value(mid, df) > LEVEL else (low, mid)
    return high


# --------------------------------------------------------------------------- #
# Repeated runs in the evidence
# --------------------------------------------------------------------------- #
@dataclass
class Pool:
    """What the evidence has for one model and measure."""
    one: dict | None = None                          # its single result: a mean, or the only run
    runs: list[dict] = field(default_factory=list)   # its repeated runs
    spread: float | None = None

    @property
    def value(self) -> dict | None:
        """The one result, or the mean of the runs as a result of its own."""
        return self.one or (dict(self.runs[0], decimal_value=str(mean(self.runs))) if self.runs else None)

    @property
    def refs(self) -> list[dict]:
        return ([self.one] if self.one else []) + self.runs


def mean(runs: list[dict]) -> Decimal:
    values = [Decimal(str(o["decimal_value"])) for o in runs]
    finest = min(int(v.as_tuple().exponent) for v in values)
    return (sum(values, Decimal(0)) / len(values)).quantize(Decimal(1).scaleb(min(finest, 0) - 2)).normalize()


def middle(runs: list[dict]) -> Decimal:
    return median(Decimal(str(o["decimal_value"])) for o in runs)


def _has(o: dict, d: str) -> bool:
    return o["dims"].get(d) not in (None, "", UNKNOWN, INAPPLICABLE)


def pool(found: list[dict]) -> Pool | None:
    """The results that fit one context as one result, its repeats, or both. None when they are different things."""
    out, singles, runs = Pool(), [], []
    for o in found:
        if _IS_SPREAD.match(str(o["dims"].get("aggregation", ""))):
            out.spread = float(o["decimal_value"]) if o["decimal_value"] is not None else None
        elif any(_has(o, d) for d in REPEATS):
            runs.append(o)
        else:
            singles.append(o)
    if len(singles) > 1:
        return None
    out.one = singles[0] if singles else None
    if out.one and out.one.get("spread") is not None:       # "0.82 ± 0.01" in a table of the paper
        out.spread = float(out.one["spread"])
    if len(runs) == 1 and not singles:
        out.one = runs[0]
    elif len(runs) > 1:
        kinds = {json.dumps([o.get("source_id"), o["unit"], {k: v for k, v in o["dims"].items() if k not in REPEATS}], sort_keys=True)
                 for o in runs}
        if len(kinds) > 1 or len({_run_id(o, REPEATS) for o in runs}) < len(runs) or any(o["decimal_value"] is None for o in runs):
            return None
        out.runs = runs
    return out if out.one or out.runs else None


def _run_id(o: dict, dims) -> tuple:
    return tuple(o["dims"].get(d) for d in dims)


def repeats_word(runs: list[dict]) -> str:
    """"5 seeds", "10 folds", "6 runs"."""
    varying = [d for d in REPEATS if len({o["dims"].get(d) for o in runs}) > 1]
    return f"{len(runs)} {varying[0] if len(varying) == 1 else 'run'}s"


# --------------------------------------------------------------------------- #
# The comparison
# --------------------------------------------------------------------------- #
@dataclass
class Verdict:
    real: bool
    text: str
    calculation: str = ""


def _plain(x: float) -> str:
    """Three significant digits, without an exponent."""
    if not x:
        return "0"
    text = f"{x:.{max(0, 2 - math.floor(math.log10(abs(x))))}f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


def compare(a: Pool, b: Pool) -> Verdict | None:
    """Whether a and b really differ. None when the evidence can't tell: one run each and no spread."""
    if len(a.runs) >= 2 and len(b.runs) >= 2:
        return _test(a.runs, b.runs)
    if a.spread is None or b.spread is None or not a.value or not b.value:
        return None
    diff = abs(float(a.value["decimal_value"]) - float(b.value["decimal_value"]))
    return within_spread(diff, a.spread, b.spread)


def within_spread(diff: float, a: float, b: float) -> Verdict | None:
    """Without the number of runs, only a difference below the spread says something."""
    if diff >= max(a, b):
        return None
    return Verdict(False, f"The difference ({_plain(diff)}) is smaller than the spread between runs ({_plain(max(a, b))}), so it can be "
                          "chance. Say that the two are close, or test it over the single runs.")


def _enough(variance: float, diff: float) -> int | None:
    """Runs per model that show a difference of this size in 4 of 5 studies (5% level). variance: of one run's difference."""
    if not diff or variance <= 0:
        return None
    n = 2
    while n <= MANY and n * diff * diff < variance * (critical(n - 1.0) + 0.84) ** 2:
        n += 1
    return n if n <= MANY else None


def _test(a: list[dict], b: list[dict]) -> Verdict:
    paired = None
    for dims in (("seed", "fold"), REPEATS):
        left = {_run_id(o, dims): float(o["decimal_value"]) for o in a}
        right = {_run_id(o, dims): float(o["decimal_value"]) for o in b}
        if len(left) == len(a) and len(right) == len(b) and set(left) == set(right) and any(any(k) for k in left):
            paired = [left[k] - right[k] for k in left]
            break
    if paired:
        n, diff = len(paired), sum(paired) / len(paired)
        error = math.sqrt(sum((d - diff) ** 2 for d in paired) / (n - 1) / n)
        df, name, each = float(n - 1), "paired t-test", n * error * error
    else:
        xs, ys = ([float(o["decimal_value"]) for o in runs] for runs in (a, b))
        ma, mb = sum(xs) / len(xs), sum(ys) / len(ys)
        va, vb = sum((x - ma) ** 2 for x in xs) / (len(xs) - 1) / len(xs), sum((y - mb) ** 2 for y in ys) / (len(ys) - 1) / len(ys)
        diff, error, name = ma - mb, math.sqrt(va + vb), "Welch's t-test"
        each = va * len(xs) + vb * len(ys)
        df = (va + vb) ** 2 / ((va ** 2 / (len(xs) - 1)) + (vb ** 2 / (len(ys) - 1))) if va + vb else 1.0
    count = repeats_word(a) if len(a) == len(b) else f"{repeats_word(a)} and {repeats_word(b)}"
    if error < 1e-12 * max(1.0, abs(diff)):        # every pair of runs differs by the same amount
        p, low, high = (0.0 if diff else 1.0), diff, diff
    else:
        p, half = p_value(diff / error, df), critical(df) * error
        low, high = diff - half, diff + half
    if diff < 0:
        low, high = -high, -low
    shown = "p < 0.001" if p < 0.001 else f"p = {p:.3f}" if p < 0.1 else f"p = {p:.2f}"
    calculation = f"mean difference {_plain(abs(diff))} over {count}, 95% interval {_plain(low)} to {_plain(high)} ({name}, {shown})"
    if p < LEVEL:
        return Verdict(True, f"Your results support this comparison: {calculation}.", calculation)
    most, enough = max(len(a), len(b)), _enough(each, diff)
    folds = all(_has(o, "fold") and not _has(o, "seed") for o in [*a, *b])
    more = "." if folds else f", or add runs: about {enough} for each model would show a difference of this size." if enough and enough > most else \
        ", or add runs." if enough else f". A difference this small would need more than {MANY} runs for each model."
    return Verdict(False, f"The runs don't settle this: {calculation}. An interval that includes 0 can mean no difference. "
                          f"Say that the two are close{more}", calculation)
