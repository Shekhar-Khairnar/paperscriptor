"""Diagrams of a method, kept as draw.io files.

make() turns a list of boxes and arrows into a .drawio file: it places the boxes in layers, routes the arrows around them
and fits the whole into a column or a page. draw() draws a .drawio file as a vector PDF, also after someone changed it in
draw.io. It knows the usual boxes, lines and text; what it can't draw is named, and a PDF exported from draw.io can be used
in its place. No other program and no network are needed."""

import base64
import html
import math
import re
import zlib
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Any
from urllib.parse import unquote
from xml.sax.saxutils import escape, quoteattr

from .charts import SpecError, _engine

KINDS = ("step", "model", "data", "input", "output", "decision", "note")
WIDTHS = {"column": 234.0, "text": 396.0, "full": 495.0}     # points
TALL = 640.0              # points: the text height of a page
SCALE = 2 / 3             # a pixel in draw.io is 2/3 pt on the page: its 12 px text becomes 8 pt
NAME, DETAIL, GROUP = 13, 11, 12      # pixels: the name of a box, its second line and the text on arrows, the name of a group
EASY, SMALL = 7.0, 5.5    # points: the names of the boxes are at least this large; text below SMALL can't be read in print
WORDS = {"label": 5, "detail": 6, "arrow": 4}     # more than this is a sentence, not a label
MAX_NODES, MAX_CELLS, MAX_XML = 60, 3000, 4_000_000
# kind: (shape, fill, line, text)
LOOK = {
    "step": ("rounded=1;arcSize=12;absoluteArcSize=1;", "#ffffff", "#5b6575", "#1f2933"),
    "model": ("rounded=1;arcSize=12;absoluteArcSize=1;", "#e6f1fe", "#257de0", "#12305a"),
    "data": ("shape=cylinder3;boundedLbl=1;backgroundOutline=1;size=7;", "#fff6e0", "#c98a00", "#4a3600"),
    "input": ("rounded=1;arcSize=50;", "#e9f6f3", "#1f8576", "#123f39"),
    "output": ("rounded=1;arcSize=50;", "#f1eefb", "#6a58c9", "#2c2366"),
    "decision": ("rhombus;", "#fdf1ea", "#e0652a", "#5a2408"),
    "note": ("text;", "none", "none", "#5b6575"),
}
OURS = ("#257de0", "#1b5fae", "#ffffff")
LINE, SOFT = "#46505e", "#5b6575"
TINTS = (("#f5f8fc", "#bccde0"), ("#fdf9f0", "#e2d3ac"), ("#f3f9f5", "#b9d6c5"), ("#f8f6fd", "#cdc5ea"))     # groups: (fill, line)
ICON = 18                 # pixels
# line icons drawn for this app, 24 by 24
ICONS = {
    "chart": "M4 4v16h16M8.5 16v-4M12.5 16V8M16.5 16v-6",
    "chat": "M4 5h16v11h-9l-4 4v-4H4zM8 10.5h8",
    "check": "M12 3l8 3v6c0 5-3.5 7.5-8 9-4.5-1.5-8-4-8-9V6zM8.5 12l2.5 2.5 4.5-5",
    "chip": "M7 7h10v10H7zM10 3v4M14 3v4M10 17v4M14 17v4M3 10h4M3 14h4M17 10h4M17 14h4",
    "clock": "M3 12a9 9 0 1 0 18 0a9 9 0 1 0-18 0M12 7v5l3.5 2",
    "cloud": "M7 18a4 4 0 0 1-.5-8a6 6 0 0 1 11.5 1.5a3.3 3.3 0 0 1-.5 6.5z",
    "code": "M8 7l-5 5 5 5M16 7l5 5-5 5M14 4l-4 16",
    "database": "M5 6a7 2.5 0 1 0 14 0a7 2.5 0 1 0-14 0M5 6v12a7 2.5 0 0 0 14 0V6M5 12a7 2.5 0 0 0 14 0",
    "document": "M6 3h8l4 4v14H6zM14 3v4h4M9 12h6M9 16h6",
    "filter": "M3 5h18l-7 8v6l-4-2v-4z",
    "folder": "M3 6h6l2 2h10v11H3z",
    "idea": "M9 18h6M10 21h4M9 15c-2-1.3-3-3-3-5a6 6 0 0 1 12 0c0 2-1 3.7-3 5z",
    "image": "M4 5h16v14H4zM4 16l5-5 4 4 2-2 5 5M14.5 9a1 1 0 1 0 2 0a1 1 0 1 0-2 0",
    "layers": "M12 3l9 5-9 5-9-5zM3 12.5l9 5 9-5M3 16.5l9 5 9-5",
    "loop": "M20 12a8 8 0 0 1-14 5.3M4 12a8 8 0 0 1 14-5.3M18 3v4h-4M6 21v-4h4",
    "merge": "M4 6h4l4 6h8M4 18h4l4-6M17 9l3 3-3 3",
    "microphone": "M9 6a3 3 0 0 1 6 0v5a3 3 0 0 1-6 0zM5 11a7 7 0 0 0 14 0M12 18v3",
    "network": "M3 6a2 2 0 1 0 4 0a2 2 0 1 0-4 0M3 18a2 2 0 1 0 4 0a2 2 0 1 0-4 0M17 12a2 2 0 1 0 4 0a2 2 0 1 0-4 0M7 7l10 4M7 17l10-4",
    "pen": "M4 20l1-4L16 5l3 3L8 19zM14 7l3 3",
    "person": "M8 8a4 4 0 1 0 8 0a4 4 0 1 0-8 0M4 21a8 8 0 0 1 16 0",
    "search": "M4 10.5a6.5 6.5 0 1 0 13 0a6.5 6.5 0 1 0-13 0M15.5 15.5L21 21",
    "sliders": "M4 7h9M17 7h3M4 17h3M11 17h9M13 7a2 2 0 1 0 4 0a2 2 0 1 0-4 0M7 17a2 2 0 1 0 4 0a2 2 0 1 0-4 0",
    "table": "M4 5h16v14H4zM4 10h16M4 14.5h16M10 5v14",
    "tag": "M4 4h8l8 8-8 8-8-8zM8 8h.01",
    "target": "M3 12a9 9 0 1 0 18 0a9 9 0 1 0-18 0M8 12a4 4 0 1 0 8 0a4 4 0 1 0-8 0",
    "video": "M4 5h16v14H4zM10 9l5 3-5 3z",
    "wave": "M3 10v4M7.5 6v12M12 3v18M16.5 7v10M21 10v4",
}
# the icon for a box whose description names none: the first line with a word of its name
_MEANS = [(name, re.compile(rf"\b(?:{words})", re.I)) for name, words in (
    ("merge", r"fus(?:e|es|ion)\b|gat(?:e|es|ed|ing)\b|merg|concat|combin|aggregat"),
    ("search", r"retriev|search|quer(?:y|ies)\b"),
    ("target", r"attention|loss(?:es)?\b|objective"),
    ("tag", r"classif|class(?:es)?\b|labels?\b|predict"),
    ("network", r"(?:en|de)coders?\b|\w*former\b|\w*bert\b|backbone|\w*net(?:work)?s?\b|cnn|mlp|lstm|gnn|perceptron"),
    ("chat", r"prompt|chat|llms?\b|language model"),
    ("image", r"images?\b|photo|pixel|scans?\b|x-ray"),
    ("video", r"videos?\b|frames?\b"),
    ("wave", r"audio|speech|signals?\b|waveform|sensor"),
    ("table", r"tables?\b|tabular|values?\b|csv|features?\b|matri(?:x|ces)\b"),
    ("chart", r"evaluat|metrics?\b|scores?\b|results?\b|statistic"),
    ("loop", r"train|optimi[sz]|updat|iterat|refin"),
    ("filter", r"filter|sampl|select|prun"),
    ("check", r"verif|validat|check|guard"),
    ("person", r"users?\b|patients?\b|annotator|experts?\b|human|authors?\b|reviewers?\b"),
    ("document", r"notes?\b|texts?\b|documents?\b|reports?\b|papers?\b|sentences?\b"),
    ("layers", r"embedding|layers?\b|stack"),
    ("database", r"data(?:base|set)?s?\b|corpus|memory|store"),
)]
_HELVETICA = ("278 278 355 556 556 889 667 191 333 333 389 584 278 333 278 278 556 556 556 556 556 556 556 556 556 556 278 278 584 584 584 556 "
              "1015 667 667 722 722 667 611 778 722 278 500 667 556 833 722 778 667 778 722 667 611 722 667 944 667 667 611 278 278 278 469 556 "
              "333 556 556 500 556 556 278 556 556 222 222 500 222 833 556 556 556 556 333 500 278 556 500 722 500 500 500 334 260 334 584")
_ADVANCE = {chr(32 + i): int(w) / 1000 for i, w in enumerate(_HELVETICA.split())}


def text_width(text: str, size: float, bold: bool = False) -> float:
    return sum(_ADVANCE.get(c, 0.6) for c in text) * size * (1.07 if bold else 1.0)


