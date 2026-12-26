"""Figures drawn from the project's results.

A figure is a small JSON file beside its picture (figures/accuracy.figure.json draws figures/accuracy.pdf). It names
what to show, never the numbers: those come from the results at every compile, so a rerun updates the figure. The
picture is a vector PDF made with Vega-Lite, at the size it has on the page, in the fonts PaperScriptor ships.

    {"chart": "bar", "measure": "f1", "x": "model", "color": "dataset", "where": {"split": "test"}}

chart: bar, dot, line, strip (every run) or heatmap. Repeated runs are shown as their mean with a 95% interval. When
several results fit one mark and they aren't repeats, the figure is refused and says what tells them apart."""

import json
import math
import os
import re
from dataclasses import dataclass, field
from typing import Any

from .evidence import measures as meaning
from .evidence.mapping import INAPPLICABLE, UNKNOWN
from .verification import variation

FONTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fonts")
CHARTS = ("bar", "dot", "line", "strip", "heatmap")
STYLES = ("clean", "journal", "mono")
SIZES = {"column": 3.25, "text": 5.5, "full": 6.875}     # inches
# Eight hues in an order that stays apart for color-blind readers; the order is part of that.
COLORS = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"]
GREYS = ["#4a4a4a", "#9a9a9a", "#d0d0d0", "#737373"]
QUIET = "#a3a3a3"
BLUES = ["#e6f1fe", "#9dc8f7", "#519ced", "#2370cd", "#0e3d7e"]
ACRONYMS = {"f1": "F1", "auc": "AUC", "auroc": "AUROC", "mae": "MAE", "mse": "MSE", "rmse": "RMSE", "bleu": "BLEU", "rouge": "ROUGE",
            "iou": "IoU", "miou": "mIoU", "map": "mAP", "ndcg": "nDCG", "mrr": "MRR", "wer": "WER", "cer": "CER", "ppl": "PPL",
            "em": "EM", "acc": "accuracy", "r2": "R²", "ms": "(ms)", "tpr": "TPR", "fpr": "FPR"}
KEYS = {"chart", "measure", "x", "color", "where", "order", "names", "highlight", "percent", "decimals", "style", "colors", "width",
        "height", "labels", "results", "vega"}


class SpecError(ValueError):
    """A figure or table that can't be made; the message says what to change."""


@dataclass
class Row:
    """One mark or cell: a result, or the mean of its repeated runs."""
    at: dict                 # {dimension: value}, with "measure"
    value: float
    low: float | None = None
    high: float | None = None
    values: list[float] = field(default_factory=list)
    spread: float | None = None
    unit: str = ""
    pool: variation.Pool | None = None


def pretty(name: str, names: dict | None = None) -> str:
    """"macro_f1" -> "Macro F1". names: the author's own labels."""
    if names and name in names:
        return str(names[name])
    if not re.fullmatch(r"[a-z0-9_@.\- ]+", name):
        return name
    words = [ACRONYMS.get(w, w) for w in re.split(r"[_ ]+", name)]
    text = " ".join(words)
    return text[:1].upper() + text[1:] if words[0] not in ("mIoU", "nDCG", "mAP") else text


def as_list(value) -> list[str]:
    return [str(v) for v in value] if isinstance(value, list) else [] if value in (None, "") else [str(value)]


def values_of(observations: list[dict], dim: str) -> list[str]:
    """The values of a dimension in the order of the results file."""
    return list(dict.fromkeys(str(o["dims"][dim]) for o in observations if o["dims"].get(dim) not in (None, "", UNKNOWN, INAPPLICABLE)))


def measures_of(observations: list[dict]) -> list[str]:
    """The measures that can be shown (the spread of another measure is not one)."""
    names = list(dict.fromkeys(o["metric"] for o in observations))
    return [n for n in names if variation.spread_of(n) not in names]


