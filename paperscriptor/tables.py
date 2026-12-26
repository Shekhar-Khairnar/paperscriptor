"""Tables written from the project's results.

A table is a small JSON file beside its LaTeX (tables/main.table.json writes tables/main.tex, which the paper loads
with \\input). Like a figure (charts.py) it says what to show and never the numbers, so a rerun updates it.

    {"measures": ["f1", "recall"], "rows": "model", "columns": "dataset", "where": {"split": "test"}}

The best value of each column is bold, and so is every value that the repeated runs can't tell apart from it. A measure that
is neither known as "higher is better" nor as "lower is better" gets no bold value and no arrow."""

import hashlib
import re
from dataclasses import dataclass

from . import charts
from .charts import Row, SpecError
from .evidence import measures as meaning
from .verification import variation

KEYS = {"measures", "rows", "columns", "where", "order", "names", "percent", "decimals", "best", "spread", "results"}
_HEAD = re.compile(r"% Written by PaperScriptor from (\S+) \((\w+)\)\. Change that file, not this one\.\n")


@dataclass
class Table:
    heads: list[list[tuple[str, int]]]      # one or two header rows of (text, columns it covers); the first cell is the row name
    rows: list[list[dict]]                  # {"text", "best"}
    note: str                               # what to say in the caption


_CHARS = {"\\": r"\textbackslash{}", "&": r"\&", "%": r"\%", "$": r"\$", "#": r"\#", "_": r"\_", "{": r"\{", "}": r"\}",
          "~": r"\textasciitilde{}", "^": r"\textasciicircum{}", "²": "$^2$", "³": "$^3$", "\u200b": "", "\ufeff": "", "\u00ad": "", "\u2011": "-",
          "\u2212": "$-$", "✓": r"$\surd$", "ο": "o", "Σ": r"$\Sigma$"}
_CHARS |= {c: f"$\\{name}$" for c, name in zip("±×÷·≤≥≠≈∼≪≫∞∈∉⊂⊆∪∩∀∃∂∇√∑∏∫→←↔⇒⇔↑↓↦∝⊕⊗⋅ℓ", (
    "pm times div cdot leq geq neq approx sim ll gg infty in notin subset subseteq cup cap forall exists partial nabla surd sum prod int "
    "rightarrow leftarrow leftrightarrow Rightarrow Leftrightarrow uparrow downarrow mapsto propto oplus otimes cdot ell").split())}
_CHARS |= {c: f"$\\{name}$" for c, name in zip("αβγδεζηθικλμµνξπρστυφχψωΓΔΘΛΞΠΦΨΩ", (
    "alpha beta gamma delta epsilon zeta eta theta iota kappa lambda mu mu nu xi pi rho sigma tau upsilon phi chi psi omega "
    "Gamma Delta Theta Lambda Xi Pi Phi Psi Omega").split())}


def escape(text: str) -> str:
    """Plain text as LaTeX, with the symbols that text fonts lack in math."""
    return "".join(_CHARS.get(c, c) for c in text)


_TEX = re.compile(r"\\(?:[A-Za-z]*(?:cite|ref)[A-Za-z]*|label|url|href)\*?(?:\[[^\]]*\])*\{[^{}]*\}|\\[A-Za-z]+\*?|\\.|(?<!\\)\$(?=\S)(?:\\.|[^$\\])*(?<=\S)\$(?!\d)", re.S)


def caption(text: str) -> str:
    """An author's caption as LaTeX. Commands (\\emph{...}, \\cite{...}, \\%) and math ($F_1$) stay; every other special
    character is plain text: "95% recall & precision"."""
    text = " ".join(text.split())
    if not _TEX.search(text):
        return escape(text)
    depth = 0
    for c in re.sub(r"\\.", "", text):
        depth += (c == "{") - (c == "}")
        if depth < 0:
            break
    if depth:
        raise SpecError("A brace in the caption has no partner. Close it, or write \\{ for the character.")
    out, at = [], 0
    for m in [*_TEX.finditer(text), None]:
        plain = text[at:m.start() if m else len(text)]
        out.append("".join(c if c in "{}" else _CHARS.get(c, c) for c in plain) + (m.group(0) if m else ""))
        at = m.end() if m else at
    return "".join(out)


