"""Reading citation commands and bibliography entries: one parser for the writing pipeline, the chat and the checks.

It knows LaTeX's own commands, natbib, biblatex (\\autocite, \\parencite, \\textcite, \\footcite, the lists such as
\\parencites{a}{b}, \\volcite{2}{a}) and \\nocite, including \\nocite{*}. A command it doesn't know but whose name
contains "cite" still counts as a use of its keys, so nothing that may be cited is thrown away; only the commands
it knows are ever rewritten.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass

_COMMAND = re.compile(r"\\([A-Za-z]*[cC]ite[A-Za-z]*)(\*?)(?![A-Za-z])")
_OPTIONS = re.compile(r"(?:\s*\[[^\[\]{}]*(?:\{[^{}]*\}[^\[\]{}]*)*\])*")
_PAIR = re.compile(r"(?:\s*\([^()]*\)){1,2}")
_GROUP = re.compile(r"\s*\{([^{}]*)\}")

# commands of this shape whose argument isn't a list of keys
_NOT_KEYS = {"citestyle", "citetext", "citesetup", "citecolor", "citeindextype", "setcitestyle", "citeprefix", "citesuffix"}
# commands whose keys may be removed when they are not in the bibliography (compared in lower case)
_KNOWN = {
    "cite", "citep", "citet", "citealt", "citealp", "citeauthor", "citefullauthor", "citeyear", "citeyearpar",
    "citenum", "citetitle", "citedate", "citeurl", "nocite", "onlinecite", "shortcite", "shortciteN", "citeonline",
    "parencite", "textcite", "footcite", "footcitetext", "autocite", "smartcite", "supercite", "fullcite",
    "footfullcite", "citetalias", "citepalias", "citea", "citeasnoun", "citen", "citeyearnp", "citeauthorp",
    "cites", "parencites", "textcites", "footcites", "footcitetexts", "autocites", "smartcites", "supercites",
}
_LISTS = {"cites", "parencites", "textcites", "footcites", "footcitetexts", "autocites", "smartcites", "supercites"}
_VOLUME = re.compile(r"^[a-z]*volcite$", re.I)     # \volcite[pre]{volume}[pages]{key}


@dataclass
class Citation:
    """One citation command in a text: its place, and its parts as [options before the keys, keys]."""

    name: str
    start: int
    end: int
    head: str                             # the command and what comes before its first group
    groups: list[tuple[str, list[str]]]
    known: bool

    @property
    def keys(self) -> list[str]:
        return [k for _, keys in self.groups for k in keys]


def _keys(inside: str) -> list[str]:
    return [k.strip() for k in re.sub(r"(?<!\\)%[^\n]*", "", inside).split(",") if k.strip()]


def find(tex: str) -> Iterator[Citation]:
    """Every citation command in the text, in order."""
    for m in _COMMAND.finditer(tex):
        name = m.group(1)
        if name.lower() in _NOT_KEYS:
            continue
        pos, head, groups = m.end(), m.group(0), []
        many = name.lower() in _LISTS
        if many:
            pair = _PAIR.match(tex, pos)
            if pair:
                head, pos = head + pair.group(0), pair.end()
        if _VOLUME.match(name):
            options = _OPTIONS.match(tex, pos)
            volume = _GROUP.match(tex, options.end() if options else pos)
            if not volume:
                continue
            head, pos = head + tex[pos:volume.end()], volume.end()
        while True:
            options = _OPTIONS.match(tex, pos)
            at = options.end() if options else pos
            group = _GROUP.match(tex, at)
            if not group:
                break
            groups.append((tex[pos:at], _keys(group.group(1))))
            pos = group.end()
            if not many:
                break
        if groups:
            known = name.lower() in {k.lower() for k in _KNOWN} or bool(_VOLUME.match(name))
            yield Citation(name, m.start(), pos, head, groups, known)


def keys_in(tex: str) -> set[str]:
    """Every key the text cites ("*" for \\nocite{*})."""
    return {k for c in find(tex) for k in c.keys}


def drop_unknown(tex: str, valid: set[str]) -> tuple[str, set[str]]:
    """Remove the keys that aren't in valid from the citations, and a citation left without keys. A macro's
    argument (#1) and \\nocite{*} stay. Returns (new text, the keys removed)."""
    out, last, dropped, nested = [], 0, set(), False

    def keep(key: str) -> bool:
        return key in valid or key == "*" or "#" in key or "\\" in key

    for c in find(tex):
        bad = {k for k in c.keys if not keep(k)}
        if not c.known or not bad:
            continue
        if c.start < last:            # inside the options of a citation that was just rewritten: next time round
            nested = True
            continue
        dropped |= bad
        groups = [(options, [k for k in keys if keep(k)]) for options, keys in c.groups]
        left = [f"{options}{{{','.join(keys)}}}" for options, keys in groups if keys]
        out += [tex[last:c.start], c.head + "".join(left) if left else ""]
        last = c.end
    text = "".join(out) + tex[last:]
    if nested:
        text, more = drop_unknown(text, valid)
        dropped |= more
    return text, dropped


def rename_keys(tex: str, names: dict[str, str]) -> str:
    """Cite papers by other keys: names {key in the text: key to write}."""
    out, last = [], 0
    for c in find(tex):
        if c.start < last or not set(c.keys) & set(names):
            continue
        groups = [f"{options}{{{','.join(dict.fromkeys(names.get(k, k) for k in keys))}}}" for options, keys in c.groups]
        out += [tex[last:c.start], c.head + "".join(groups)]
        last = c.end
    return "".join(out) + tex[last:]


# --------------------------------------------------------------------------- #
# Bibliography files
# --------------------------------------------------------------------------- #
_ENTRY = re.compile(r"@(\w+)\s*([{(])\s*", re.M)
_SPECIAL = ("comment", "string", "preamble")


@dataclass
class Entry:
    """One @entry of a .bib file. key is "" for @string, @preamble and @comment."""

    kind: str
    key: str
    body: str
    start: int
    end: int


def entries(bib: str) -> list[Entry]:
    """The entries of a .bib file with their places. An entry whose braces don't close ends before the next one."""
    out: list[Entry] = []
    pos = 0
    while True:
        m = _ENTRY.search(bib, pos)
        if not m:
            return out
        depth, end = 1, len(bib)
        nxt = re.compile(r"\n\s*@\w+\s*[{(]").search(bib, m.end())
        closed = False
        for i in range(m.end(), len(bib)):
            ch = bib[i]
            if ch == "\\":
                continue
            if ch == "{" and bib[i - 1] != "\\":
                depth += 1
            elif bib[i - 1] != "\\" and (ch == "}" or (ch == ")" and m.group(2) == "(" and depth == 1)):
                depth -= 1
                if depth == 0:
                    end, closed = i + 1, True
                    break
        if not closed and nxt:
            end = nxt.start()
        inside = bib[m.end():end - 1 if closed else end]
        kind = m.group(1).lower()
        key, _, body = inside.partition(",")
        if kind in _SPECIAL:
            key, body = "", inside
        out.append(Entry(kind, key.strip(), body, m.start(), end))
        pos = max(end, m.end())


def fields(body: str) -> dict[str, str]:
    """{field: value} of an entry's body, in lower case names, without the braces or quotes around each value."""
    out: dict[str, str] = {}
    pos = 0
    name = re.compile(r"\s*,?\s*([A-Za-z][\w-]*)\s*=\s*")
    while True:
        m = name.match(body, pos) or name.search(body, pos)
        if not m:
            return out
        pos, parts = m.end(), []
        while pos < len(body):        # values may be joined with #: "a" # macro # {b}
            start = pos
            if body[pos] in "{\"":
                quote, depth = body[pos] == '"', 0
                for pos in range(start, len(body)):
                    ch = body[pos]
                    if body[pos - 1] == "\\" and pos > start:
                        continue
                    depth += (ch == "{") - (ch == "}")
                    if (quote and ch == '"' and pos > start and depth == 0) or (not quote and depth == 0):
                        break
                parts.append(body[start + 1:pos])
                pos += 1
            else:
                bare = re.compile(r"[^,#\n}]*").match(body, pos)
                parts.append(bare.group(0).strip() if bare else "")
                pos = bare.end() if bare else pos + 1
            joined = re.compile(r"\s*#\s*").match(body, pos)
            if not joined:
                break
            pos = joined.end()
        out.setdefault(m.group(1).lower(), re.sub(r"\s+", " ", " ".join(parts)).strip())


_LINKS = ("crossref", "xref", "xdata", "related", "entryset")


def prune(bib: str, tex: str) -> tuple[str, int]:
    """Keep the entries the text uses. Returns (new bib, number removed). An entry stays whenever its use is
    uncertain: \\nocite{*}, a key that appears in the text outside a citation command this parser knows (a macro of
    the template), an entry another one refers to, @string and @preamble."""
    items = entries(bib)
    cited = keys_in(tex)
    if "*" in cited or not items:
        return bib, 0
    used = set()
    for e in items:
        names = [e.key, *_keys(fields(e.body).get("ids", ""))] if e.key else []
        if any(n in cited or re.search(rf"(?<![\w:.+/-]){re.escape(n)}(?![\w:+/-])", tex) for n in names):
            used.add(e.key)
    size = -1
    while size != len(used):          # follow crossref and similar fields to the entries they need
        size = len(used)
        for e in items:
            if e.key in used:
                values = fields(e.body)
                used.update(k for link in _LINKS for k in _keys(values.get(link, "")))
    keep = [bib[e.start:e.end].strip() + "\n" for e in items if not e.key or e.key in used]
    return "\n".join(keep), len(items) - len(keep)


def drop_entries(bib: str, wanted: Callable[[Entry], str | None]) -> str:
    """Rewrite a .bib file entry by entry: wanted(entry) gives the entry's new text, or None to remove it."""
    out, last = [], 0
    for e in entries(bib):
        text = wanted(e)
        out.append(bib[last:e.start])
        last = e.end
        if text is None:
            while last < len(bib) and bib[last] in " \t\n":
                last += 1
        else:
            out.append(text)
    return "".join(out) + bib[last:]
