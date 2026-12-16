"""LaTeX venue references for chat edits, including imported projects."""

import os
import re

from .. import config
from .project import _read, _template_name


def _code(tex: str) -> str:
    return re.sub(r"(?<!\\)%[^\n]*", "", tex)


def detect(tex: str) -> str:
    """Only identify formats with a distinctive class or package, never from a citation."""
    preamble = _code(tex).split(r"\begin{document}", 1)[0]
    if re.search(r"\\documentclass\s*\[[^]]*\bsn-nature\b[^]]*\]\s*\{sn-jnl\}", preamble):
        return "nature"
    packages = re.findall(r"\\usepackage\s*(?:\[[^]]*\])?\s*\{([^}]+)\}", preamble)
    names = {p.strip() for group in packages for p in group.split(",")}
    if "iclr2025_conference" in names:
        return "iclr2025"
    if "cvpr" in names and re.search(r"\\def\s*\\confYear\s*\{2025\}", preamble):
        return "cvpr2025"
    return ""


def current(run: str, tex: str) -> str:
    saved = _template_name(run)
    if saved == "template_src":
        return saved
    return detect(tex) or saved


_FORMAT = re.compile(r"\b(?:format\w*|reformat\w*|convert|adapt|restyle|conform|comply|template|"
                     r"guidelines?|submission|style|layout|venue|conference|journal)\b", re.I)
_EDIT = re.compile(r"^(?:(?:can|could|would) you |please |kindly |i want you to )*"
                   r"(?:format|reformat|convert|adapt|restyle|apply|make|update|edit|change|revise|"
                   r"fix|adjust|follow|use|prepare|switch|rewrite)\b", re.I)


def format_edit(message: str) -> bool:
    """A direct editing instruction, as opposed to a request for advice."""
    return bool(_EDIT.search(message) and (_FORMAT.search(message) or re.search(r"\b(?:iclr|cvpr)(?:20\d\d)?\b", message, re.I))
                and not re.search(r"\b(?:explain|suggest|advise|without editing|do not edit|don't edit)\b", message, re.I))


def target(message: str) -> str:
    """Identify a requested built-in kit. Never substitute 2025 for a different year."""
    if not _FORMAT.search(message) and not format_edit(message):
        return ""
    found = set()
    for match in re.finditer(r"\b(iclr|cvpr)(?:[ -]?(20\d\d))?\b", message, re.I):
        found.add(match[1].lower() + (match[2] or "2025"))
    if re.search(r"\bnature(?=[ -]+(?:article|format|style|template|journal|submission|guidelines?)\b|[.,!?]|$)", message, re.I):
        found.add("nature")
    return found.pop() if len(found) == 1 else ""


def reference(run: str, tex: str, message: str) -> str:
    name = target(message) or current(run, tex)
    if name == "template_src":
        folder = os.path.join(run, name)
    elif name in config.TEMPLATE_LABELS:
        folder = os.path.join(config.TEMPLATES_DIR, name)
    else:
        return ""
    guide = _read(os.path.join(folder, "guidelines.md"), 20_000)
    template = _read(os.path.join(folder, "template.tex"), 12_000)
    parts = []
    if guide.strip():
        parts.append(f"--- VENUE GUIDELINES ---\n{guide}")
    if template.strip():
        parts.append("--- VENUE TEMPLATE (format reference only, never copy sample content or identifiers) ---\n"
                     + template)
    if parts and name in config.TEMPLATE_LABELS and format_edit(message):
        parts.append("For this format the editor supplies missing bundled style files when the main document "
                     "uses the template. Do not recreate the style files or replace the author's bibliography.")
    return "\n\n".join(parts)


_SUPPORT = {
    "nature": ("sn-jnl.cls", "sn-nature.bst"),
    "iclr2025": ("iclr2025_conference.sty", "iclr2025_conference.bst", "natbib.sty", "fancyhdr.sty"),
    "cvpr2025": ("cvpr.sty", "ieeenat_fullname.bst"),
}


def check_format(name: str, tex: str) -> str:
    """Report observable mismatches independently of the model's summary."""
    if name not in _SUPPORT:
        return ""
    label = config.TEMPLATE_LABELS[name]
    if detect(tex) != name:
        return f"I couldn't verify the {label} class or package in the main file. Check its preamble."
    code = _code(tex)
    if name == "cvpr2025" and not re.search(r"\\documentclass\s*\[[^]]*\btwocolumn\b", code):
        return "The CVPR 2025 template specifies twocolumn. That option is missing from the document class."
    if name == "nature" and re.search(r"\\(?:bibliographystyle|input|include)\s*\{", code):
        return ("The Nature template expects a single manuscript file and sets its own bibliography style. "
                "Check the remaining input, include or bibliographystyle commands.")
    return ""


def support_files(name: str, tex: str, existing: set) -> dict[str, str]:
    """Stage dependencies only for a document that actually adopted the requested format."""
    if not name or name != detect(tex):
        return {}
    names = list(_SUPPORT[name])
    for rel in {"iclr2025": ["math_commands"], "cvpr2025": ["preamble"]}.get(name, []):
        if re.search(r"\\input\s*\{" + rel + r"(?:\.tex)?\}", _code(tex)):
            names.append(rel + ".tex")
    present = {p.casefold() for p in existing}
    return {p: _read(os.path.join(config.TEMPLATES_DIR, name, p)) for p in names if p.casefold() not in present}