def make(spec: dict, observations: list[dict]) -> Table:
    spec = charts.checked(spec, KEYS)
    names, where = spec.get("names") or {}, spec.get("where") or {}
    measures = charts.as_list(spec.get("measures"))
    if not measures:
        raise SpecError(f"Choose the measures: {', '.join(charts.measures_of(observations)) or 'the results have none'}.")
    row_dim, col_dim = str(spec.get("rows") or "model"), str(spec.get("columns") or "")
    if col_dim == row_dim:
        raise SpecError("\"rows\" and \"columns\" must be different.")
    best = spec.get("best", True)
    data = charts.gather(observations, measures, [row_dim] + ([col_dim] if col_dim else []), where)
    at = {(r.at[row_dim], r.at.get(col_dim, ""), r.at["measure"]): r for r in data}
    rows = [str(v) for v in spec.get("order") or []]
    rows += [v for v in charts.values_of(observations, row_dim) if v not in rows]
    rows = [v for v in rows if any(k[0] == v for k in at)]
    groups = [v for v in charts.values_of(observations, col_dim) if any(k[1] == v for k in at)] if col_dim else [""]
    columns = [(g, m) for g in groups for m in measures if any((r, g, m) in at for r in rows)]
    scale = {m: charts.scale_of(data, m, spec.get("percent")) for m in measures}
    places = {}
    for m in measures:
        found = [r.value * scale[m] for r in data if r.at["measure"] == m]
        places[m] = spec["decimals"] if isinstance(spec.get("decimals"), int) else charts._decimals(found, scale[m])

    way = {m: meaning.better(m, observations) for m in measures}

    def head(m: str) -> str:
        unit = charts.unit_of(data, m, scale[m])
        name = charts.pretty(m, names)
        return name + (f" ({unit})" if unit and unit not in name else "") + {"lower": " ↓", "higher": " ↑"}.get(way[m], "")
    if col_dim and len(measures) > 1:
        heads = [[("", 1)] + [(charts.pretty(g, names), sum(c[0] == g for c in columns)) for g in groups],
                 [(charts.pretty(row_dim, names), 1)] + [(head(m), 1) for _, m in columns]]
    elif col_dim:
        heads = [[(charts.pretty(row_dim, names), 1)] + [(charts.pretty(g, names), 1) for g, _ in columns]]
    else:
        heads = [[(charts.pretty(row_dim, names), 1)] + [(head(m), 1) for _, m in columns]]
    winners = {c: _winners({r: at[(r, c[0], c[1])] for r in rows if (r, c[0], c[1]) in at}, way[c[1]]) for c in columns} if best else {}
    body = []
    for r in rows:
        line = [{"text": charts.pretty(r, names), "best": False}]
        for c in columns:
            cell = at.get((r, *c))
            text = "–" if cell is None else f"{cell.value * scale[c[1]]:.{places[c[1]]}f}"
            if cell is not None and cell.spread is not None and spec.get("spread", True):
                text += f" ± {cell.spread * scale[c[1]]:.{places[c[1]]}f}"
            line.append({"text": text, "best": r in winners.get(c, ())})
        body.append(line)
    return Table(heads, body, _note(data, measures, bool(col_dim) and len(measures) == 1, head, way, bool(best) and any(way.values()), spec.get("spread", True)))


def _winners(column: dict[str, Row], better: str) -> set[str]:
    """The best row, and the rows its repeated runs can't be told apart from."""
    if len(column) < 2 or not better:
        return set()
    top = (min if better == "lower" else max)(column, key=lambda r: column[r].value)
    out = {r for r in column if column[r].value == column[top].value}
    for r, row in column.items():
        a, b = column[top].pool, row.pool
        if r not in out and a and b and len(a.runs) > 1 and len(b.runs) > 1:
            verdict = variation.compare(a, b)
            if verdict and not verdict.real:
                out.add(r)
    return set() if len(out) == len(column) else out


def _note(data: list[Row], measures: list[str], name_measure: bool, head, way: dict, best: bool, spread: bool) -> str:
    parts = []
    if name_measure:
        said = f", {way[measures[0]]} is better" if way[measures[0]] else ""
        parts.append(f"Each cell shows {escape(re.sub(' [↑↓]$', '', head(measures[0])))}{said}.")
    runs = sorted({len(r.values) for r in data if len(r.values) > 1})
    if spread and any(r.spread is not None for r in data):
        kinds = {variation.repeats_word(r.pool.runs).split()[-1] for r in data if r.pool and len(r.values) > 1}
        over = f" over {runs[0] if len(runs) == 1 else f'{runs[0]} to {runs[-1]}'} {kinds.pop() if len(kinds) == 1 else 'runs'}" if runs else ""
        parts.append(f"Mean $\\pm$ standard deviation{over}.")
    if best:
        parts.append("Bold: the best value" + (" and those within the variation between runs (t-test, $p \\geq 0.05$)." if runs else "."))
    return " ".join(parts)


def latex(table: Table, source: str) -> str:
    """The tabular for \\input, with a first line that names the file it comes from."""
    n = len(table.rows[0]) if table.rows else 1
    lines = [f"\\begin{{tabular}}{{l{'c' * (n - 1)}}}", "\\toprule"]
    for k, row in enumerate(table.heads):
        lines.append(" & ".join(f"\\multicolumn{{{span}}}{{c}}{{{escape(text)}}}" if span > 1 else escape(text) for text, span in row) + " \\\\")
        if k < len(table.heads) - 1:
            at, rules = 1, []
            for text, span in row:
                rules.append(f"\\cmidrule(lr){{{at}-{at + span - 1}}}" if text else "")
                at += span
            lines.append("".join(rules))
    lines.append("\\midrule")
    for cells in table.rows:
        lines.append(" & ".join(f"\\textbf{{{escape(c['text'])}}}" if c["best"] else escape(c["text"]).replace("–", "--") for c in cells) + " \\\\")
    body = "\n".join([*lines, "\\bottomrule", "\\end{tabular}"]) + "\n"
    return f"% Written by PaperScriptor from {source} ({_mark(body)}). Change that file, not this one.\n" + body


def _mark(body: str) -> str:
    return hashlib.sha256(body.replace("\r\n", "\n").strip().encode()).hexdigest()[:10]


def edited(tex: str) -> bool:
    """True when someone changed the written table by hand: it is then left alone."""
    m = _HEAD.match(tex.replace("\r\n", "\n"))
    return not m or m.group(2) != _mark(tex.replace("\r\n", "\n")[m.end():])
