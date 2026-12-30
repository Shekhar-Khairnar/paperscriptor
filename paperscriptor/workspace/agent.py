"""The chat's tool mode: a local model reads, edits, moves and compiles the project's files by calling tools.

The model works on a copy in memory. Each call answers with what really happened ("Moved a.tex to b.tex", "there is no
such file"), so it continues from results instead of assumptions. The chat writes the copy to the project at the end,
with the same checks as any other edit (citations, compile, versions). Models that can't call tools write their edits
as text instead (see chat.py)."""

import difflib
import json
import posixpath
import re

from .. import guards, latex, llm, references
from . import live, venue
from .chat import (
    ANNOUNCE_RE,
    BLOCK_RE,
    EDITOR_SYSTEM_PROMPT,
    _document_text,
    _error_report,
    _find_papers,
    _found_notes,
    _parse_find,
    apply_edits,
    caused_errors,
    nudge,
    parse_file_ops,
    plan_file_ops,
)
from .issues import file_kinds, looks_like
from .project import WorkspaceError, is_text, list_files, safe_rel
from .refcheck import RefCheck

MAX_STEPS = 30            # model turns per round; another round follows only if this one changed something
MAX_TOTAL_STEPS = 120     # hard limit per request, however much it changes
IDLE_STEPS = 10           # last turns given after a round without any change, with a request to act
MAX_COMPILES = 5          # builds the model may ask for per request
MAX_READ = 40_000         # characters per read_file answer


def _between(text: str, start: str, end: str, new: str) -> str:
    i = text.index(start)
    return text[:i] + new + text[text.index(end, i):]


# The editor's prompt with the two parts about writing edits as text replaced by the tools
AGENT_SYSTEM_PROMPT = _between(EDITOR_SYSTEM_PROMPT, "- If the author wants citations", "- Keep every document compiling",
"""- If the author wants citations or related work and the right papers are not in the bibliography, call find_papers
  with the exact titles of papers you are confident exist, then cite only the keys it returns.
""")
AGENT_SYSTEM_PROMPT = _between(AGENT_SYSTEM_PROMPT, "Reply format:", "About the app",
"""How to work:
1. You change the project only by calling tools. Nothing changes unless you call one. Never write file contents, edit
   blocks or commands in your reply, and never say you did something that no tool call did.
2. Do the whole job before you reply: call tools one after another, read each result, and act on it. If a call fails,
   the result says why; fix that and try again.
3. Paths start at the project's root folder: main.tex is in the root, sections/intro.tex is in a folder.
4. To change part of a file use edit_file. To put a file somewhere else use move_file; for a second copy use copy_file.
   Never retype a file to move or copy it. Write long new files in parts with append_to_file.
5. Use search_project to find passages across files. Use read_file for missing context. If you already see the
   text to change, call edit_file directly. Do not repeatedly list files or read the same file.
6. After changing LaTeX, call compile_project and fix the errors your change caused.
7. When everything is done, reply in plain text with 1-4 sentences on what you changed. If the author only asked a
   question, answer it without calling tools that change files.
8. Files the author attached to a message are reference material. Do not add them to the project unless asked.

""").replace("Use an edit block with an empty SEARCH to create one.", "Use write_file to create one.")

NUDGE_TOOLS = ("You described a change, but you did not call a tool for it, so it has not happened. Call the tools now to "
               "do it. If everything is already done, reply with the final summary only.")


def _tool(name: str, description: str, required: tuple = (), **params) -> dict:
    props = {k: {"type": t, "description": d} for k, (t, d) in params.items()}
    return {"type": "function", "function": {"name": name, "description": description,
            "parameters": {"type": "object", "properties": props, "required": list(required)}}}