def wrap(text: str, size: float, width: float, bold: bool = False) -> list[str]:
    lines: list[str] = []
    for part in text.split("\n"):
        line = ""
        for word in part.split():
            if line and text_width(f"{line} {word}", size, bold) > width:
                lines.append(line)
                line = word
            else:
                line = f"{line} {word}".strip()
        lines.append(line)
    return lines


# --------------------------------------------------------------------------- #
# From boxes and arrows to places
# --------------------------------------------------------------------------- #
@dataclass
class Node:
    id: str
    label: str = ""
    detail: str = ""
    kind: str = "step"
    group: str = ""
    ours: bool = False      # the paper's own part
    icon: str = ""
    w: float = 0.0
    h: float = 0.0
    layer: int = 0
    u: float = 0.0          # the middle, along the flow
    v: float = 0.0          # the middle, across it
    dummy: bool = False     # a place where a long arrow passes


@dataclass
class Edge:
    a: str
    b: str
    label: str = ""
    dashed: bool = False
    back: bool = False
    via: list[str] = field(default_factory=list)
    points: list[tuple[float, float]] = field(default_factory=list)


def _words(v, most: int) -> str:
    return " ".join(re.sub(r"\$|\\(?:text|mathrm|mathbf|mathit)\b|[{}]", "", str(v or "")).split())[:most]


def _list(spec: dict, name: str, of: str) -> list:
    """A part of a description that is a list, or left out."""
    value = spec.get(name) or []
    if not isinstance(value, list):
        raise SpecError(f"\"{name}\" must be a list of {of}.")
    return value


def _wordy(spec: dict) -> list[str]:
    """The texts of a description that are too long for a drawing."""
    rows = [(n.get(k), WORDS[k]) for n in spec["nodes"] for k in ("label", "detail")] + [(e.get("label"), WORDS["arrow"]) for e in spec.get("edges") or []]
    return [t for t, most in ((_words(v, 160), most) for v, most in rows) if len(re.findall(r"[^\W_][^\s]*", t)) > most]


def _icon(n: dict, kind: str) -> str:
    """The icon a description asks for, else one that its words name. Empty: no icon."""
    if kind in ("decision", "note"):                            # no room in one, nothing to stand in for the other
        return ""
    asked = str(n.get("icon") or "").strip().lower()
    if n.get("icon") is False or asked == "none":
        return ""
    if asked in ICONS:
        return asked
    found = next((name for name, words in _MEANS if words.search(_words(n.get("label"), 120))), "")
    return "" if found == "database" and kind == "data" else found      # its box is that shape already


def read(spec: Any) -> tuple[list[Node], list[Edge], dict[str, str], dict]:
    """The boxes, arrows and groups of a diagram's description, checked."""
    if not isinstance(spec, dict) or not isinstance(spec.get("nodes"), list):
        raise SpecError("A diagram needs \"nodes\": a list of boxes, each with an id and a label.")
    nodes: dict[str, Node] = {}
    for n in spec["nodes"]:
        if not isinstance(n, dict) or not str(n.get("id") or "").strip() or not _words(n.get("label"), 120):
            raise SpecError("Every box needs an \"id\" and a \"label\".")
        key, kind = str(n["id"]).strip(), str(n.get("kind") or "step").lower()
        if key in nodes:
            raise SpecError(f"Two boxes have the id \"{key}\".")
        if kind not in KINDS:
            raise SpecError(f"\"{kind}\" isn't a kind of box. Use: {', '.join(KINDS)}.")
        nodes[key] = Node(key, _words(n["label"], 120), _words(n.get("detail"), 160), kind, str(n.get("group") or ""), icon="" if spec.get("icons") is False else _icon(n, kind))
    if not nodes:
        raise SpecError("The diagram has no boxes.")
    if len(nodes) > MAX_NODES:
        raise SpecError(f"{len(nodes)} boxes are too many to read. Use at most {MAX_NODES}; a figure in a paper has 5 to 15.")
    ours = {spec["highlight"]} if isinstance(spec.get("highlight"), str) else {str(x) for x in _list(spec, "highlight", "box ids")}
    ours |= {str(n["id"]) for n in spec["nodes"] if n.get("highlight") is True}     # models write it there too
    for n in nodes.values():
        n.ours = n.id in ours and n.kind != "note"
    groups = {str(g["id"]): _words(g.get("label"), 80) for g in _list(spec, "groups", "groups, each with an id and a label") if isinstance(g, dict) and g.get("id")}
    members = [n.group for n in nodes.values()]
    for n in nodes.values():
        if members.count(n.group) < 2:                  # a frame around one box says nothing
            n.group = ""
        if n.group:
            groups.setdefault(n.group, n.group)
    edges: list[Edge] = []
    for e in _list(spec, "edges", "arrows, each with \"from\" and \"to\""):
        a, b = (str(e.get(k) or "").strip() for k in ("from", "to")) if isinstance(e, dict) else ("", "")
        for x in (a, b):
            if x not in nodes:
                raise SpecError(f"An arrow goes from or to \"{x}\", but there is no box with this id.")
        if a != b:
            edges.append(Edge(a, b, _words(e.get("label"), 60), str(e.get("style") or "") == "dashed"))
    return list(nodes.values()), edges, {g: t for g, t in groups.items() if any(n.group == g for n in nodes.values())}, spec


def _size(n: Node, width: float) -> None:
    bold = n.ours or bool(n.detail)
    lines = wrap(n.label, NAME, width, bold)
    small = wrap(n.detail, DETAIL, width * 1.1) if n.detail else []
    n.label, n.detail = "\n".join(lines), "\n".join(small)
    w = max([text_width(t, NAME, bold) for t in lines] + [text_width(t, DETAIL) for t in small])
    n.w, n.h = max(w + 22, 56), (len(lines) * NAME + len(small) * DETAIL) * 1.2 + 16
    if n.kind == "decision":
        n.w, n.h = n.w * 1.35 + 10, n.h * 1.7
    elif n.kind == "data":
        n.h += 12
    elif n.kind in ("input", "output"):
        n.w += 8
    elif n.kind == "note":
        n.w, n.h = w + 8, n.h - 10
    if n.icon:
        n.w, n.h = n.w + ICON + 6, max(n.h, ICON + 14)
    n.w, n.h = (2 * math.ceil(x / 2) for x in (n.w, n.h))


def _layers(nodes: dict[str, Node], edges: list[Edge]) -> None:
    out: dict[str, list[Edge]] = {k: [] for k in nodes}
    for e in edges:
        out[e.a].append(e)
    state: dict[str, int] = {}

    def visit(k: str) -> None:            # an arrow back to a box on the way here closes a loop
        state[k] = 1
        for e in out[k]:
            if state.get(e.b) == 1:
                e.back = True
            elif e.b not in state:
                visit(e.b)
        state[k] = 2
    entered = {e.b for e in edges}
    for k in [*(k for k in nodes if k not in entered), *nodes]:
        if k not in state:
            visit(k)
    ahead = [e for e in edges if not e.back]
    for _ in nodes:
        moved = False
        for e in ahead:
            if nodes[e.b].layer < nodes[e.a].layer + 1:
                nodes[e.b].layer, moved = nodes[e.a].layer + 1, True
        if not moved:
            break
    for k in sorted(nodes, key=lambda k: -nodes[k].layer):      # a box that starts late stands next to where it is used
        if out[k] and not any(e.b == k for e in ahead) and (nexts := [nodes[e.b].layer for e in out[k] if not e.back]):
            nodes[k].layer = min(nexts) - 1


def _spread(wanted: list[float], gaps: list[float]) -> list[float]:
    """The places nearest to the wanted ones that keep the order and the gaps (gaps[i]: between i and i + 1)."""
    offset, blocks = [0.0], []
    for g in gaps:
        offset.append(offset[-1] + g)
    for w, o in zip(wanted, offset):
        blocks.append([w - o, 1])
        while len(blocks) > 1 and blocks[-2][0] > blocks[-1][0]:
            (a, n), (b, m) = blocks[-2:]
            blocks[-2:] = [[(a * n + b * m) / (n + m), n + m]]
    flat = [v for v, n in blocks for _ in range(int(n))]
    return [v + o for v, o in zip(flat, offset)]


PAD, TITLE = 14.0, 22.0         # around the boxes of a group, and above them for its name


