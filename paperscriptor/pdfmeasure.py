"""What a PDF really shows, measured from its drawing commands: every piece of text with its font, size and place, and
every picture with its box. Units are PostScript points (72 per inch),
measured from the top left corner of the page."""
import logging
import re
from dataclasses import dataclass

from pypdf import PdfReader
from pypdf.generic import ContentStream

logging.getLogger("pypdf").setLevel(logging.CRITICAL)     # its remarks on odd but readable PDFs


@dataclass
class Text:
    page: int
    x0: float
    x1: float
    y: float      # baseline, from the top of the page
    size: float
    font: str
    text: str


@dataclass
class Picture:
    page: int
    x0: float
    x1: float
    top: float
    bottom: float


def _mul(a, b):
    return (a[0] * b[0] + a[1] * b[2], a[0] * b[1] + a[1] * b[3], a[2] * b[0] + a[3] * b[2], a[2] * b[1] + a[3] * b[3],
            a[4] * b[0] + a[5] * b[2] + b[4], a[4] * b[1] + a[5] * b[3] + b[5])


class _Font:
    """Glyph widths and characters of one font: simple fonts (pdfTeX) and CID fonts (Tectonic)."""

    def __init__(self, obj):
        self.name = str(obj.get("/BaseFont", "?")).lstrip("/").split("+")[-1]
        self.cid = obj.get("/Subtype") == "/Type0"
        self.widths, self.default, self.chars = {}, 0.0, {}
        if self.cid:
            d = obj["/DescendantFonts"].get_object()[0].get_object()
            self.default = float(d.get("/DW", 1000))
            w = d["/W"].get_object() if "/W" in d else []
            i = 0
            while i < len(w):
                first, second = int(w[i]), w[i + 1].get_object()
                if isinstance(second, list):
                    self.widths.update({first + k: float(v) for k, v in enumerate(second)})
                    i += 2
                else:
                    self.widths.update({c: float(w[i + 2]) for c in range(first, int(second) + 1)})
                    i += 3
        elif "/Widths" in obj:
            first = int(obj["/FirstChar"])
            self.widths = {first + k: float(v.get_object()) for k, v in enumerate(obj["/Widths"].get_object())}
        self.scale = float(obj["/FontMatrix"][0]) if obj.get("/Subtype") == "/Type3" else 0.001
        if "/ToUnicode" in obj:
            self._to_unicode(obj["/ToUnicode"].get_object().get_data().decode("latin-1"))

    def _to_unicode(self, cmap):
        def text(h):
            return bytes.fromhex(h).decode("utf-16-be", "replace")
        for block in re.findall(r"beginbfchar(.*?)endbfchar", cmap, re.S):
            for a, b in re.findall(r"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>", block):
                self.chars[int(a, 16)] = text(b)
        for block in re.findall(r"beginbfrange(.*?)endbfrange", cmap, re.S):
            for a, b, c in re.findall(r"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>", block):
                for k in range(int(a, 16), int(b, 16) + 1):
                    self.chars[k] = text(f"{int(c, 16) + k - int(a, 16):0{len(c)}X}")

    def codes(self, raw):
        return [raw[i] * 256 + raw[i + 1] for i in range(0, len(raw) - 1, 2)] if self.cid else list(raw)

    def char(self, code):
        return self.chars.get(code) or (chr(code) if not self.cid and 32 <= code < 127 else "\ufffd")


def _raw(s):
    return bytes(getattr(s, "original_bytes", s if isinstance(s, bytes) else str(s).encode("latin-1", "replace")))