def gather(observations: list[dict], measures: list[str], dims: list[str], where: dict) -> list[Row]:
    """One row for each measure and combination of dims, in the order of the results file. The values of a measure are all
    in one unit."""
    have = measures_of(observations)
    for m in measures:
        if m not in have:
            raise SpecError(f"The results have no measure \"{m}\". They have: {', '.join(have) or 'none'}.")
    known = sorted({d for o in observations for d in o["dims"] if d != "metric"})
    for d in [*dims, *where]:
        if d not in known:
            raise SpecError(f"The results have no column \"{d}\". They have: {', '.join(known)}.")
    wanted = {d: set(as_list(v)) for d, v in where.items()}
    for d, vs in wanted.items():
        if missing := vs - set(values_of(observations, d)):
            raise SpecError(f"No result has {d} \"{sorted(missing)[0]}\". The results have: {', '.join(values_of(observations, d)[:12])}.")
    groups: dict[tuple, list[dict]] = {}
    for o in observations:
        if o["metric"] in measures and all(str(o["dims"].get(d)) in vs for d, vs in wanted.items()) and \
                all(o["dims"].get(d) not in (None, "", UNKNOWN, INAPPLICABLE) for d in dims):
            groups.setdefault((o["metric"], *(str(o["dims"][d]) for d in dims)), []).append(o)
    if not groups:
        raise SpecError("No result fits. Check the measure and \"where\".")
    for m in measures:
        mine = [(key, o) for key, found in groups.items() if key[0] == m for o in found]
        try:
            same_unit = meaning.common([o for _, o in mine])
        except meaning.UnitError as e:
            raise SpecError(f"The values of {m} are in different units ({e}), so they can't be compared. Give them one unit in the results file, "
                            "or choose the ones that belong together with \"where\".")
        for key in {key for key, _ in mine}:
            groups[key] = [o for (k, _), o in zip(mine, same_unit) if k == key]
    out = []
    for key, found in groups.items():
        pool = variation.pool(found) if len(found) > 1 else variation.Pool(one=found[0])
        name = ", ".join(key[1:]) or key[0]
        if pool is None:
            differ = [d for d in known if len({str(o["dims"].get(d)) for o in found}) > 1 and d not in variation.REPEATS]
            raise SpecError(f"{len(found)} results fit {name}. " + (f"They differ in {', '.join(differ)}: add it to \"where\"." if differ else
                                                                  "Some rows of the results file say the same thing twice."))
        value = pool.value
        if value is None or value["decimal_value"] is None:
            continue           # an empty cell of the results file: no mark
        if pool.spread is None and pool.one:
            same = [o for o in observations if variation.spread_of(o["metric"]) == key[0] and o["decimal_value"] is not None and
                    {**o["dims"], "metric": ""} == {**pool.one["dims"], "metric": ""}]
            try:
                pool.spread = meaning.spread(same[0], pool.one) if len(same) == 1 else None
            except meaning.UnitError as e:
                raise SpecError(f"The spread of {name} is in another unit than its value ({e}). Correct the unit in the results file.")
        row = Row(dict(zip(dims, key[1:]), measure=key[0]), float(value["decimal_value"]), spread=pool.spread, unit=(value["unit"] or "").strip().lower(), pool=pool)
        row.values = [float(o["decimal_value"]) for o in pool.runs]
        if len(row.values) > 1:
            avg, n = sum(row.values) / len(row.values), len(row.values)
            sd = math.sqrt(sum((v - avg) ** 2 for v in row.values) / (n - 1))
            half = variation.critical(n - 1) * sd / math.sqrt(n)
            row.low, row.high, row.spread = row.value - half, row.value + half, sd
        elif row.spread is not None:
            row.low, row.high = row.value - row.spread, row.value + row.spread
        out.append(row)
    return out


def note_on(rows: list[Row]) -> str:
    """What the error bars are, for the caption."""
    runs = sorted({len(r.values) for r in rows if len(r.values) > 1})
    if runs:
        kinds = {variation.repeats_word(r.pool.runs).split()[-1] for r in rows if r.pool and len(r.values) > 1}
        count = str(runs[0]) if len(runs) == 1 else f"{runs[0]} to {runs[-1]}"
        return f"Error bars are 95\\% confidence intervals of the mean over {count} {kinds.pop() if len(kinds) == 1 else 'runs'}."
    return "Error bars are one standard deviation." if any(r.spread is not None for r in rows) else ""