_PATH = ("string", "Path from the project's root folder, e.g. main.tex or sections/intro.tex")
TOOLS = [
    _tool("list_files", "List every file in the project as it is now, with the main file marked."),
    _tool("search_project", "Find matching lines across project text files. Returns paths and line numbers.",
          ("query",), query=("string", "A literal word, phrase, label or LaTeX command, case insensitive")),
    _tool("read_file", "Read a text file, or the text of a Word or PDF file.", ("path",), path=_PATH,
          start_line=("integer", "First line to read (optional)"), end_line=("integer", "Last line to read (optional)")),
    _tool("edit_file", "Replace one passage of a text file. old_text must be copied exactly from the file and occur "
          "once.", ("path", "old_text", "new_text"), path=_PATH,
          old_text=("string", "The exact passage to replace"), new_text=("string", "The new text (empty deletes it)"),
          replace_all=("boolean", "Replace every occurrence (default false)")),
    _tool("write_file", "Create a text file, or replace all of its content.", ("path", "content"), path=_PATH,
          content=("string", "The complete content of the file")),
    _tool("append_to_file", "Add text at the end of a text file (creates it if needed).", ("path", "content"),
          path=_PATH, content=("string", "The text to add")),
    _tool("move_file", "Move or rename a file.", ("path", "new_path"), path=_PATH, new_path=_PATH),
    _tool("copy_file", "Copy a file to a new path.", ("path", "new_path"), path=_PATH, new_path=_PATH),
    _tool("delete_file", "Delete a text file. The main file can't be deleted.", ("path",), path=_PATH),
    _tool("set_main_file", "Choose which .tex file is compiled to the PDF.", ("path",), path=_PATH),
    _tool("find_papers", "Look up papers by title. The ones that really exist are added to the bibliography; returns "
          "their citation keys.", ("titles",),
          titles=("string", "One paper per line: exact title and year, e.g. Attention Is All You Need (2017)")),
    _tool("compile_project", "Compile the project with your changes and return the LaTeX errors."),
]

# JSON turns "\begin" written with one backslash into a control character plus "egin"; put the command back
_CTRL = (("\x08", "\\b"), ("\x0c", "\\f"), ("\x0b", "\\v"), ("\x07", "\\a"))
_TAB_CMD = re.compile(r"\t(?=(?:ext(?:bf|it|tt|sc|sf|rm|width|height|color)?|itle|able(?:ofcontents)?|abular|oday|imes|heta|au|o|"
                      r"hanks|iny|op|ilde|riangle)\b)")
_NL_CMD = re.compile(r"\n(?=(?:ewcommand|ewline|ewpage|ewenvironment|ewtheorem|oindent|ocite|onumber|ormalsize|abla|eq|u)"
                     r"(?:\b|\{))")


def repair_latex(text: str) -> str:
    """Undo JSON escapes in LaTeX a model sent without doubling its backslashes (\\t + "extbf" is \\textbf)."""
    for ch, cmd in _CTRL:
        text = text.replace(ch, cmd)
    text = re.sub(r"\r(?!\n)", lambda m: "\\r", text)
    return _NL_CMD.sub(lambda m: "\\n", _TAB_CMD.sub(lambda m: "\\t", text))