class Layout:
    """The boxes in layers along the flow. right: the flow goes to the right, else down."""

    def __init__(self, spec: dict, right: bool, width: float):
        found, self.edges, self.groups, _ = read(spec)
        self.right, self.nodes = right, {n.id: n for n in found}
        for n in found:
            _size(n, width)
        _layers(self.nodes, self.edges)
        for i, e in enumerate(self.edges):
            a, b = self.nodes[e.a], self.nodes[e.b]
            for layer in range(a.layer + 1, b.layer) if not e.back else ():
                d = Node(f"\0{i}.{layer}", layer=layer, w=2, h=2, dummy=True, group=a.group if a.group == b.group else "")
                self.nodes[d.id] = d
                e.via.append(d.id)
        self.rows: list[list[Node]] = [[] for _ in range(max(n.layer for n in self.nodes.values()) + 1)]
        for n in self.nodes.values():
            self.rows[n.layer].append(n)
        self.near: dict[str, list[tuple[str, int]]] = {k: [] for k in self.nodes}
        for e in self.edges:
            chain = [e.a, *e.via, e.b]
            for x, y in zip(chain, chain[1:]) if not e.back else ():
                self.near[x].append((y, 1))
                self.near[y].append((x, -1))
        for row in self.rows:
            boxes = [n for n in row if n.kind in ("step", "model") and not n.dummy]
            for n in boxes:                                       # boxes side by side have one size along the flow
                if right:
                    n.w = max(x.w for x in boxes)
                else:
                    n.h = max(x.h for x in boxes)
        self._order()
        self._across([list(row) for row in self.rows])
        self._along()
        self.boxes = self._group_boxes()
        if self._collide():
            self._lanes()
            self.boxes = self._group_boxes()
        self._route()

    def breadth(self, n: Node) -> float:
        return n.h if self.right else n.w

    def depth(self, n: Node) -> float:
        return n.w if self.right else n.h

    def _order(self) -> None:
        place = {n.id: float(i) for row in self.rows for i, n in enumerate(row)}

        def crossings() -> int:
            total = 0
            for row in self.rows[:-1]:
                lines = [(place[n.id], place[m]) for n in row for m, way in self.near[n.id] if way == 1]
                total += sum((a - c) * (b - d) < 0 for i, (a, b) in enumerate(lines) for c, d in lines[i + 1:])
            return total
        best, kept = crossings(), [list(r) for r in self.rows]
        for sweep in range(10):
            way = -1 if sweep % 2 == 0 else 1
            for row in self.rows if way == -1 else reversed(self.rows):
                at = {}
                for n in row:
                    seen = [place[m] for m, w in self.near[n.id] if w == way]
                    at[n.id] = sum(seen) / len(seen) if seen else place[n.id]
                mean = {g: sum(xs) / len(xs) for g in {n.group for n in row} if (xs := [at[n.id] for n in row if n.group == g])}
                row.sort(key=lambda n: (mean[n.group] if n.group else at[n.id], n.group, at[n.id]))
                for i, n in enumerate(row):
                    place[n.id] = i - (len(row) - 1) / 2
            if (now := crossings()) < best:
                best, kept = now, [list(r) for r in self.rows]
        self.rows = kept

    def _gap(self, a: Node, b: Node) -> float:
        room = 14.0 if a.dummy or b.dummy else 20.0
        if a.group != b.group:
            room += (PAD if a.group else 0) + (PAD + (TITLE if self.right else 0) if b.group else 0)
            if b.group and not self.right:                       # room for the group's name beside an arrow into its middle
                room += max(0.0, text_width(self.groups[b.group], GROUP, True) + 19 - PAD - b.w / 2)
        return (self.breadth(a) + self.breadth(b)) / 2 + room

    def _across(self, rows: list[list[Node]]) -> None:
        inside = {n.id for row in rows for n in row}
        for row in rows:
            for n, v in zip(row, _spread([0.0] * len(row), [self._gap(a, b) for a, b in zip(row, row[1:])])):
                n.v = v
        for sweep in range(24):
            way = -1 if sweep % 2 == 0 else 1
            for row in rows if way == -1 else reversed(rows):
                wanted = []
                for n in row:
                    seen = [self.nodes[m].v for m, w in self.near[n.id] if m in inside and (w == way or sweep > 19)]
                    wanted.append(sum(seen) / len(seen) if seen else n.v)
                for n, v in zip(row, _spread(wanted, [self._gap(a, b) for a, b in zip(row, row[1:])])):
                    n.v = v
        self._straighten(rows, inside)

    def _straighten(self, rows: list[list[Node]], inside: set[str]) -> None:
        """Take out small steps: a box or a passing arrow moves in line with its neighbour where there is room."""
        beside: dict[str, list[tuple[Node, float, int]]] = {}
        for row in rows:
            for a, b in zip(row, row[1:]):
                gap = self._gap(a, b)
                beside.setdefault(a.id, []).append((b, gap, 1))
                beside.setdefault(b.id, []).append((a, gap, -1))

        def fits(n: Node, v: float) -> bool:
            return all((o.v - v) * way >= gap - 0.01 for o, gap, way in beside.get(n.id, []))
        for e in self.edges:
            chain = [self.nodes[k] for k in e.via if k in inside]
            for v in sorted((n.v for n in chain), key=lambda v: sum(abs(v - n.v) for n in chain)):
                if all(fits(n, v) for n in chain):
                    for n in chain:
                        n.v = v
                    break
        for turn in range(4):
            for row in rows if turn % 2 == 0 else reversed(rows):
                for n in row if turn < 3 else ():
                    near = [self.nodes[m] for m, way in self.near[n.id] if m in inside and way == (-1 if turn % 2 == 0 else 1)]
                    if n.dummy or len(near) > 1 and turn < 2:
                        continue
                    for o in sorted(near, key=lambda o: abs(o.v - n.v)):
                        if abs(o.v - n.v) < 22 and fits(n, o.v):
                            n.v = o.v
                            break
        placed = [n for row in rows for n in row]                # no room: everything on that side moves out by the step
        for n in placed:
            near = [self.nodes[m] for m, _ in self.near[n.id] if m in inside]
            if n.dummy or any(abs(o.v - n.v) < 0.5 for o in near):
                continue
            for o in sorted(near, key=lambda o: abs(o.v - n.v)):
                step, before = o.v - n.v, [x.v for x in placed]
                if abs(step) >= 22:
                    break
                for x in placed:
                    if x is n or (x.v - o.v) * step > 0.5 * abs(step):
                        x.v += step
                if all(fits(x, x.v) for x in placed):
                    break
                for x, v in zip(placed, before):
                    x.v = v

    def _along(self) -> None:
        self.channel: list[float] = []        # the middle of the space after each layer
        edge = 0.0
        for i, row in enumerate(self.rows):
            deep = max(self.depth(n) for n in row)
            for n in row:
                n.u = edge + deep / 2
            edge += deep
            nexts = self.rows[i + 1] if i + 1 < len(self.rows) else []
            here, there = ({n.group for n in r if n.group} for r in (row, nexts))
            leaving, entering = bool(here - there), bool(there - here)
            labels = [e.label for e in self.edges if e.label and not e.back and self.nodes[e.a].layer == i]
            room = max([34.0] + [(2 * text_width(t, DETAIL) + 34 if self.right else 58.0) for t in labels])
            turning = {n.id for n in row for m, way in self.near[n.id] if way == 1 and abs(self.nodes[m].v - n.v) > 1}
            room += 7 * max(0, len(turning) - 1) + PAD * leaving + (PAD + (0 if self.right else TITLE)) * entering
            self.channel.append(edge + PAD * leaving + (room - PAD * leaving - (PAD + (0 if self.right else TITLE)) * entering) / 2)
            edge += room

    def _group_boxes(self) -> dict[str, tuple[float, float, float, float]]:
        """{group: (x, y, w, h)}"""
        out = {}
        for g in self.groups:
            rects = [self.rect(n) for n in self.nodes.values() if n.group == g]
            x0, y0 = min(r[0] for r in rects) - PAD, min(r[1] for r in rects) - PAD - (TITLE if self.groups[g] else 0)
            x1, y1 = max(r[0] + r[2] for r in rects) + PAD, max(r[1] + r[3] for r in rects) + PAD
            if (need := text_width(self.groups[g], GROUP, True) + 20) > x1 - x0:
                x1 = x0 + need
            out[g] = (x0, y0, x1 - x0, y1 - y0)
        return out

    def rect(self, n: Node) -> tuple[float, float, float, float]:
        x, y = (n.u, n.v) if self.right else (n.v, n.u)
        return x - n.w / 2, y - n.h / 2, n.w, n.h

    def _collide(self) -> bool:
        items = list(self.boxes.items())
        return any(_meet(a, b) for i, (_, a) in enumerate(items) for _, b in items[i + 1:]) or any(
            _meet(box, self.rect(n)) for g, box in items for n in self.nodes.values() if n.group != g and not n.dummy)

    def _lanes(self) -> None:
        """Each group in a band of its own, so that no group covers what isn't in it."""
        mean = {g: sum(n.v for n in found) / len(found) for g in {n.group for n in self.nodes.values()} if (found := [n for n in self.nodes.values() if n.group == g])}
        edge = 0.0
        for g in sorted(mean, key=lambda g: (mean[g], g)):
            rows = [[n for n in row if n.group == g] for row in self.rows]
            self._across([r for r in rows if r])
            mine = [n for r in rows for n in r]
            low, high = min(n.v - self.breadth(n) / 2 for n in mine), max(n.v + self.breadth(n) / 2 for n in mine)
            before = PAD + (TITLE if self.right else 0) if g else 0.0
            for n in mine:
                n.v += edge + before - low
            edge += before + high - low + (PAD if g else 0) + 18
        self._along()

    def _route(self) -> None:
        turning: dict[int, list[tuple[float, str]]] = {}
        for i, row in enumerate(self.rows):
            for n in row:
                if any(way == 1 and abs(self.nodes[m].v - n.v) > 1 for m, way in self.near[n.id]):
                    turning.setdefault(i, []).append((n.v, n.id))
        slot = {}
        self.turns: dict[int, float] = {}
        for i, found in turning.items():
            self.turns[i] = self.channel[i] - (len(found) - 1) / 2 * 7
            for k, (_, name) in enumerate(sorted(found)):
                slot[name] = self.channel[i] + (k - (len(found) - 1) / 2) * 7
        low = max([n.v + self.breadth(n) / 2 for n in self.nodes.values()] + [(b[1] + b[3]) if self.right else (b[0] + b[2]) for b in self.boxes.values()])
        loops = 0
        for e in self.edges:
            a, b = self.nodes[e.a], self.nodes[e.b]
            if e.back:                                           # around everything, below or on the right
                loops += 1
                v = low + 6 + 12 * loops
                free = [not any(n.v > x.v for n in self.rows[x.layer] if not n.dummy) for x in (a, b)]
                after, before = a.u + self.depth(a) / 2 + 10, b.u - self.depth(b) / 2 - 12       # beside the boxes further out
                if b.group and b.layer and a.group != b.group:
                    before -= PAD + (0 if self.right else TITLE) - 4
                way = [(a.u, a.v + self.breadth(a) / 2), (a.u, v)] if free[0] else [(a.u + self.depth(a) / 2, a.v), (after, a.v), (after, v)]
                way += [(b.u, v), (b.u, b.v + self.breadth(b) / 2)] if free[1] else [(before, v), (before, b.v), (b.u - self.depth(b) / 2, b.v)]
            else:
                chain = [self.nodes[k] for k in (e.a, *e.via, e.b)]
                way = [(a.u + self.depth(a) / 2, a.v)]
                for x, y in zip(chain, chain[1:]):
                    if abs(x.v - y.v) > 1:
                        way += [(slot[x.id], x.v), (slot[x.id], y.v)]
                way.append((b.u - self.depth(b) / 2, b.v))
            e.points = [p if self.right else (p[1], p[0]) for p in _straight(way)]

    def label_at(self, e: Edge) -> float:
        """Where the label of an arrow stands, from -1 (its start) to 1 (its end): on a part that is this arrow's alone."""
        lengths = [math.dist(p, q) for p, q in zip(e.points, e.points[1:])]
        if e.via or e.back or len(lengths) == 1:
            k = lengths.index(max(lengths))
        else:
            k = len(lengths) - 1 if sum(x.a == e.a for x in self.edges) > 1 else 0
        a = self.nodes[e.a]
        if k == 0 and not e.back and (turn := self.turns.get(a.layer)):        # before the first arrow of this layer turns
            return max(-1.0, min(1.0, (turn - a.u - self.depth(a) / 2) / (sum(lengths) or 1) - 1))
        return 2 * (sum(lengths[:k]) + lengths[k] / 2) / (sum(lengths) or 1) - 1

    def title_side(self, group: str) -> str:
        """Where the group's name isn't crossed by an arrow."""
        x, y, w, h = self.boxes[group]
        crossed = []
        for e in self.edges:
            for (x0, y0), (x1, y1) in zip(e.points, e.points[1:]):
                if min(y0, y1) < y + TITLE and max(y0, y1) > y and min(x0, x1) < x + w and max(x0, x1) > x:
                    crossed.append((min(x0, x1), max(x0, x1)))
        need = text_width(self.groups[group], GROUP, True) + 19
        for side, left in (("left", x), ("right", x + w - need), ("center", x + (w - need) / 2)):
            if not any(a < left + need and b > left for a, b in crossed):
                return side
        left = min(a for a, b in crossed) - need                # crossed everywhere: the group grows to the left
        wider = (left, y, x + w - left, h)
        others = [r for g, r in self.boxes.items() if g != group] + [self.rect(n) for n in self.nodes.values() if n.group != group and not n.dummy]
        if x - left < 90 and not any(_meet(wider, r) for r in others):
            self.boxes[group] = wider
        return "left"

    def size(self) -> tuple[float, float]:
        rects = [self.rect(n) for n in self.nodes.values()] + list(self.boxes.values()) + [(x, y, 0, 0) for e in self.edges for x, y in e.points]
        return (max(r[0] + r[2] for r in rects) - min(r[0] for r in rects), max(r[1] + r[3] for r in rects) - min(r[1] for r in rects))