def scale_of(rows: list[Row], measure: str, percent) -> int:
    """100 when a fraction is shown in percent. "percent": true changes nothing for values that are in percent already, or
    in ms."""
    found = [r for r in rows if r.at["measure"] == measure]
    units = {r.unit for r in found}
    if percent is None:
        return 100 if units == {"fraction"} else 1
    return 100 if percent is True and found and all(meaning.is_fraction(u, [r.value for r in found]) for u in units) else 1


def unit_of(rows: list[Row], measure: str, scale: int) -> str:
    if scale == 100:
        return "%"
    units = {r.unit for r in rows if r.at["measure"] == measure}
    unit = units.pop() if len(units) == 1 else ""
    return "%" if meaning.plain(unit) == "percent" else "" if unit in ("fraction", "coefficient", "count", "ratio", "proportion") else unit


def _decimals(values: list[float], scale: int) -> int:
    top = max((abs(v) for v in values), default=1)
    return 1 if scale == 100 or 10 <= top < 1000 else 0 if top >= 1000 else 3 if top < 1 else 2


def checked(spec: Any, keys: set[str]) -> dict:
    if not isinstance(spec, dict):
        raise SpecError("The file must hold one JSON object.")
    if unknown := set(spec) - keys:
        raise SpecError(f"Unknown setting \"{sorted(unknown)[0]}\". Use: {', '.join(sorted(keys))}.")
    for name, kind in (("where", dict), ("names", dict), ("order", list), ("vega", dict), ("colors", list)):
        if name in spec and not isinstance(spec[name], kind):
            raise SpecError(f"\"{name}\" must be {'an object' if kind is dict else 'a list'}.")
    return spec


def _style(style: str) -> dict:
    font = "TeX Gyre Termes" if style == "journal" else "TeX Gyre Heros"
    ink, soft, line = ("#111111", "#333333", "#e3e3e3")
    axis = {"labelFont": font, "titleFont": font, "labelFontSize": 7.5, "titleFontSize": 8, "titleFontWeight": "normal", "labelColor": soft,
            "titleColor": ink, "gridColor": line, "gridWidth": 0.5, "tickColor": soft, "tickWidth": 0.5, "tickSize": 3, "domainColor": soft,
            "domainWidth": 0.5, "labelLimit": 150, "titlePadding": 6}
    frame = style == "journal"
    return {"font": font, "background": "white", "padding": 2, "view": {"stroke": None}, "axis": axis,
            "axisQuantitative": {"grid": not frame, "domain": frame, "ticks": frame},
            "axisNominal": {"grid": False, "ticks": False, "domain": True, "labelPadding": 5},
            "header": {"labelFont": font, "labelFontSize": 8, "labelColor": ink, "titleFont": font, "title": None},
            "legend": {"labelFont": font, "titleFont": font, "labelFontSize": 7.5, "title": None, "orient": "top", "symbolSize": 45,
                       "labelColor": soft, "padding": 0, "offset": 6, "columnPadding": 10, "labelLimit": 160},
            "text": {"font": font, "fontSize": 7, "color": ink}}


