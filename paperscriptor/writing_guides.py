"""Writing guides: house rules for how a paper is written, which the model follows in every step.

A guide is a Markdown file: a "# Title" line, optional "Source:", "Credit:" and "Note:" lines (shown to the author or
kept in the file, never sent to the model), then the rules. Built-in guides
are in paperscriptor/guides; your own go in the guides folder next to runs/ (HOME/guides) and are listed with them."""

import os
import re

from . import config

BUILTIN_DIR = os.path.join(config.PACKAGE_DIR, "guides")
MAX_CHARS = 12_000          # a guide is added to every prompt: rules, not a manual
_ID_RE = re.compile(r"[\w][\w .-]{0,80}")


class GuideError(ValueError):
    """A problem with a guide; the message is shown to the user."""


def user_dir() -> str:
    return os.path.join(config.HOME, "guides")


def _parse(path: str) -> dict:
    with open(path, encoding="utf-8", errors="replace") as f:
        text = f.read().replace("\r\n", "\n")
    lines = text.split("\n")
    title = next((l[2:].strip() for l in lines if l.startswith("# ")), "") or os.path.splitext(os.path.basename(path))[0]
    head: dict = {"source": "", "credit": ""}
    body, i = [], 0
    while i < len(lines):  # header lines (which may run over several lines) are about the guide, not rules
        m = re.match(r"(Source|Credit|Note):\s*(.*)", lines[i])
        if not m or body and any(l.startswith("## ") for l in body):
            if not lines[i].startswith("# "):
                body.append(lines[i])
            i += 1
            continue
        value = [m.group(2)]
        i += 1
        while i < len(lines) and lines[i].strip() and not re.match(r"(Source|Credit|Note):|#", lines[i]):
            value.append(lines[i].strip())
            i += 1
        head[m.group(1).lower()] = " ".join(value).strip()
    return {"title": title, **head, "text": "\n".join(body).strip()}


def list_guides() -> list[dict]:
    """[{id, title, source, credit, builtin}], built-in guides first. Your own guide replaces a built-in one with
    the same file name."""
    found: dict = {}
    for folder, builtin in ((BUILTIN_DIR, True), (user_dir(), False)):
        if not os.path.isdir(folder):
            continue
        for name in sorted(os.listdir(folder), key=str.lower):
            gid = name[:-3]
            if name.lower().endswith(".md") and _ID_RE.fullmatch(gid):
                g = _parse(os.path.join(folder, name))
                if g["text"]:
                    found[gid] = {"id": gid, "title": g["title"], "source": g["source"], "credit": g["credit"], "builtin": builtin}
    return list(found.values())


def guide_text(gid: str) -> str:
    """The rules of a guide, for the prompt. "" for no guide; GuideError for one that doesn't exist."""
    gid = (gid or "").strip()
    if not gid or gid == "none":
        return ""
    if not _ID_RE.fullmatch(gid):
        raise GuideError(f"'{gid}' is not a writing guide.")
    for folder in (user_dir(), BUILTIN_DIR):
        path = os.path.join(folder, gid + ".md")
        if os.path.isfile(path):
            g = _parse(path)
            if len(g["text"]) > MAX_CHARS:
                raise GuideError(f"The writing guide '{g['title']}' is longer than {MAX_CHARS:,} characters. A guide is "
                                 "added to every prompt, so keep it to the rules themselves.")
            return f"{g['title']}\n\n{g['text']}"
    raise GuideError(f"There is no writing guide called '{gid}'. Choose one from the list, or add {gid}.md to "
                     f"{user_dir()}.")