def _meet(a: tuple, b: tuple) -> bool:
    return a[0] < b[0] + b[2] - 1 and b[0] < a[0] + a[2] - 1 and a[1] < b[1] + b[3] - 1 and b[1] < a[1] + a[3] - 1


def _straight(way: list[tuple[float, float]]) -> list[tuple[float, float]]:
    out = [way[0]]
    for i, p in enumerate(way[1:-1], 1):
        (ax, ay), (bx, by) = out[-1], way[i + 1]
        if not (abs(ax - p[0]) < 1 and abs(p[0] - bx) < 1) and not (abs(ay - p[1]) < 1 and abs(p[1] - by) < 1):
            out.append(p)
    return [*out, way[-1]]


# --------------------------------------------------------------------------- #
# The draw.io file
# --------------------------------------------------------------------------- #
def make(spec: Any) -> tuple[str, str, list[str]]:
    """(the .drawio file, its width: column, text or full, what to tell the author)."""
    asked = spec.get("width") if isinstance(spec, dict) else None
    if asked not in (None, "", *WIDTHS):
        raise SpecError(f"\"{asked}\" isn't a width. Use: {', '.join(WIDTHS)}.")
    way = str(spec.get("direction") or "") if isinstance(spec, dict) else ""
    best: tuple[tuple, Layout, str] | None = None
    for right in (True, False):
        for wide in (90, 120, 160):
            made = Layout(spec, right, wide)
            w, h = (x * SCALE for x in made.size())
            for name in [asked] if asked else ["column", "full"]:
                shrunk = min(1.0, WIDTHS[name] / w, TALL / h)
                tall = h * shrunk
                # readable first; then low, in one column if possible, and in the direction the author wants
                cost = (max(0.0, 1 - NAME * SCALE * shrunk / 8) * 12 + tall / 300 + max(0.0, tall - 420) / 60 + (0.45 if name == "full" and not asked else 0) +
                        (0.8 if way in ("right", "down") and (way == "right") != right else 0) + (0.05 if wide != 120 else 0))
                if best is None or cost < best[0][0]:
                    best = ((cost, shrunk), made, name)
    assert best
    (_, shrunk), layout, width = best
    size = NAME * SCALE * shrunk
    notes = [f"The text of this diagram is small ({size:.1f} pt). Use fewer boxes or shorter labels."] if size < EASY else []
    if long := _wordy(spec):
        notes.append(f"Too many words for a diagram: {'; '.join(f'“{t}”' for t in long[:3])}{' and others' if len(long) > 3 else ''}. Shorten them, and explain the rest in the caption.")
    return _xml(layout, spec, width), width, notes


def _num(x: float) -> str:
    return f"{x:.2f}".rstrip("0").rstrip(".")


def icon_style(name: str, color: str) -> str:
    """The style of a draw.io picture with this icon."""
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="{color}" stroke-width="2" stroke-linecap="round" '
           f'stroke-linejoin="round"><path d="{ICONS[name]}"/></svg>')
    return f"shape=image;aspect=fixed;imageAspect=1;pointerEvents=0;image=data:image/svg+xml,{base64.b64encode(svg.encode()).decode()};"


def _is_icon(image: str) -> tuple[str, str] | None:
    """(its lines, its color) when a picture in a draw.io file is one of our icons. Nothing else in the picture is used."""
    try:
        svg = base64.b64decode(image.removeprefix("data:image/svg+xml,").removeprefix("data:image/svg+xml;base64,")).decode("utf-8")
    except ValueError:
        return None
    d, color = re.search(r'<path d="([^"]+)"', svg), re.search(r'stroke="(#[0-9a-fA-F]{6})"', svg)
    return (d.group(1), color.group(1)) if d and color and d.group(1) in ICONS.values() else None