def vega_spec(spec: dict, observations: list[dict]) -> tuple[dict, str]:
    """(the Vega-Lite chart with its data, what to say about it in the caption)."""
    spec = checked(spec, KEYS)
    chart, style = spec.get("chart", "bar"), spec.get("style", "clean")
    if chart not in CHARTS:
        raise SpecError(f"Unknown chart \"{chart}\". Use: {', '.join(CHARTS)}.")
    if style not in STYLES:
        raise SpecError(f"Unknown style \"{style}\". Use: {', '.join(STYLES)}.")
    measures = as_list(spec.get("measure"))
    if not measures:
        raise SpecError(f"Choose a measure: {', '.join(measures_of(observations)) or 'the results have none'}.")
    x, color, names = str(spec.get("x") or "model"), str(spec.get("color") or ""), spec.get("names") or {}
    if chart == "heatmap" and (not color or color == x):
        raise SpecError("A heatmap needs two different columns: \"x\" and \"color\".")
    color = "" if color == x else color
    rows = gather(observations, measures, [x] + ([color] if color else []), spec.get("where") or {})
    if chart == "strip" and not any(len(r.values) > 1 for r in rows):
        raise SpecError("A strip chart shows single runs, and these results have one row each. Use dot or bar.")
    scales = {m: scale_of(rows, m, spec.get("percent")) for m in measures}

    best = {m: meaning.better(m, observations) for m in measures}

    def put(r: Row, v: float | None) -> float | None:
        return None if v is None else round(v * scales[r.at["measure"]], 6)
    places = {m: spec["decimals"] if isinstance(spec.get("decimals"), int) else
              _decimals([put(r, r.value) or 0 for r in rows if r.at["measure"] == m], scales[m]) for m in measures}

    def title(m: str) -> str:
        unit = unit_of(rows, m, scales[m])
        text = pretty(m, names) + (f" ({unit})" if unit and unit not in pretty(m, names) else "")
        return text + (", lower is better" if best[m] == "lower" and chart != "line" else "")
    data = [{"x": float(r.at[x]) if chart == "line" else pretty(r.at[x], names), "color": pretty(r.at.get(color, ""), names) if color else "",
             "key": r.at[x], "measure": title(r.at["measure"]), "value": put(r, r.value), "low": put(r, r.low), "high": put(r, r.high),
             "end": max(put(r, r.high) or -math.inf, put(r, r.value) or 0), "label": f"{put(r, r.value):.{places[r.at['measure']]}f}"}
            for r in rows if chart != "line" or _number(r.at[x], x)]
    order = [pretty(v, names) for v in spec.get("order") or []]
    if not order and chart in ("bar", "dot", "strip") and not color and len(measures) == 1 and best[measures[0]]:
        order = [d["x"] for d in sorted(data, key=lambda d: d["value"], reverse=best[measures[0]] == "higher")]
    order += [n for n in (pretty(v, names) for v in values_of(observations, x)) if n not in order and any(d["x"] == n for d in data)]
    series = [n for n in dict.fromkeys(pretty(v, names) for v in values_of(observations, color)) if any(d["color"] == n for d in data)] if color else []
    palette = [str(c) for c in spec.get("colors") or (GREYS if style == "mono" else COLORS)]
    if len(series) > len(palette) and chart != "heatmap":
        raise SpecError(f"{len(series)} series are too many to tell apart. Show at most {len(palette)}, with \"where\".")
    first = pretty(str(spec.get("highlight") or ""), names)
    paint: dict = {"value": palette[0]}
    if first and first in series:
        others = [QUIET, "#c9c9c9", "#7d7d7d", "#dedede", "#696969", "#b5b5b5", "#8f8f8f"]
        rest = iter(others)
        paint = {"field": "color", "type": "nominal", "scale": {"domain": series, "range": [palette[0] if s == first else next(rest) for s in series]}}
    elif series:
        paint = {"field": "color", "type": "nominal", "scale": {"domain": series, "range": palette[:len(series)]}}
    elif first and any(d["x"] == first for d in data):
        paint = {"condition": {"test": f"datum.x === {json.dumps(first)}", "value": palette[0]}, "value": QUIET}

    width = spec.get("width", "column")
    inches = SIZES.get(width) if isinstance(width, str) else width
    if not isinstance(inches, (int, float)) or not 1 <= inches <= 10:
        raise SpecError(f"\"width\" is {', '.join(SIZES)} or a number of inches.")
    marks = max(1, len(order)) * max(1, len(series) if chart in ("bar", "dot", "strip") else 1)
    tall = min(4.5, 0.55 + 0.17 * marks + 0.12 * len(order)) if chart in ("bar", "dot", "strip") else 0.24 * max(3, len(series)) + 0.6 \
        if chart == "heatmap" else inches * 0.62
    height = spec.get("height") or round(tall + (0.2 if series and chart != "heatmap" else 0), 2)
    if not isinstance(height, (int, float)) or not 0.5 <= height <= 9:
        raise SpecError("\"height\" is a number of inches, up to 9.")
    labels = spec.get("labels", len(data) / len(measures) <= 12 and chart in ("bar", "dot"))
    reach = None
    if chart in ("bar", "dot", "strip") and len(measures) == 1:      # room for the labels at the right end
        low = min([d["low"] if d["low"] is not None else d["value"] for d in data] + [put(r, v) or 0 for r in rows for v in r.values])
        high = max([d["end"] for d in data] + [put(r, v) or 0 for r in rows for v in r.values])
        span = (high - min(low, 0) if chart == "bar" else high - low) or abs(high) or 1
        reach = [min(low, 0) if chart == "bar" else low - 0.06 * span, high + (0.16 if labels else 0.04) * span]
    unit: dict[str, Any] = {"layer": _marks(chart, title(measures[0]) if len(measures) == 1 else None, pretty(x, names), paint, order,
                                            series, bool(labels), any(d["low"] is not None for d in data), reach)}
    points = [{**{k: v for k, v in d.items() if k in ("x", "color", "measure", "key")}, "value": put(r, v)}
              for r, d in zip([r for r in rows if chart != "line" or _number(r.at[x], x)], data) for v in r.values] if chart == "strip" else []
    if points:
        unit["layer"].insert(0, {"data": {"values": points}, "mark": {"type": "circle", "size": 14, "opacity": 0.45, "clip": False},
                                 "encoding": {**_place(order, series, title(measures[0]) if len(measures) == 1 else None, reach=reach), "color": paint}})
    full: dict[str, Any] = {"$schema": "https://vega.github.io/schema/vega-lite/v5.json", "data": {"values": data}, "config": _style(style)}
    if len(measures) == 1:
        full |= {**unit, "width": inches * 72, "height": height * 72, "autosize": {"type": "fit", "contains": "padding"}}
    else:           # one small chart for each measure: two scales never share an axis
        names_wide = 34 if chart == "line" else min(150, 3.7 * max(len(n) for n in (series if chart == "heatmap" else order))) + 12
        each = (inches * 72 - 12 * (len(measures) - 1) - names_wide - 8) / len(measures)
        full |= {"facet": {"column": {"field": "measure", "type": "nominal", "sort": [title(m) for m in measures], "title": None}},
                 "spacing": 12, "resolve": {"scale": {"y" if chart in ("line", "heatmap") else "x": "independent"}},
                 "spec": {**unit, "width": max(40, each), "height": height * 72 - 40}}
    if extra := spec.get("vega"):
        if re.search(r'"(?:url|href)"\s*:', json.dumps(extra)):
            raise SpecError("\"vega\" can't load anything from an address.")
        full = _merged(full, extra)
    from .tables import escape
    return full, note_on(rows) if chart != "heatmap" else f"Each cell shows {' and '.join(escape(title(m)) for m in measures)}."


