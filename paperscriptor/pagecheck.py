"""What a finished PDF shows, against a venue's numbers: pages of main text, the font and size of the text, and text or
pictures that stick out of their column. Some styles tell LaTeX not to report that (CVPR's allows 1 cm)."""

import re
from collections import Counter
from dataclasses import dataclass

from .pdfmeasure import Picture, Text

IN = 72.0
STICKS_OUT = 5.0     # points (under 2 mm can't be seen)
FAMILIES = (("Times", r"NimbusRom|Termes|TimesNewRoman|^Times|STIX"), ("Computer Modern", r"^CM|^SF|^LM|LatinModern"),
            ("Helvetica", r"NimbusSan|Heros|Helvetica|Arial"), ("Palatino", r"Palla|Pagella|Palatino"))
END_OF_TEXT = {"references", "bibliography", "literature cited"}


@dataclass
class Line:
    page: int
    x0: float
    x1: float
    y: float
    size: float
    font: str
    text: str


def family(font: str) -> str:
    return next((name for name, rx in FAMILIES if re.search(rx, font)), font)


def tex_points(size: float) -> int:
    return round(size * 72.27 / 72)


def lines(texts: list[Text], gap: float = 12.0) -> list[Line]:
    """Pieces of text on the same baseline joined into lines. gap is less than the space between two columns."""
    out: list[Line] = []
    for t in sorted(texts, key=lambda t: (t.page, round(t.y), t.x0)):
        last = out[-1] if out else None
        if last and last.page == t.page and abs(last.y - t.y) < 2 and -2 <= t.x0 - last.x1 < gap:
            last.text += (" " if t.x0 - last.x1 > 0.15 * t.size else "") + t.text
            last.x1 = max(last.x1, t.x1)
            last.size = max(last.size, t.size)
        else:
            out.append(Line(t.page, t.x0, t.x1, t.y, t.size, t.font, t.text))
    return out


def body_style(texts: list[Text]) -> tuple[str, int]:
    """(font family, size in TeX points) of most of the text."""
    count: Counter = Counter()
    for t in texts:
        count[(family(t.font), tex_points(t.size))] += len(t.text)
    return count.most_common(1)[0][0] if count else ("", 0)


def main_pages(texts: list[Text], pictures: list[Picture], columns: list | None, not_counted=()) -> int | None:
    """Pages of main text: up to the reference list, or to a section that doesn't count and stands right before it.
    None when the PDF has no reference list to end at."""
    all_lines = lines(texts)
    size = body_style(texts)[1]
    edges = [c[0] * IN for c in columns] if columns else [0.0]

    def column(x):
        return max((i for i, e in enumerate(edges) if x >= e - 20), default=0)
    order = sorted(all_lines, key=lambda a: (a.page, column(a.x0), a.y))
    heads: dict[str, int] = {}
    for i, one in enumerate(order):
        name = re.sub(r"^[\dA-Z]{0,2}[.\s]+(?=\w)", "", one.text).strip().strip(".:").lower()
        name = re.sub(r"^(\w)\s(?=\w)", r"\1", name)     # small capitals: "R EFERENCES"
        if tex_points(one.size) >= size and (name in END_OF_TEXT or name in not_counted):
            heads.setdefault("end" if name in END_OF_TEXT else name, i)
    if "end" not in heads:
        return None
    # statements that don't count, when they stand between the last section and the references
    at = min([i for name, i in heads.items() if name == "end" or order[i].page >= order[heads["end"]].page - 2])
    head = order[at]
    first = min((a.y for a in all_lines if a.page == head.page and tex_points(a.size) == size), default=0)
    starts_page = column(head.x0) == 0 and head.y <= first + 4 and not any(
        p.page == head.page and p.bottom < head.y for p in pictures)
    return head.page - 1 if starts_page else head.page


def sticking_out(texts: list[Text], columns: list) -> list[tuple[int, float, float, float]]:
    """[(page, x, y, by)] in points: lines that start in a column and end past its right edge. The caller leaves out what
    is meant to span both columns. Running headers, the same line at the same height of most pages, aren't body text."""
    edges = [(a * IN, b * IN) for a, b in columns]
    out = []
    found = lines(texts)

    def place(line):
        return round(line.y), re.sub(r"\d+", "", line.text)
    repeats, pages = Counter(place(line) for line in found), len({line.page for line in found})
    for line in found:
        if pages > 1 and repeats[place(line)] > pages / 2:
            continue
        for a, b in edges:
            if a - 3 <= line.x0 < b - 3 and line.x1 > b + STICKS_OUT:
                out.append((line.page, line.x0, line.y - line.size / 3, line.x1 - b))
                break
    return out