def _xml(made: Layout, spec: dict, width: str) -> str:
    rects = {n.id: made.rect(n) for n in made.nodes.values() if not n.dummy}
    names = {k: f"box-{i}" for i, k in enumerate(rects, 1)}
    zones = {g: f"group-{i}" for i, g in enumerate(made.groups, 1)}
    everything = [*rects.values(), *made.boxes.values(), *((x, y, 0, 0) for e in made.edges for x, y in e.points)]
    left, top = min(r[0] for r in everything) - 20, min(r[1] for r in everything) - 20
    cells = []
    sides = {g: made.title_side(g) for g in made.boxes}

    def geometry(r, about=(0.0, 0.0)) -> str:
        return f'<mxGeometry x="{_num(r[0] - left - about[0])}" y="{_num(r[1] - top - about[1])}" width="{_num(r[2])}" height="{_num(r[3])}" as="geometry"/>'

    for i, (g, r) in enumerate(made.boxes.items()):
        side, (tint, rim) = sides[g], TINTS[i % len(TINTS)]
        style = (f"rounded=1;arcSize=12;absoluteArcSize=1;whiteSpace=wrap;html=1;container=1;collapsible=0;fillColor={tint};strokeColor={rim};fontColor={SOFT};"
                 f"fontSize={GROUP};fontStyle=1;align={side};verticalAlign=top;{'' if side == 'center' else f'spacing{side.capitalize()}=8;'}spacingTop=2;")
        cells.append(f'<mxCell id="{zones[g]}" value={quoteattr(html.escape(made.groups[g]))} style="{style}" vertex="1" parent="1">{geometry(r)}</mxCell>')
    for k, r in rects.items():
        n = made.nodes[k]
        shape, fill, line, ink = LOOK[n.kind]
        if n.ours:
            fill, line, ink = OURS
        label = "<br>".join(html.escape(t) for t in n.label.split("\n"))
        if n.detail:
            soft = ink if n.ours else SOFT
            label = f"<b>{label}</b><br>" + f'<font style="font-size:{DETAIL}px" color="{soft}">' + "<br>".join(html.escape(t) for t in n.detail.split("\n")) + "</font>"
        style = f"{shape}whiteSpace=wrap;html=1;fillColor={fill};strokeColor={line};fontColor={ink};fontSize={NAME};" + ("fontStyle=2;" if n.kind == "note" else "fontStyle=1;" if n.ours and not n.detail else "")
        if n.icon:
            style += f"spacingLeft={ICON + 6};"
        home = made.boxes.get(n.group)
        about = (home[0] - left, home[1] - top) if home else (0.0, 0.0)
        cells.append(f'<mxCell id="{names[k]}" value={quoteattr(label)} style="{style}" vertex="1" parent="{zones[n.group] if home else 1}">{geometry(r, about)}</mxCell>')
        if n.icon:                                               # a part of its box, so it moves with it
            down = -ICON / 2 + (3.5 if n.kind == "data" else 0)
            cells.append(f'<mxCell id="{names[k]}-icon" value="" style="{icon_style(n.icon, ink if n.ours else line)}" vertex="1" connectable="0" parent="{names[k]}">'
                         f'<mxGeometry y="0.5" width="{ICON}" height="{ICON}" relative="1" as="geometry"><mxPoint x="{12 if n.kind in ("input", "output") else 8}" y="{_num(down)}" as="offset"/></mxGeometry></mxCell>')
    for i, e in enumerate(made.edges, 1):
        a, b, (x0, y0), (x1, y1) = rects[e.a], rects[e.b], e.points[0], e.points[-1]
        ports = f"exitX={_num((x0 - a[0]) / a[2])};exitY={_num((y0 - a[1]) / a[3])};exitDx=0;exitDy=0;entryX={_num((x1 - b[0]) / b[2])};entryY={_num((y1 - b[1]) / b[3])};entryDx=0;entryDy=0;"
        style = (f"edgeStyle=orthogonalEdgeStyle;rounded=1;arcSize=8;html=1;strokeColor={LINE};endArrow=block;endFill=1;endSize=5;fontSize={DETAIL};fontColor={LINE};"
                 f"labelBackgroundColor=#ffffff;{'dashed=1;' if e.dashed else ''}{ports}")
        turns = "".join(f'<mxPoint x="{_num(x - left)}" y="{_num(y - top)}"/>' for x, y in e.points[1:-1])
        where = f' x="{_num(made.label_at(e))}"' if e.label else ""
        inner = f'<Array as="points">{turns}</Array>' if turns else ""
        cells.append(f'<mxCell id="arrow-{i}" value={quoteattr(html.escape(e.label))} style="{style}" edge="1" parent="1" source="{names[e.a]}" target="{names[e.b]}">'
                     f'<mxGeometry{where} relative="1" as="geometry">{inner}</mxGeometry></mxCell>')
    body = "\n        ".join(cells)
    return (f'<mxfile host="PaperScriptor">\n  <diagram id="page-1" name="{width}">\n    <mxGraphModel grid="0" gridSize="10" guides="1" tooltips="1" connect="1" arrows="1" '
            f'fold="1" page="0" pageScale="1" math="0" shadow="0">\n      <root>\n        <mxCell id="0"/>\n        <mxCell id="1" parent="0"/>\n        {body}\n'
            "      </root>\n    </mxGraphModel>\n  </diagram>\n</mxfile>\n")


EMPTY = ('<mxfile host="PaperScriptor">\n  <diagram id="page-1" name="column">\n    <mxGraphModel grid="0" gridSize="10" guides="1" page="0" math="0">\n      <root>\n'
         '        <mxCell id="0"/>\n        <mxCell id="1" parent="0"/>\n      </root>\n    </mxGraphModel>\n  </diagram>\n</mxfile>\n')


# --------------------------------------------------------------------------- #
# Drawing a .drawio file
# --------------------------------------------------------------------------- #
class _Label(HTMLParser):
    """The HTML of a label as lines of runs: [[(text, bold, italic, size, color)]]"""
    BLOCKS = {"div", "p", "li", "h1", "h2", "h3", "tr"}

    def __init__(self, size: float, color: str, bold: bool, italic: bool):
        super().__init__(convert_charrefs=True)
        self.stack = [("", bold, italic, size, color)]
        self.lines: list[list[tuple]] = [[]]

    def handle_starttag(self, tag, attrs):
        _, bold, italic, size, color = self.stack[-1]
        a = {k: v or "" for k, v in attrs}
        style = a.get("style", "")
        if tag == "br" or tag in self.BLOCKS and self.lines[-1]:
            self.lines.append([])
        if tag == "br":
            return
        if m := re.search(r"font-size:\s*([\d.]+)", style):
            size = float(m.group(1))
        elif tag in ("sub", "sup"):
            size *= 0.75
        if m := re.search(r"(?<![-\w])color:\s*(#[0-9a-fA-F]{3,8}|[a-z]+|rgb\([\d, ]+\))", style):
            color = m.group(1)
        elif tag == "font" and a.get("color"):
            color = a["color"]
        self.stack.append((tag, bold or tag in ("b", "strong") or bool(re.search(r"font-weight:\s*(?:bold|[6-9]00)", style)),
                           italic or tag in ("i", "em"), size, color))

    def handle_endtag(self, tag):
        if any(s[0] == tag for s in self.stack[1:]):
            while self.stack.pop()[0] != tag:
                pass
        if tag in self.BLOCKS:
            self.lines.append([])

    def handle_data(self, data):
        for i, part in enumerate(data.split("\n")):
            if i:
                self.lines.append([])
            if text := re.sub(r"\s+", " ", part):
                self.lines[-1].append((text, *self.stack[-1][1:]))


@dataclass
class Cell:
    id: str
    value: str
    style: dict[str, str]
    vertex: bool
    edge: bool
    parent: str
    source: str
    target: str
    x: float = 0.0
    y: float = 0.0
    w: float = 0.0
    h: float = 0.0
    relative: bool = False
    shift: tuple[float, float] = (0.0, 0.0)
    points: list[tuple[float, float]] = field(default_factory=list)
    ends: dict[str, tuple[float, float]] = field(default_factory=dict)
    hidden: bool = False


def _float(v, otherwise: float = 0.0) -> float:
    try:
        x = float(v)
        return x if math.isfinite(x) and abs(x) < 1e6 else otherwise
    except (TypeError, ValueError):
        return otherwise


def _style(text: str) -> dict[str, str]:
    out = {}
    for part in (text or "").split(";"):
        key, eq, value = part.partition("=")
        if key.strip():
            out[key.strip()] = value.strip() if eq else ("1" if key.strip() in ("rounded", "dashed") else "")
    return out


def _model(xml: str):
    """The first page's <mxGraphModel>, its page name, and how many pages there are."""
    from defusedxml import ElementTree
    if len(xml) > MAX_XML:
        raise SpecError("The draw.io file is too large.")
    try:
        top = ElementTree.fromstring(xml.lstrip("\ufeff \r\n\t").encode("utf-8"))
        pages = [top] if top.tag == "mxGraphModel" else list(top.iter("diagram"))
        if not pages:
            raise SpecError("This isn't a draw.io file: it has no page.")
        page = pages[0]
        model = page if page.tag == "mxGraphModel" else page.find("mxGraphModel")
        if model is None and (page.text or "").strip():             # compressed: base64 of deflated, URL-encoded XML
            packed = zlib.decompressobj(-15)
            text = packed.decompress(base64.b64decode((page.text or "").strip()), MAX_XML)
            if packed.unconsumed_tail:
                raise SpecError("The draw.io file is too large.")
            model = ElementTree.fromstring(unquote(text.decode("utf-8")).encode("utf-8"))
    except SpecError:
        raise
    except Exception as e:
        raise SpecError(f"The draw.io file can't be read ({type(e).__name__}).")
    if model is None:
        raise SpecError("The draw.io file is empty.")
    return model, page.get("name") or "", len(pages)