def _number(text: str, name: str) -> bool:
    try:
        float(text)
    except ValueError:
        raise SpecError(f"A line chart needs numbers on its x axis, and {name} has \"{text}\".")
    return True


def _merged(a: dict, b: dict) -> dict:
    return {**a, **{k: _merged(a[k], v) if isinstance(v, dict) and isinstance(a.get(k), dict) else v for k, v in b.items()}}


def _place(order: list[str], series: list[str], title: str | None, zero: bool = False, reach: list[float] | None = None) -> dict:
    """Rows of names with the values along the page: long names stay readable."""
    out = {"y": {"field": "x", "type": "nominal", "sort": order, "title": None, "scale": {"paddingInner": 0.28 if series else 0.4, "paddingOuter": 0.15}},
           "x": {"field": "value", "type": "quantitative", "title": title, "axis": {"tickCount": 5},
                 "scale": {"zero": zero, "nice": not reach, **({"domain": reach} if reach else {})}}}
    if series:
        out["yOffset"] = {"field": "color", "type": "nominal", "sort": series, "scale": {"paddingInner": 0.12}}
    return out


def _marks(chart: str, title: str | None, x_title: str, paint: dict, order: list[str], series: list[str], labels: bool, spread: bool,
           reach: list[float] | None) -> list[dict]:
    if chart == "line":
        base: dict[str, Any] = {"x": {"field": "x", "type": "quantitative", "title": x_title, "scale": {"nice": False}, "axis": {"tickCount": 6, "grid": False}},
                "y": {"field": "value", "type": "quantitative", "title": title, "scale": {"zero": False, "nice": True}, "axis": {"tickCount": 5}},
                "color": paint}
        if "field" in paint:        # the legend shows the line, not the pale band
            base["color"] = {**paint, "legend": {"symbolType": "stroke", "symbolOpacity": 1, "symbolStrokeWidth": 2}}
        band = {"mark": {"type": "area", "opacity": 0.16}, "encoding": {**base, "y": {**base["y"], "field": "low"}, "y2": {"field": "high"}}}
        return ([band] if spread else []) + [
            {"mark": {"type": "line", "strokeWidth": 1.5, "strokeCap": "round", "strokeJoin": "round"}, "encoding": base}]
    if chart == "heatmap":
        cell: dict[str, Any] = {"x": {"field": "x", "type": "nominal", "sort": order, "title": None, "axis": {"labelAngle": 0, "orient": "top", "domain": False}},
                "y": {"field": "color", "type": "nominal", "sort": series, "title": None, "axis": {"domain": False}}}
        cells: dict[str, Any] = {"mark": {"type": "rect", "stroke": "white", "strokeWidth": 1.5}, "encoding": {
            **cell, "color": {"field": "value", "type": "quantitative", "scale": {"range": BLUES}, "legend": None}}}
        numbers: dict[str, Any] = {
            "transform": [{"joinaggregate": [{"op": "min", "field": "value", "as": "lo"}, {"op": "max", "field": "value", "as": "hi"}],
                           "groupby": ["measure"]}],
            "mark": {"type": "text"}, "encoding": {**cell, "text": {"field": "label"}, "color": {      # white on the dark cells
                "condition": {"test": "datum.value > (datum.lo + datum.hi) / 2", "value": "white"}, "value": "#111111"}}}
        return [cells, numbers]
    base = _place(order, series, title, chart == "bar", reach)
    mark = {"bar": {"type": "bar", "cornerRadiusEnd": 2}, "dot": {"type": "circle", "size": 42, "opacity": 1},
            "strip": {"type": "tick", "thickness": 2, "size": 11, "orient": "vertical", "opacity": 1}}[chart]
    layers: list[dict] = [{"mark": mark, "encoding": {**base, "color": paint}}]
    if spread and chart != "strip":
        layers.append({"transform": [{"filter": "isValid(datum.low)"}], "mark": {"type": "rule", "strokeWidth": 1 if chart == "bar" else 1.4},
                       "encoding": {**base, "x": {**base["x"], "field": "low"}, "x2": {"field": "high"},
                                    "color": {"value": "#111111"} if chart == "bar" else paint}})
    if labels:
        layers.append({"mark": {"type": "text", "align": "left", "dx": 4}, "encoding": {**base, "x": {**base["x"], "field": "end"},
                                                                                        "text": {"field": "label"}}})
    return layers


_ready = False


def _engine():
    global _ready
    try:
        import vl_convert
    except ImportError:
        raise SpecError("Drawing figures needs the vl-convert-python package. Close the app and start run.bat again: it installs it.")
    if not _ready:
        vl_convert.register_font_directory(FONTS)
        _ready = True
    return vl_convert


def draw(spec: dict, observations: list[dict], fmt: str = "pdf") -> tuple[bytes, str]:
    """(the picture as pdf, svg or png, what to say in the caption). Nothing is read from the network."""
    full, note = vega_spec(spec, observations)
    engine = _engine()
    version = next((v for v in reversed(engine.get_vegalite_versions()) if v.startswith("5.")), None)
    try:
        if fmt == "svg":
            return engine.vegalite_to_svg(full, vl_version=version, allowed_base_urls=[]).encode(), note
        if fmt == "png":
            return bytes(engine.vegalite_to_png(full, vl_version=version, scale=3, allowed_base_urls=[])), note
        return bytes(engine.vegalite_to_pdf(full, vl_version=version, allowed_base_urls=[])), note
    except (ValueError, RuntimeError) as e:
        raise SpecError(f"The figure can't be drawn: {str(e).splitlines()[0][:300]}")