def _walk(reader, content, resources, ctm, page, height, texts, pictures, fonts, depth=0):
    state, stack = {"ctm": ctm, "font": None, "size": 0.0, "tc": 0.0, "tw": 0.0, "tz": 1.0, "tl": 0.0, "rise": 0.0}, []
    tm = tlm = (1, 0, 0, 1, 0, 0)

    def show(raw):
        nonlocal tm
        f, size = state["font"], state["size"]
        if f is None:
            return
        start, chars, end = _mul(tm, state["ctm"]), [], 0.0
        for code in f.codes(raw):
            ch = f.char(code)
            adv = f.widths.get(code, f.default) * f.scale * size
            if ch.strip():
                end = adv
                chars.append(ch)
                box = _mul((1, 0, 0, 1, adv * state["tz"], 0), _mul(tm, state["ctm"]))
                end = box[4]
            else:
                chars.append(" ")
            adv += state["tc"] + (state["tw"] if code == 32 and not f.cid else 0)
            tm = _mul((1, 0, 0, 1, adv * state["tz"], 0), tm)
        if "".join(chars).strip() and abs(start[1]) < 1e-3:  # level text only (not a rotated axis label or stamp)
            texts.append(Text(page, start[4], end, height - start[5], abs(size * start[3]), f.name, "".join(chars)))

    for args, op in content.operations:
        op = op.decode() if isinstance(op, bytes) else op
        if op == "q":
            stack.append(dict(state))
        elif op == "Q" and stack:
            state = stack.pop()
        elif op == "cm":
            state["ctm"] = _mul(tuple(float(a) for a in args), state["ctm"])
        elif op == "BT":
            tm = tlm = (1, 0, 0, 1, 0, 0)
        elif op == "Tf":
            ref = resources["/Font"][args[0]].get_object()
            key = id(ref)
            fonts.setdefault(key, _Font(ref))
            state["font"], state["size"] = fonts[key], float(args[1])
        elif op in ("Tc", "Tw", "TL", "Ts"):
            state[{"Tc": "tc", "Tw": "tw", "TL": "tl", "Ts": "rise"}[op]] = float(args[0])
        elif op == "Tz":
            state["tz"] = float(args[0]) / 100
        elif op in ("Td", "TD"):
            if op == "TD":
                state["tl"] = -float(args[1])
            tm = tlm = _mul((1, 0, 0, 1, float(args[0]), float(args[1])), tlm)
        elif op == "Tm":
            tm = tlm = tuple(float(a) for a in args)
        elif op == "T*":
            tm = tlm = _mul((1, 0, 0, 1, 0, -state["tl"]), tlm)
        elif op == "Tj":
            show(_raw(args[0]))
        elif op == "TJ":
            for a in args[0]:
                if isinstance(a, (int, float)) or hasattr(a, "as_numeric"):
                    tm = _mul((1, 0, 0, 1, -float(a) / 1000 * state["size"] * state["tz"], 0), tm)
                else:
                    show(_raw(a))
        elif op == "Do":
            x = resources["/XObject"][args[0]].get_object()
            m = state["ctm"]
            if x["/Subtype"] == "/Image":
                box = (0, 0, 1, 1)
            else:
                m = _mul(tuple(float(v) for v in x.get("/Matrix", (1, 0, 0, 1, 0, 0))), m)
                box = tuple(float(v) for v in x["/BBox"])
            xs = [box[i] * m[0] + box[j] * m[2] + m[4] for i in (0, 2) for j in (1, 3)]
            ys = [box[i] * m[1] + box[j] * m[3] + m[5] for i in (0, 2) for j in (1, 3)]
            pictures.append(Picture(page, min(xs), max(xs), height - max(ys), height - min(ys)))


def measure(path):
    """(page width, page height, [Text], [Picture])"""
    reader = PdfReader(path)
    texts, pictures, fonts = [], [], {}
    width = height = 0.0
    for n, page in enumerate(reader.pages, 1):
        x0, y0, x1, y1 = (float(v) for v in page.mediabox)
        width, height = x1 - x0, y1 - y0
        content = page.get_contents()
        if content is not None:
            _walk(reader, ContentStream(content, reader), page["/Resources"].get_object(), (1, 0, 0, 1, -x0, -y0), n,
                  height, texts, pictures, fonts)
    return width, height, texts, pictures