def _cells(model) -> dict[str, Cell]:
    out: dict[str, Cell] = {}
    for item in model.iter():
        if item.tag not in ("mxCell", "object", "UserObject"):
            continue
        cell = item if item.tag == "mxCell" else item.find("mxCell")
        if cell is None or item.tag == "mxCell" and item.get("id") is None:
            continue
        name = item.get("id") or ""
        value = item.get("label") if item.tag != "mxCell" else cell.get("value")
        c = Cell(name, value or "", _style(cell.get("style") or ""), cell.get("vertex") == "1", cell.get("edge") == "1", cell.get("parent") or "",
                 cell.get("source") or "", cell.get("target") or "", hidden=cell.get("visible") == "0")
        g = cell.find("mxGeometry")
        if g is not None:
            c.x, c.y, c.w, c.h = (_float(g.get(k)) for k in ("x", "y", "width", "height"))
            c.relative = g.get("relative") == "1"
            for p in g.iter("mxPoint"):
                at = (_float(p.get("x")), _float(p.get("y")))
                kind = p.get("as")
                if kind in ("sourcePoint", "targetPoint"):
                    c.ends[kind] = at
                elif kind == "offset":
                    c.shift = at
                elif not kind:
                    c.points.append(at)
        out[name] = c
        if len(out) > MAX_CELLS:
            raise SpecError("The draw.io file has too many parts.")
    return out


def _color(style: dict, key: str, otherwise: str) -> str:
    v = style.get(key, otherwise)
    if m := re.match(r"light-dark\(\s*([^,()]+(?:\([^)]*\))?)", v):
        v = m.group(1).strip()
    if v == "none":
        return "none"
    return v if re.fullmatch(r"#[0-9a-fA-F]{3,8}|[a-zA-Z]{3,20}|rgba?\([\d., ]+\)", v) and v not in ("default", "inherit") else otherwise


