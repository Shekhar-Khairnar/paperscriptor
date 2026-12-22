"""Which references a chat edit may add or change.

A model can write a perfect looking entry for a paper that doesn't exist. So a new entry (in a .bib file or as an
inline \\bibitem) stays only when it is a verified paper, or when it comes from the author: the title, an author and
the year stand together in the request, an attachment or the project's files. The details of an entry that is already
there change only to words the author, the entry itself or the verified record gives.
"""

import re
import unicodedata

from .. import citations

BIBITEM_RE = re.compile(r"\\bibitem\s*(?:\[(?:[^\[\]{}]|\{(?:[^{}]|\{[^{}]*\})*\})*\])?\s*\{([^}]+)\}")
_ITEM_END_RE = re.compile(r"\\bibitem\b|\\end\s*\{thebibliography\}|\\end\s*\{document\}")
_CHECKED = ("title", "author", "year", "date", "journal", "journaltitle", "booktitle", "volume", "number", "pages",
            "doi", "eprint")
_ACCENT_RE = re.compile(r"\\(?:[\"'`^~=.]|[uvHtcdbkr](?![A-Za-z]))\s*\{?\\?([A-Za-z])\}?")
_LIGATURES = {"\\ss": "ss", "\\o": "o", "\\O": "O", "\\l": "l", "\\L": "L", "\\ae": "ae", "\\AE": "AE", "\\aa": "a",
              "\\AA": "A", "\\oe": "oe", "\\i": "i", "\\j": "j"}
_LIGATURE_RE = re.compile("(?:" + "|".join(map(re.escape, sorted(_LIGATURES, key=len, reverse=True))) + r")(?![A-Za-z])")
WINDOW = 600          # an author's own reference has its title, authors and year this close together (characters)


def words(text: str) -> list[str]:
    """The words of a text for comparing: no LaTeX commands, accents, braces, upper case or punctuation."""
    text = _ACCENT_RE.sub(r"\1", text or "")
    text = _LIGATURE_RE.sub(lambda m: _LIGATURES[m.group(0)], text)
    text = re.sub(r"\\[A-Za-z]+\*?", " ", text)
    text = text.replace("{", "").replace("}", "").replace("\\", "").replace("ß", "ss").replace("ø", "o").replace("ł", "l")
    text = "".join(ch for ch in unicodedata.normalize("NFKD", text) if not unicodedata.combining(ch))
    return re.findall(r"[^\W_]+", text.lower())


def _surnames(author: str) -> set[str]:
    out = set()
    for name in re.split(r"\s+and\s+", re.sub(r"\s+", " ", author)):
        last = name.split(",")[0] if "," in name else name.split(" ")[-1] if not name.startswith("{") else name
        got = [w for w in words(last) if len(w) > 1]
        if got and got != ["others"]:
            out.add(got[-1])
    return out