class Workspace:
    """The project as the model sees it: a copy in memory, changed only by tool calls."""

    def __init__(self, run: str, state: dict, old: dict, span: list | None, job, *,
                 edit_requested=False, named=(), kit="", shown=None, refs: RefCheck | None = None):
        self.run, self.state, self.job, self.span = run, state, job, span
        self.edit_requested, self.kit = edit_requested, kit
        self.named = named
        self.unseen = set(old).difference(shown) if shown is not None else set()
        self.old, self.files, self.main = old, dict(old), state["main"]
        # files that aren't (editable) text: path now -> path in the project on disk
        self.others = {f["path"]: f["path"] for f in list_files(run) if f["path"] not in old}
        self.refs = refs or RefCheck(old)
        self.origins: dict[str, str] = {}   # moved text files: path now -> path in the project
        self.notes: list[str] = []       # for the author, e.g. which references were added
        self.ops: list[str] = []         # file operations that happened, in order
        self.steps: list[str] = []       # shown while the model works
        self.talked_only = False
        self.compiles, self.built = 0, None   # built: (files, main, record) of the last compile
        self._short: set = set()         # files whose much shorter rewrite was questioned once
        self._touched: set = set()       # files whose text was edited

    # ------------------------------------------------------------------ what changed
    def edited(self) -> list[str]:
        return [p for p, t in self.files.items() if t != self.old.get(p)]

    def snapshot(self) -> tuple:
        """The project as it is now, to tell whether a run of steps changed anything."""
        return dict(self.files), self.main, dict(self.others)

    def changed(self) -> bool:
        return (self.files != self.old or self.main != self.state["main"]
                or any(p != src for p, src in self.others.items()))

    def result(self) -> tuple[dict, dict, list, dict]:
        """(text files, moves {src: dst}, removed paths, copies {dst: src}); moves and copies are of files that
        aren't text, as the chat applies them on disk."""
        moves, copies = {}, {}
        for dst, src in self.others.items():
            if dst == src:
                continue
            if self.others.get(src) != src and src not in moves:
                moves[src] = dst
            else:
                copies[dst] = src
        removed = [p for p in self.old if p not in self.files] + [s for s in moves if s not in self.others]
        return dict(self.files), moves, removed, copies

    def done_line(self) -> str:
        """What really happened, written by the app (a model's own summary may not be accurate)."""
        moved_to = {o.rsplit(" to ", 1)[-1].rstrip(".") for o in self.ops if o.startswith(("Moved", "Copied"))}
        parts = [o.rstrip(".") for o in self.ops]
        created = [p for p in self.edited() if p not in self.old and p not in moved_to]
        edited = [p for p in self.edited() if p in self.old or (p in moved_to and p in self._touched)]
        if created:
            parts.append("Created " + ", ".join(created))
        if edited:
            parts.append("Edited " + ", ".join(edited))
        if self.main != self.state["main"] and not any(o.startswith(f"Moved {self.state['main']} ") for o in self.ops):
            parts.append(f"Main file is now {self.main}")
        return "Done: " + "; ".join(parts) + "." if parts else ""

    # ------------------------------------------------------------------ the tools
    def call(self, name: str, args) -> str:
        """Run one tool call and say what happened."""
        name = (name or "").split(".")[-1].strip()
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except ValueError:
                return "Error: the arguments were not valid JSON. Send the call again."
        if args is not None and not isinstance(args, dict):
            return "Error: send the arguments as a JSON object."
        args = dict(args or {})
        fn = getattr(self, "t_" + name, None)
        if not fn:
            return f"Error: there is no tool called '{name}'. Tools: " + ", ".join(t["function"]["name"] for t in TOOLS) + "."
        for key in ("file_path", "file", "filename"):
            if key in args and "path" not in args:
                args["path"] = args[key]
        try:
            return fn(args)
        except WorkspaceError as e:
            return f"Error: {e}"

    def _path(self, args: dict, key: str = "path") -> str:
        rel = str(args.get(key) or "").strip().strip("`'\"")
        if not rel:
            raise WorkspaceError(f"'{key}' is missing.")
        return safe_rel(rel)

    def _step(self, stage: str, done: str):
        self.job.stage = stage
        self.steps.append(done)

    def _touch(self, rel: str):
        self._touched.add(rel)

    def t_list_files(self, args) -> str:
        self._step("Looking at the files…", "Listed the files")
        looks = looks_like(file_kinds(self.files, self.main), self.main)
        rows = [f"{p}{'  (MAIN FILE)' if p == self.main else ''}  {len(t):,} characters{f', looks like {looks[p]}' if p in looks else ''}"
                for p, t in self.files.items()]
        rows += [f"{p}  (not a text file)" for p in self.others]
        return "\n".join(sorted(rows, key=str.lower))

    def t_search_project(self, args) -> str:
        query = repair_latex(str(args.get("query") or "")).strip().casefold()
        if not query:
            return "Error: give a non-empty search phrase."
        self._step("Searching the project…", "Searched the project")
        hits = []
        for path in sorted(self.files, key=lambda p: not p.lower().endswith(".tex")):
            count = 0
            for number, line in enumerate(self.files[path].splitlines(), 1):
                pos = line.casefold().find(query)
                if pos < 0:
                    continue
                hits.append(f"{path}:{number}: {line[max(0, pos - 80):pos + 180]}")
                count += 1
                if len(hits) == 24:
                    return "\n".join(hits) + "\n[More matches may exist. Narrow the query.]"
                if count == 4:
                    break
        return "\n".join(hits) if hits else "No matching lines in the project's text files."

    def t_read_file(self, args) -> str:
        rel = self._path(args)
        self._step(f"Reading {rel}…", f"Read {rel}")
        text = self.files.get(rel)
        if text is None and rel in self.others:
            if posixpath.splitext(rel.lower())[1] not in (".docx", ".pdf"):
                return f"Error: {rel} isn't a text file, so it can't be read. It can be moved, copied or used in LaTeX."
            text = _document_text(self.run, self.others[rel])
            if not text:
                return f"Error: no text could be read from {rel} (it may be a figure or a scan)."
        if text is None:
            return self._missing(rel)
        lines = text.split("\n")
        a = max(1, _int(args.get("start_line"), 1))
        b = min(len(lines), _int(args.get("end_line"), len(lines)))
        part = "\n".join(lines[a - 1:b])
        more = ""
        if len(part) > MAX_READ:
            part = part[:MAX_READ].rsplit("\n", 1)[0] or part[:MAX_READ]
            b = a + part.count("\n")
            more = f"\n[Cut here. Continue with start_line={b + 1}.]"
        if part == text:
            self.unseen.discard(rel)
        return f"{rel}, lines {a}-{b} of {len(lines)}:\n{part}{more}"

    def _missing(self, rel: str) -> str:
        names = list(self.files) + list(self.others)
        same = [p for p in names if posixpath.basename(p).lower() == posixpath.basename(rel).lower()]
        near = same or difflib.get_close_matches(rel, names, n=3, cutoff=0.6)
        return f"Error: there is no file {rel}." + (f" Did you mean {' or '.join(near)}?" if near else " Call list_files.")

    def _text_path(self, args: dict) -> str:
        rel = self._path(args)
        if not is_text(rel) or rel in self.others:
            raise WorkspaceError(f"{rel} isn't a text file that can be edited.")
        return rel

    def t_edit_file(self, args) -> str:
        rel = self._text_path(args)
        if rel not in self.files:
            return self._missing(rel)
        if not isinstance(args.get("new_text"), str):
            return "Error: new_text is required. Use an empty string only to delete the passage."
        old, new = repair_latex(str(args.get("old_text") or "")), repair_latex(args["new_text"])
        if not old.strip():
            return "Error: old_text is empty. Give the passage to replace, or use write_file or append_to_file."
        if old == new:
            return "Error: old_text and new_text are the same, so nothing would change."
        files, n, failed = apply_edits(self.files, [(rel, old, new, bool(args.get("replace_all")))], set(), self.span)
        if not n:
            why = failed[0][3] if failed else "text not found"
            if why.startswith("ambiguous"):
                return (f"Error: old_text occurs more than once in {rel}, so nothing was changed. Include more of the "
                        "lines around it, or set replace_all to true.")
            return f"Error: old_text was not found in {rel}, so nothing was changed.{self._closest(rel, old)}"
        self.files = files
        self._touch(rel)
        self._step(f"Editing {rel}…", f"Edited {rel}")
        self.job.tool_edit = {"index": len(self.steps), "path": rel, "search": old[:20000],
                              "replace": new[:20000], "complete": True}
        return f"Edited {rel}." + self._verified(rel)

    def _verified(self, rel: str) -> str:
        """Take references nobody verified out of a file the model just wrote, and tell it how to add real ones."""
        files, removed, kept = self.refs.clean({rel: self.files[rel]})
        self.files[rel] = files[rel]
        said = ""
        if removed:
            said += (" Removed from it, because they are not verified papers: " + ", ".join(e["key"] for e in removed)
                     + ". Don't write bibliography entries yourself: call find_papers with the exact titles, which "
                       "adds the papers that exist, and cite the keys it returns.")
        if kept:
            said += (f" The details of {', '.join(kept)} were put back: change them only to what the author gave you.")
        return said

    def _closest(self, rel: str, old: str) -> str:
        key = next((l.strip() for l in old.splitlines() if l.strip()), "")
        lines = self.files[rel].split("\n")
        hit = difflib.get_close_matches(key, [l.strip() for l in lines if l.strip()], n=1, cutoff=0.5) if key else []
        if not hit:
            return " Read the file and copy the passage exactly."
        i = next(k for k, l in enumerate(lines) if l.strip() == hit[0])
        return " The closest place in the file is:\n" + "\n".join(lines[max(0, i - 2):i + 6])

    def t_write_file(self, args) -> str:
        rel = self._text_path(args)
        text = repair_latex(str(args.get("content") or ""))
        before = self.files.get(rel)
        if before and rel in self.unseen:
            return f"Error: you have not seen all of {rel}. Read it first or use edit_file on the relevant passages."
        if rel == self.main and "\\documentclass" not in text:
            return (f"Error: {rel} is the main file and the new content has no \\documentclass, so nothing was written. "
                    "Send the complete document, or use edit_file to change part of it.")
        if before and len(before) > 1500 and len(text) < 0.5 * len(before) and rel not in self._short:
            self._short.add(rel)
            return (f"Error: nothing was written. {rel} has {len(before):,} characters and the new content only "
                    f"{len(text):,}, so text would be lost. Use edit_file to change part of the file. If the author "
                    "asked to cut it down, call write_file again.")
        self.files[rel] = text if not text or text.endswith("\n") else text + "\n"
        self._touch(rel)
        self._step(f"Writing {rel}…", f"Wrote {rel}")
        if rel.lower().endswith(live.DESCRIBED):
            said = live.described(self.files, self.old)
            made = rel[:-len(live.DESCRIBED)] + live.DIAGRAM
            return (f"Drew {made} from the description. " if made in self.files and self.files[made] != self.old.get(made) else "Error: ") + " ".join(said)
        return f"{'Replaced the content of' if before is not None else 'Created'} {rel} ({len(text):,} characters)." + self._verified(rel)

    def t_append_to_file(self, args) -> str:
        rel = self._text_path(args)
        text = repair_latex(str(args.get("content") or ""))
        if not text:
            return "Error: content is empty."
        before = self.files.get(rel, "")
        sep = "" if not before or before.endswith("\n") else "\n"
        self.files[rel] = before + sep + (text if text.endswith("\n") else text + "\n")
        self._touch(rel)
        self._step(f"Writing {rel}…", f"Added to {rel}")
        return f"Added {len(text):,} characters to {rel}; it now has {len(self.files[rel]):,}." + self._verified(rel)

    def _file_op(self, kind: str, src: str, dst: str = "") -> str:
        files, moves, _, notes, _ = plan_file_ops([(kind, src, dst)], self.files, set(self.others), self.main, self.origins)
        said = notes[0] if notes else f"{src} and {dst} are the same path, so nothing was changed."
        if not said.startswith(("Moved", "Copied", "Deleted")):
            return "Error: " + said
        self.files, self.main = files, moves.get(self.main, self.main)
        if src in self.unseen and dst:
            self.unseen.add(dst)
        if kind != "copy":
            self.unseen.discard(src)
        if src in self.others:
            self.others[dst] = self.others[src]
            if kind == "move":
                del self.others[src]
        self.ops.append(said)
        if src in self._touched and dst:
            self._touch(dst)
        self._step({"move": "Moving", "copy": "Copying", "delete": "Deleting"}[kind] + f" {src}…", said.rstrip("."))
        return said + (f" {self.main} is the main file." if kind == "move" and self.main == dst else "")

    def t_move_file(self, args) -> str:
        return self._file_op("move", self._path(args), self._path(args, "new_path"))

    def t_copy_file(self, args) -> str:
        return self._file_op("copy", self._path(args), self._path(args, "new_path"))

    def t_delete_file(self, args) -> str:
        return self._file_op("delete", self._path(args))

    def t_set_main_file(self, args) -> str:
        rel = self._path(args)
        text = self.files.get(rel)
        if text is None:
            return self._missing(rel)
        if not rel.lower().endswith(".tex") or "\\documentclass" not in text or "\\end{document}" not in text:
            return f"Error: {rel} isn't a complete LaTeX document (\\documentclass … \\end{{document}})."
        self.main = rel
        self._step("Choosing the main file…", f"Main file: {rel}")
        return f"{rel} is now the main file."

    def t_find_papers(self, args) -> str:
        titles = args.get("titles")
        lines = titles if isinstance(titles, list) else str(titles or "").split("\n")
        wanted = _parse_find("<<<<<<< FIND PAPERS\n" + "\n".join(map(str, lines)) + "\n>>>>>>> END")
        if not wanted:
            return "Error: give at least one paper title, one per line."
        found = _find_papers(self.run, {**self.state, "main": self.main}, self.files, wanted, self.job)
        self.steps.append(f"Looked up {len(wanted)} paper(s)")
        out = []
        if found["added"]:
            self.files[found["bib"]] = found["bib_text"]
            self.refs.trust(references.make_bibtex(found["added"]))
            out += [f"{p['citation_key']}: {p['title']} ({p['year']}). Abstract: {p['abstract']}" for p in found["added"]]
        out += [f"{k}: {t} (already in the bibliography)" for k, t in found["already"]]
        self.notes += _found_notes(found)
        if found.get("blocked"):
            return "Error: " + found["blocked"]
        if found["missing"]:
            out.append("Not found, do not cite: " + "; ".join(found["missing"]))
        return (f"Available keys (the entries are in {found['bib']} already):\n" if found["added"] or found["already"]
                else "") + "\n".join(out)

    def t_compile_project(self, args) -> str:
        if not latex.engine():
            return "No LaTeX engine is installed, so the project can't be compiled. Finish without compiling."
        if self.compiles >= MAX_COMPILES:
            return "Error: compiled often enough for this request. Finish and tell the author which errors remain."
        self.compiles += 1
        return self.report(self.compile())

    def compile(self) -> dict:
        from .build import compile_files  # build imports chat
        if not (self.built and self.built[0] == self.files and self.built[1] == self.main):
            self._step("Compiling…", "Compiled")
            files = dict(self.files)
            if self.kit and files.get(self.main) != self.old.get(self.main):
                files.update(venue.support_files(self.kit, files.get(self.main, ""), set(self.old) | set(files)))
            self.built = (dict(self.files), self.main, compile_files(self.run, self.main, files, self.others))
        return self.built[2]

    def report(self, record: dict) -> str:
        if record["ok"]:
            return "Compiled without errors. The PDF was built."
        head = "The PDF was built, with LaTeX errors:" if record["pdf"] else "No PDF was built. Errors:"
        return head + "\n" + (_error_report(self.files, record["errors"]) or f"- {record['message']}")