class Drawing:
    """One page of a draw.io file as SVG."""

    def __init__(self, xml: str):
        model, self.name, pages = _model(xml)
        self.cells = _cells(model)
        self.notes: list[str] = [f"The file has {pages} pages; the first one is drawn."] if pages > 1 else []
        self.unknown: set[str] = set()
        self.out: list[str] = []
        self.box = [math.inf, math.inf, -math.inf, -math.inf]
        self.sizes: list[float] = []
        self.places: dict[str, tuple[float, float, float, float]] = {}
        self.lines: dict[str, list[tuple[float, float]]] = {}
        later = []
        for c in self.cells.values():
            if self._hidden(c):
                continue
            if c.edge:
                self._edge(c)
            elif c.vertex and c.relative and (up := self.cells.get(c.parent)) is not None and up.edge:
                later.append(c)
            elif c.vertex:
                self._vertex(c)
        for c in later:                                        # the labels of lines, once the lines are known
            self._line_label(c)
        if self.unknown:
            self.notes.append(f"Drawn as a plain box: {', '.join(sorted(self.unknown)[:6])}. To keep the shape, export the page from draw.io as PDF and use that file.")

    def _hidden(self, c: Cell) -> bool:
        seen, at = 0, c
        while at and seen < 60:
            if at.hidden:
                return True
            up = self.cells.get(at.parent)
            if up is None or up is at:
                return False
            if up.vertex and up.style.get("collapsed") == "1":
                return True
            at, seen = up, seen + 1
        return False

    def _origin(self, c: Cell) -> tuple[float, float]:
        up, x, y, depth = self.cells.get(c.parent), 0.0, 0.0, 0
        while up is not None and depth < 60:
            if up.vertex:
                r = self._rect(up) if up.relative else (up.x, up.y, 0, 0)
                x, y = x + r[0], y + r[1]
                if up.relative:
                    break
            up, depth = self.cells.get(up.parent), depth + 1
        return x, y

    def _rect(self, c: Cell) -> tuple[float, float, float, float]:
        ox, oy = self._origin(c)
        up = self.cells.get(c.parent)
        if c.relative and up is not None and up.vertex:              # placed as a part of its parent's size
            return ox + c.x * up.w + c.shift[0], oy + c.y * up.h + c.shift[1], c.w, c.h
        return ox + c.x, oy + c.y, c.w, c.h

    def _grow(self, x: float, y: float, pad: float = 0.0) -> None:
        b = self.box
        b[0], b[1], b[2], b[3] = min(b[0], x - pad), min(b[1], y - pad), max(b[2], x + pad), max(b[3], y + pad)

    # ---- boxes ----
    def _vertex(self, c: Cell) -> None:
        x, y, w, h = self.places[c.id] = self._rect(c)
        s = c.style
        first = next(iter(s), "")
        shape = s.get("shape") or (first if not s.get(first) else "")
        if first == "group" or shape == "group":
            return
        if shape == "image" and w > 0 and h > 0 and (found := _is_icon(s.get("image", ""))):
            size = min(w, h)
            self.out.append(f'<path d="{found[0]}" transform="translate({_num(x + (w - size) / 2)} {_num(y + (h - size) / 2)}) scale({size / 24:.4f})" fill="none" '
                            f'stroke="{found[1]}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>')
            self._grow(x, y)
            self._grow(x + w, y + h)
            return
        bare = shape in ("text", "edgeLabel") or first in ("text", "edgeLabel")
        fill, line = _color(s, "fillColor", "none" if bare else "#ffffff"), _color(s, "strokeColor", "none" if bare else "#000000")
        thick = _float(s.get("strokeWidth"), 1.0)
        paint = f'fill="{fill}" stroke="{line}" stroke-width="{_num(thick)}"{self._dash(s, thick)}'
        if s.get("opacity"):
            paint += f' opacity="{_num(min(100, max(0, _float(s["opacity"], 100))) / 100)}"'
        turn = _float(s.get("rotation"))
        spin = f' transform="rotate({_num(turn)} {_num(x + w / 2)} {_num(y + h / 2)})"' if turn else ""
        top = 0.0

        def poly(*pts) -> str:
            return f'<polygon points="{" ".join(f"{_num(x + a * w)},{_num(y + b * h)}" for a, b in pts)}" stroke-linejoin="round" {paint}{spin}/>'
        if bare and fill == line == "none":
            mark = ""
        elif shape in ("ellipse", "doubleEllipse", "circle"):
            mark = f'<ellipse cx="{_num(x + w / 2)}" cy="{_num(y + h / 2)}" rx="{_num(w / 2)}" ry="{_num(h / 2)}" {paint}{spin}/>'
        elif shape in ("rhombus", "decision"):
            mark = poly((0.5, 0), (1, 0.5), (0.5, 1), (0, 0.5))
        elif shape == "triangle":
            mark = poly((0, 0), (1, 0.5), (0, 1))
        elif shape == "hexagon":
            k = min(0.5, (_float(s.get("size"), 0.25) if _float(s.get("size"), 0.25) <= 1 else _float(s.get("size")) / max(w, 1)))
            mark = poly((k, 0), (1 - k, 0), (1, 0.5), (1 - k, 1), (k, 1), (0, 0.5))
        elif shape == "parallelogram":
            k = _float(s.get("size"), 0.2)
            k = min(0.9, k if k <= 1 else k / max(w, 1))
            mark = poly((k, 0), (1, 0), (1 - k, 1), (0, 1))
        elif shape == "trapezoid":
            k = _float(s.get("size"), 0.2)
            k = min(0.5, k if k <= 1 else k / max(w, 1))
            mark = poly((k, 0), (1 - k, 0), (1, 1), (0, 1))
        elif shape in ("cylinder", "cylinder3", "cylinder2", "datastore", "mxgraph.flowchart.database"):
            r = min(_float(s.get("size"), 12 if shape != "cylinder3" else 15), h / 3)
            top = r
            mark = (f'<path d="M{_num(x)},{_num(y + r)} A{_num(w / 2)},{_num(r)} 0 0 1 {_num(x + w)},{_num(y + r)} V{_num(y + h - r)} A{_num(w / 2)},{_num(r)} 0 0 1 '
                    f'{_num(x)},{_num(y + h - r)} Z" {paint}{spin}/><path d="M{_num(x)},{_num(y + r)} A{_num(w / 2)},{_num(r)} 0 0 0 {_num(x + w)},{_num(y + r)}" '
                    f'{re.sub(chr(34).join(("fill=", "[^" + chr(34) + "]*", "")), "fill=" + chr(34) + "none" + chr(34), paint, count=1)}{spin}/>')
        else:
            if shape and shape not in ("rectangle", "rect", "label", "swimlane", "text", "edgeLabel", "rounded", "process", "html", "partialRectangle", "whiteSpace"):
                self.unknown.add(shape.removeprefix("mxgraph."))
            r = 0.0
            if s.get("rounded") == "1":
                arc = _float(s.get("arcSize"), 15.0)
                r = min(w / 2, h / 2, arc / 2 if s.get("absoluteArcSize") == "1" else min(w, h) * min(arc, 50) / 100)
            mark = f'<rect x="{_num(x)}" y="{_num(y)}" width="{_num(w)}" height="{_num(h)}" rx="{_num(r)}" {paint}{spin}/>'
            if shape == "swimlane" or first == "swimlane":
                bar = min(_float(s.get("startSize"), 23.0), h)
                mark = mark.replace(f'fill="{fill}"', f'fill="{_color(s, "swimlaneFillColor", "none")}"', 1)
                mark += f'<rect x="{_num(x)}" y="{_num(y)}" width="{_num(w)}" height="{_num(bar)}" rx="{_num(r)}" {paint}{spin}/>'
                h = bar
            elif shape == "process":
                k = 0.1 * w
                mark += f'<path d="M{_num(x + k)},{_num(y)} V{_num(y + h)} M{_num(x + w - k)},{_num(y)} V{_num(y + h)}" {paint}/>'
        if mark:
            self.out.append(mark)
            for px, py in _turned((x, y, self.places[c.id][2], self.places[c.id][3]), turn):
                self._grow(px, py, thick / 2)
        self._text(c.value, s, x, y + top, w, h - top, spin)

    @staticmethod
    def _dash(s: dict, thick: float) -> str:
        if s.get("dashed") != "1":
            return ""
        pattern = [_float(v) * thick for v in s.get("dashPattern", "3 3").split()[:6]]
        return f' stroke-dasharray="{" ".join(map(_num, pattern))}"' if pattern and all(p >= 0 for p in pattern) and any(pattern) else ""

    # ---- text ----
    def _text(self, value: str, s: dict, x: float, y: float, w: float, h: float, spin: str = "", middle: bool = False) -> None:
        if not value.strip() or s.get("noLabel") == "1":
            return
        kind = int(_float(s.get("fontStyle")))
        ink, size = _color(s, "fontColor", "#000000"), _float(s.get("fontSize"), 12.0)
        if s.get("html") == "1":
            label = _Label(size, ink, bool(kind & 1), bool(kind & 2))
            label.feed(value)
            lines = label.lines
        else:
            lines = [[(t, bool(kind & 1), bool(kind & 2), size, ink)] for t in value.split("\n")]
        while lines and not any(r[0].strip() for r in lines[-1]):
            lines.pop()
        while lines and not any(r[0].strip() for r in lines[0]):
            lines.pop(0)
        around = _float(s.get("spacing"), 2.0) + 2
        left, right, over, under = (around + _float(s.get(f"spacing{k}")) for k in ("Left", "Right", "Top", "Bottom"))
        if s.get("whiteSpace") == "wrap" and not middle:
            lines = [part for line in lines for part in _fold(line, w - left - right)]
        heights = [max((r[3] for r in line), default=size) * 1.2 for line in lines]
        tall = sum(heights)
        align, stand = s.get("align", "center"), s.get("verticalAlign", "middle")
        if s.get("verticalLabelPosition") == "bottom":
            at = y + h + 2
        elif s.get("verticalLabelPosition") == "top":
            at = y - tall - 2
        else:
            at = y + over if stand == "top" else y + h - tall - under if stand == "bottom" else y + (h - tall) / 2 + (over - under) / 2
        back = _color(s, "labelBackgroundColor", "none")
        widest = max(sum(text_width(r[0], r[3], r[1]) for r in line) for line in lines) if lines else 0
        anchor, tx = {"left": ("start", x + left), "right": ("end", x + w - right)}.get(align, ("middle", x + w / 2 + (left - right) / 2))
        begin = tx - {"start": 0, "end": widest, "middle": widest / 2}[anchor]
        if back != "none":
            self.out.append(f'<rect x="{_num(begin - 2)}" y="{_num(at)}" width="{_num(widest + 4)}" height="{_num(tall)}" fill="{back}"/>')
        for line, high in zip(lines, heights):
            biggest = max((r[3] for r in line), default=size)
            spans = "".join(f'<tspan font-size="{_num(z)}" fill="{_color({"c": c}, "c", ink)}"{" font-weight=" + chr(34) + "bold" + chr(34) if b else ""}'
                            f'{" font-style=" + chr(34) + "italic" + chr(34) if i else ""}>{escape(t)}</tspan>' for t, b, i, z, c in line)
            self.out.append(f'<text x="{_num(tx)}" y="{_num(at + high / 2 + biggest * 0.36)}" text-anchor="{anchor}" xml:space="preserve" '
                            f'font-family="{self._family(s)}"{spin}>{spans}</text>')
            at += high
            self.sizes += [r[3] for r in line if r[0].strip()]
        self._grow(begin, at - tall)
        self._grow(begin + widest, at)

    @staticmethod
    def _family(s: dict) -> str:
        name = s.get("fontFamily", "").lower()
        return "TeX Gyre Termes" if re.search(r"times|serif|georgia|garamond", name) and "sans" not in name else \
            "TeX Gyre Cursor" if re.search(r"courier|mono|consol", name) else "TeX Gyre Heros"

    # ---- lines ----
    def _edge(self, c: Cell) -> None:
        s = c.style
        ox, oy = self._origin(c)
        middle = [(x + ox, y + oy) for x, y in c.points]
        ends: list = []
        for name, key in ((c.source, "exit"), (c.target, "entry")):
            box = self._rect(self.cells[name]) if name in self.cells and self.cells[name].vertex else None
            if box and s.get(f"{key}X") and s.get(f"{key}Y"):
                fx, fy = _float(s[f"{key}X"]), _float(s[f"{key}Y"])
                at = (box[0] + fx * box[2] + _float(s.get(f"{key}Dx")), box[1] + fy * box[3] + _float(s.get(f"{key}Dy")))
                side = "h" if fx in (0, 1) and fy not in (0, 1) else "v" if fy in (0, 1) and fx not in (0, 1) else ""
                ends.append((at, side, box, True))
            elif box:
                ends.append(((box[0] + box[2] / 2, box[1] + box[3] / 2), "", box, False))
            else:
                free = c.ends.get("sourcePoint" if key == "exit" else "targetPoint")
                if free is None:
                    return
                ends.append(((free[0] + ox, free[1] + oy), "", None, True))
        square = "orthogonal" in s.get("edgeStyle", "").lower() or s.get("edgeStyle") in ("elbowEdgeStyle", "entityRelationEdgeStyle", "segmentEdgeStyle")
        shapes = [self.cells[n].style if n in self.cells else {} for n in (c.source, c.target)]
        way = _square(ends, middle) if square else _direct(ends, middle, shapes)
        way = _straight([p for i, p in enumerate(way) if i == 0 or p != way[i - 1]]) if len(way) > 1 else way
        if len(way) < 2 or way[0] == way[-1] and len(way) == 2:
            return
        self.lines[c.id] = way
        thick, ink = _float(s.get("strokeWidth"), 1.0), _color(s, "strokeColor", "#000000")
        if ink != "none":
            drawn, heads = list(way), ""
            for end, key, default in ((-1, "end", "classic"), (0, "start", "none")):
                shape = s.get(f"{key}Arrow", default) or default
                if shape == "none":
                    continue
                tip, before = way[end], way[-2 if end else 1]
                far = math.dist(tip, before) or 1
                dx, dy = (tip[0] - before[0]) / far, (tip[1] - before[1]) / far
                size = _float(s.get(f"{key}Size"), 6.0) + thick
                filled = s.get(f"{key}Fill", "1") != "0"
                a, b = ((tip[0] - dx * size + k * dy * size * 0.5, tip[1] - dy * size - k * dx * size * 0.5) for k in (1, -1))
                if shape in ("open", "openThin", "openAsync"):
                    heads += f'<path d="M{_num(a[0])},{_num(a[1])} L{_num(tip[0])},{_num(tip[1])} L{_num(b[0])},{_num(b[1])}" fill="none" stroke="{ink}" stroke-width="{_num(thick)}"/>'
                elif shape in ("oval", "circle"):
                    heads += f'<circle cx="{_num(tip[0])}" cy="{_num(tip[1])}" r="{_num(size / 2)}" fill="{ink if filled else "#ffffff"}" stroke="{ink}"/>'
                else:
                    notch = 0.75 if shape.startswith("classic") else 1.0
                    inner = (tip[0] - dx * size * notch, tip[1] - dy * size * notch)
                    heads += (f'<polygon points="{" ".join(f"{_num(p[0])},{_num(p[1])}" for p in (tip, a, inner, b))}" fill="{ink if filled else "#ffffff"}" stroke="{ink}" '
                              f'stroke-width="{_num(thick * 0.5)}" stroke-linejoin="round"/>')
                    drawn[end] = inner
            path = _path(drawn, _float(s.get("arcSize"), 20.0) / 2 if s.get("rounded") == "1" else 0, s.get("curved") == "1")
            self.out.append(f'<path d="{path}" fill="none" stroke="{ink}" stroke-width="{_num(thick)}"{self._dash(s, thick)}/>{heads}')
            for x, y in way:
                self._grow(x, y, thick / 2 + 3)
        if c.value.strip():
            at = self._along(way, c.x if c.relative else 0.0)
            shift = c.y if c.relative else 0.0
            self._text(c.value, {"labelBackgroundColor": "#ffffff", "fontSize": "11", **s}, at[0] + c.shift[0], at[1] + c.shift[1] + shift, 0, 0, middle=True)

    @staticmethod
    def _along(way: list[tuple[float, float]], where: float) -> tuple[float, float]:
        """A point on the line: -1 its start, 0 its middle, 1 its end."""
        lengths = [math.dist(a, b) for a, b in zip(way, way[1:])]
        left = sum(lengths) * (min(1.0, max(-1.0, where)) + 1) / 2
        for (a, b), n in zip(zip(way, way[1:]), lengths):
            if left <= n and n:
                return a[0] + (b[0] - a[0]) * left / n, a[1] + (b[1] - a[1]) * left / n
            left -= n
        return way[-1]

    def _line_label(self, c: Cell) -> None:
        if way := self.lines.get(c.parent):
            at = self._along(way, c.x)
            self._text(c.value, {"labelBackgroundColor": "#ffffff", "fontSize": "11", **c.style}, at[0] + c.shift[0], at[1] + c.shift[1], 0, 0, middle=True)

    def svg(self) -> tuple[str, float]:
        """(the SVG at its size on the page, the size of its smallest text in points)."""
        if not math.isfinite(self.box[0]):
            raise SpecError("The diagram is empty. Open it in draw.io and add some boxes.")
        x, y = self.box[0] - 1, self.box[1] - 1
        w, h = self.box[2] - x + 1, self.box[3] - y + 1
        limit = WIDTHS.get(self.name.strip().lower().removesuffix(" width"), WIDTHS["full"])
        scale = min(SCALE, limit / w, TALL / h)
        return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{_num(w * scale)}" height="{_num(h * scale)}" viewBox="{_num(x)} {_num(y)} {_num(w)} {_num(h)}">'
                + "".join(self.out) + "</svg>"), min(self.sizes, default=12.0) * scale