class RefCheck:
    """old: the project's text files before the request. given: what the author sent with it (request, selection,
    attachments). sources: the rest of the author's material (notes, documents)."""

    def __init__(self, old: dict, given: str = "", sources: str = ""):
        self.old = old
        self.said = " ".join(words(given))
        self.given = set(self.said.split())
        self.material = " " + " ".join(words("\n\n".join([given, sources, *old.values()]))) + " "
        self.known: dict[str, list[dict]] = {}      # key -> the fields of each entry that is trusted
        self.text: dict[str, str] = {}              # key -> an existing entry as it was written
        self.items: dict[str, list[str]] = {}       # key -> the words of each existing \bibitem
        for rel, text in old.items():
            if rel.lower().endswith(".bib"):
                self.trust(text)
            elif rel.lower().endswith(".tex"):
                for key, body, _, _ in _bibitems(text):
                    self.items.setdefault(key, []).append(" ".join(words(body)))

    def trust(self, bib: str) -> None:
        """Entries that are fine as they are: the project's own, or made from a verified record."""
        for e in citations.entries(bib):
            if e.key:
                self.known.setdefault(e.key, []).append(citations.fields(e.body))
                self.text.setdefault(e.key, bib[e.start:e.end])

    def _supplied(self, title: str, surnames: set[str], year: str, material: str = "") -> bool:
        """The author gave this reference: its title with one of its authors and its year next to it."""
        material = material or self.material
        wanted = " ".join(words(title))
        if len(wanted) < 4:
            return False
        at = material.find(f" {wanted} ")
        while at >= 0:
            near = set(material[max(0, at - WINDOW):at + len(wanted) + WINDOW].split())
            if (not year or year in near) and (not surnames or surnames & near) and (year or surnames):
                return True
            at = material.find(f" {wanted} ", at + 1)
        return False

    def _entry_ok(self, values: dict, key: str = "") -> bool:
        """The author gave this entry. When the paper lists its key as a \\bibitem, it has to be that reference."""
        if key in self.items:
            return any(self._entry_ok_in(values, f" {item} {self.said} ") for item in self.items[key])
        return self._entry_ok_in(values, self.material)

    def _entry_ok_in(self, values: dict, material: str) -> bool:
        year = re.search(r"\d{4}", values.get("year") or values.get("date") or "")
        return self._supplied(values.get("title", ""), _surnames(values.get("author") or values.get("editor") or ""),
                              year.group(0) if year else "", material)

    def _changed(self, key: str, values: dict) -> list[str]:
        """The checked fields of a known entry that say something nobody gave."""
        best = None
        for before in self.known[key]:
            allowed = {w for v in before.values() for w in words(v)} | self.given | {"and", "others"}
            bad = [f for f in _CHECKED if f in values
                   and not {w for w in words(values[f]) if len(w) > 1 or w.isdigit()} <= allowed]
            if best is None or len(bad) < len(best):
                best = bad
        return best or []

    def clean(self, files: dict) -> tuple[dict, list[dict], list[str]]:
        """Take out of these files the references nobody verified or gave. Returns (files, removed entries as
        {key, title, year, path}, keys whose changed details were put back)."""
        files, removed, kept = dict(files), [], []
        for rel, text in list(files.items()):
            if text == self.old.get(rel):
                continue
            if rel.lower().endswith(".bib"):
                def wanted(e, text=text, rel=rel):
                    source = text[e.start:e.end]
                    if not e.key:
                        return source
                    values = citations.fields(e.body)
                    if e.key in self.known:
                        if self._changed(e.key, values) and not self._entry_ok(values):
                            kept.append(e.key)
                            return self.text[e.key]
                        return source
                    if self._entry_ok(values, e.key):
                        return source
                    year = re.search(r"\d{4}", values.get("year") or values.get("date") or "")
                    # no title for a key that is a \bibitem: looked up, the paper found would take over its citations
                    title = "" if e.key in self.items else re.sub(r"[{}]", "", values.get("title", ""))
                    removed.append({"key": e.key, "title": title, "path": rel,
                                    "year": int(year.group(0)) if year else None})
                    return None
                files[rel] = citations.drop_entries(text, wanted)
            elif rel.lower().endswith(".tex") and "\\bibitem" in text:
                for key, body, start, end in reversed(_bibitems(text)):
                    if not self._item_ok(key, body):
                        removed.append({"key": key, "title": "", "path": rel, "year": None})
                        text = text[:start] + text[end:]
                files[rel] = text
        return files, removed, kept

    def _item_ok(self, key: str, body: str) -> bool:
        said = " ".join(words(body))
        year = re.search(r"\b(?:19|20)\d\d\b", body)
        have = set(said.split())
        if said in self.items.get(key, []):
            return True
        for before in self.known.get(key, []):   # an entry of the .bib file written out by hand
            title = " ".join(words(before.get("title", "")))
            names = _surnames(before.get("author", ""))
            if title and f" {title} " in f" {said} " and (not names or names & have):
                return True
        if any(set(said.split()) <= set(old.split()) | self.given for old in self.items.get(key, [])):
            return True
        # the title is the longest part between full stops or \newblock that the author's material also has
        parts = re.split(r"\\newblock\b|(?<=[a-z)}\d])[.?!](?=\s|\})|``|''", body)
        for part in parts:
            if len(words(part)) >= 3 and self._supplied(part, have - set(words(part)), year.group(0) if year else ""):
                return True
        return False


def _bibitems(tex: str) -> list[tuple[str, str, int, int]]:
    """[(key, text, start, end)] of every \\bibitem."""
    out = []
    for m in BIBITEM_RE.finditer(tex):
        stop = _ITEM_END_RE.search(tex, m.end())
        end = stop.start() if stop else len(tex)
        out.append((m.group(1).strip(), tex[m.end():end], m.start(), end))
    return out