def _int(value, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _size(m: dict) -> int:
    return len(m.get("content") or "") + len(m.get("thinking") or "") + len(json.dumps(m.get("tool_calls") or []))


def fit(messages: list, limit: int) -> None:
    """Keep the conversation within the model's context: drop the content of the oldest tool results and calls first
    (never the system prompt, the request or the last few turns). Ollama would otherwise cut the request itself."""
    total = sum(map(_size, messages))
    for m in messages[:-6]:
        if total <= limit:
            return
        before = _size(m)
        m.pop("thinking", None)
        if m["role"] == "tool" and len(m["content"]) > 300:
            m["content"] = m["content"][:200] + "\n[Removed to save space. Call the tool again if you need it.]"
        for c in m.get("tool_calls") or []:
            a = (c.get("function") or {}).get("arguments")
            if isinstance(a, dict):
                for k, v in a.items():
                    if isinstance(v, str) and len(v) > 300:
                        a[k] = v[:200] + " [...]"
        total -= before - _size(m)


def context_limit() -> int:
    """Characters of project text to show up front: about half the context window, the rest is for the work."""
    return max(2_000, int(llm.num_ctx() * 1.6))


def run(client, model: str, history: list, prompt: str, ws: Workspace) -> str:
    """Let the model work until it answers without calling a tool. Returns that answer; ws holds the changes."""
    job = ws.job
    messages = [{"role": "system", "content": AGENT_SYSTEM_PROMPT}, *({"role": m["role"], "content": m["content"]} for m in history),
                {"role": "user", "content": prompt}]
    limit = int(max(4_000, llm.num_ctx() - 8_192) * 3.2)
    nudged, bad, builds, last, text = False, 0, 0, None, ""
    repeats = 0

    def show(t: str):
        job.partial = "\n".join(f"· {s}" for s in ws.steps[-8:]) + (f"\n\n{t}" if t else "")

    step, budget, idle, mark = 0, MAX_STEPS, False, ws.snapshot()
    while True:
        if step >= budget:
            # Keep going on its own while the work moves forward. A round that changes nothing gets one short last
            # chance; MAX_TOTAL_STEPS ends it in any case, so this can never run forever.
            now = ws.snapshot()
            if step >= MAX_TOTAL_STEPS:
                ws.notes.append(f"Stopped after {step} steps, the most one request may take. The changes so far are "
                                "kept. Ask again to finish the rest.")
                return text
            if now != mark:
                mark, idle, budget = now, False, min(step + MAX_STEPS, MAX_TOTAL_STEPS)
                job.log(f"  Chat agent: continuing after {step} steps")
            elif not idle:
                idle, budget = True, min(step + IDLE_STEPS, MAX_TOTAL_STEPS)
                job.log(f"  Chat agent: {step} steps without a change, asking it to act")
                messages.append({"role": "user", "content": f"You have used {step} steps without changing any file. "
                                 "Stop reading and searching. Make the edits now with edit_file, or if nothing needs "
                                 "to change, reply with your answer."})
            else:
                ws.notes.append(f"Stopped after {step} steps: the model kept reading without changing anything. "
                                "Try a more specific request, e.g. name the file or section to change.")
                return text
        step += 1
        job.check()
        fit(messages, limit)
        job.stage = ("Working…" if ws.steps else "Thinking…") + (f" (step {step})" if step > MAX_STEPS else "")
        show("")
        try:
            turn = client.tool_turn(model, messages, TOOLS, on_text=show)
        except llm.ToolCallError as e:
            bad += 1
            if bad >= 2:
                raise llm.ToolsUnsupported("Repeated unreadable tool calls") from e
            messages.append({"role": "user", "content": "Your last tool call was not valid JSON, so it was not run. Send "
                             "it again: double every backslash in LaTeX (\\\\begin), and use smaller pieces of text."})
            continue
        messages.append(turn["message"])
        if turn["calls"]:
            batch = [(c["name"], c["args"]) for c in turn["calls"]]
            repeats = repeats + 1 if batch == last else 0
            last = batch
            if repeats >= 2:
                raise llm.ToolsUnsupported("The model repeated the same step without progress")
            for c in turn["calls"]:
                job.check()
                answer = ws.call(c["name"], c["args"])
                job.log(f"  Chat tool {c['name']}: {answer.splitlines()[0][:160]}")
                messages.append({"role": "tool", "tool_name": c["name"], "content": answer})
                show("")
            continue
        text = turn["text"]
        if not ws.changed() and (BLOCK_RE.search(text) or parse_file_ops(text)):
            return text  # the reply already contains usable text edits
        if turn["cut"] and not text and bad >= 2:
            raise llm.ToolsUnsupported("The model returned empty tool turns")
        if turn["cut"] and bad < 3:
            bad += 1
            messages.append({"role": "user", "content": "Your last reply was empty or cut off. Continue: call the next "
                             "tool (write long files in parts with append_to_file), or give the final summary."})
            continue
        if not nudged and ws.edit_requested and len(ws.named) > 1 and ws.changed():
            remaining = [p for p in ws.named if p in ws.files and ws.files[p] == ws.old.get(p)]
            if remaining:
                nudged = True
                messages.append({"role": "user", "content": "The following named files are unchanged: "
                                 + ", ".join(remaining) + ". Check the original request. Complete any missing edits "
                                 "with tools. Leave reference files and already correct text untouched."})
                continue
        if not nudged and (ANNOUNCE_RE.search(text) or ws.edit_requested) and (not ws.changed() or _PROMISE_RE.search(text)):
            nudged = True
            messages.append({"role": "user", "content": nudge(NUDGE_TOOLS, text) if ANNOUNCE_RE.search(text) else
                             "No edits were applied. Carry out the requested edits using tools now. If the request "
                             "only asks for information, needs clarification or is already satisfied, explain why."})
            continue
        if nudged and ws.edit_requested and not ws.changed() and llm.is_inkling2(model):
            raise llm.ToolsUnsupported("No edit after two tool requests")
        if ws.changed() and latex.engine() and builds < 2:  # build it before calling it done
            record = ws.compile()
            if not record["ok"] and _introduced(ws, record):
                builds += 1
                messages.append({"role": "user", "content": "The project was compiled with your changes. "
                                 + ws.report(record) + "\n\nFix the errors your changes caused, and those the author "
                                 "asked you to fix. Leave the rest alone and say which remain."})
                continue
        ws.talked_only = nudged and not ws.changed()
        return text


_PROMISE_RE = re.compile(r"\b(?:I'll|I will|I'm going to|I am going to|let me|next,? I)\b", re.I)


def _introduced(ws: Workspace, record: dict) -> bool:
    """Whether the model should look at these build errors: its edits caused some, or no PDF is built."""
    prev = ws.state.get("compile")
    baseline = prev if prev and prev.get("version") == ws.state["version"] and prev.get("main") == ws.main else None
    return not record["pdf"] or bool(caused_errors(record, baseline, guards.hunks(ws.old, {p: ws.files[p] for p in ws.edited()})))