def _turned(r: tuple[float, float, float, float], angle: float) -> list[tuple[float, float]]:
    x, y, w, h = r
    cx, cy, a = x + w / 2, y + h / 2, math.radians(angle)
    return [(cx + dx * math.cos(a) - dy * math.sin(a), cy + dx * math.sin(a) + dy * math.cos(a)) for dx in (-w / 2, w / 2) for dy in (-h / 2, h / 2)]


def _fold(line: list[tuple], width: float) -> list[list[tuple]]:
    """A line of runs broken at spaces to fit a width."""
    out: list[list[tuple]] = [[]]
    used = 0.0
    for text, bold, italic, size, color in line:
        for word in re.findall(r"\s*\S+\s*|\s+", text):
            wide = text_width(word.rstrip(), size, bold)
            if out[-1] and used + wide > width + 0.5:
                last = out[-1][-1]
                out[-1][-1] = (last[0].rstrip(), *last[1:])
                out.append([])
                word, used = word.lstrip(), 0.0
            if out[-1] and out[-1][-1][1:] == (bold, italic, size, color):
                out[-1][-1] = (out[-1][-1][0] + word, bold, italic, size, color)
            else:
                out[-1].append((word, bold, italic, size, color))
            used += text_width(word, size, bold)
    if out[-1]:
        out[-1][-1] = (out[-1][-1][0].rstrip(), *out[-1][-1][1:])
    return out


def _clip(box: tuple, style: dict, toward: tuple[float, float]) -> tuple[float, float]:
    """Where the line from a box's middle leaves it."""
    x, y, w, h = box
    cx, cy = x + w / 2, y + h / 2
    dx, dy = toward[0] - cx, toward[1] - cy
    if not dx and not dy or not w or not h:
        return cx, cy
    first = next(iter(style), "")
    shape = style.get("shape") or first
    if shape in ("ellipse", "circle", "doubleEllipse"):
        k = 1 / math.hypot(dx / (w / 2), dy / (h / 2))
    elif shape == "rhombus":
        k = 1 / (abs(dx) / (w / 2) + abs(dy) / (h / 2))
    else:
        k = 1 / max(abs(dx) / (w / 2), abs(dy) / (h / 2))
    return cx + dx * k, cy + dy * k


def _direct(ends: list, middle: list, shapes: list[dict]) -> list[tuple[float, float]]:
    way = [ends[0][0], *middle, ends[1][0]]
    for i, near in ((0, 1), (-1, -2)):
        at, _, box, fixed = ends[i]
        if box and not fixed:
            way[i] = _clip(box, shapes[i], way[near])
    return way


def _square(ends: list, middle: list) -> list[tuple[float, float]]:
    """Horizontal and vertical pieces from one end to the other, through the given points."""
    stops: list = []
    for i, other in ((0, 1), (1, 0)):
        at, side, box, fixed = ends[i]
        if box and not fixed:
            goal = (middle[0] if i == 0 else middle[-1]) if middle else ends[other][0]
            there = ends[other][2] if not middle else None
            x, y, w, h = box
            gx = (there[0], there[0] + there[2]) if there else (goal[0], goal[0])
            gy = (there[1], there[1] + there[3]) if there else (goal[1], goal[1])
            if gx[0] >= x + w or gx[1] <= x:
                low, high = max(y, gy[0]), min(y + h, gy[1])
                level = (low + high) / 2 if low <= high else y + h / 2
                at, side = (x + w if gx[0] >= x + w else x, level), "h"
            else:
                low, high = max(x, gx[0]), min(x + w, gx[1])
                at, side = ((low + high) / 2 if low <= high else x + w / 2, y + h if gy[0] >= y + h else y), "v"
        stops.append((at, side))
    (start, out), (end, into) = stops
    way = [start]
    for i, p in enumerate([*middle, end]):
        a, last = way[-1], i == len(middle)
        if abs(a[0] - p[0]) > 0.5 and abs(a[1] - p[1]) > 0.5:
            first = out if i == 0 else ""
            if last and into and first == into:                      # leaves and arrives the same way: a step in the middle
                way += [((a[0] + p[0]) / 2, a[1]), ((a[0] + p[0]) / 2, p[1])] if into == "h" else [(a[0], (a[1] + p[1]) / 2), (p[0], (a[1] + p[1]) / 2)]
            elif first == "v" or last and into == "h" and not first:
                way.append((a[0], p[1]))
            elif first == "h" or last and into == "v":
                way.append((p[0], a[1]))
            else:
                straight = len(way) > 1 and abs(way[-2][0] - a[0]) < 0.5
                way.append((a[0], p[1]) if straight else (p[0], a[1]))
        way.append(p)
    return way


def _path(way: list[tuple[float, float]], radius: float, curved: bool) -> str:
    out = [f"M{_num(way[0][0])},{_num(way[0][1])}"]
    for i, p in enumerate(way[1:-1], 1):
        a, b = way[i - 1], way[i + 1]
        if curved:
            stop = b if i == len(way) - 2 else ((p[0] + b[0]) / 2, (p[1] + b[1]) / 2)
            out.append(f"Q{_num(p[0])},{_num(p[1])} {_num(stop[0])},{_num(stop[1])}")
            continue
        r1, r2 = min(radius, math.dist(a, p) / 2), min(radius, math.dist(p, b) / 2)
        r = min(r1, r2)
        if r < 0.5:
            out.append(f"L{_num(p[0])},{_num(p[1])}")
            continue
        q1, q2 = ((p[0] + (z[0] - p[0]) * r / math.dist(z, p), p[1] + (z[1] - p[1]) * r / math.dist(z, p)) for z in (a, b))
        out.append(f"L{_num(q1[0])},{_num(q1[1])} Q{_num(p[0])},{_num(p[1])} {_num(q2[0])},{_num(q2[1])}")
    if not curved or len(way) == 2:
        out.append(f"L{_num(way[-1][0])},{_num(way[-1][1])}")
    return " ".join(out)


def draw(xml: str, fmt: str = "pdf") -> tuple[bytes, list[str]]:
    """(the picture as pdf, svg or png, what to tell the author)."""
    made = Drawing(xml)
    svg, small = made.svg()
    if small < SMALL:
        made.notes.append(f"Its smallest text is {small:.1f} pt on the page, too small to read in print.")
    if fmt == "svg":
        return svg.encode("utf-8"), made.notes
    engine = _engine()
    try:
        data = engine.svg_to_png(svg.replace(">", '><rect x="-9999" y="-9999" width="29999" height="29999" fill="#ffffff"/>', 1), scale=3) if fmt == "png" else engine.svg_to_pdf(svg)
    except (ValueError, RuntimeError) as e:
        raise SpecError(f"The diagram can't be drawn: {str(e).splitlines()[0][:300]}")
    return bytes(data), made.notes
