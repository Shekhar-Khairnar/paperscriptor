"""Compiling LaTeX to PDF: finds a local engine, or sets up Tectonic (a single-file LaTeX engine) on request."""

import hashlib
import io
import os
import re
import shutil
import subprocess
import threading
import time
import zipfile

import requests

from . import config, diagnosis, net

TOOLS_DIR = os.path.join(config.TOOLS_DIR, "tectonic")
TECTONIC_EXE = os.path.join(TOOLS_DIR, "tectonic.exe" if os.name == "nt" else "tectonic")
# The fonts of common templates for Tectonic (tu*.fd and the font files they name); pdflatex has its own
FONTS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fonts")

# Official release from github.com/tectonic-typesetting/tectonic, pinned with its published SHA-256.
TECTONIC_VERSION = "0.17.0"
TECTONIC_URL = ("https://github.com/tectonic-typesetting/tectonic/releases/download/"
                "tectonic%400.17.0/tectonic-0.17.0-x86_64-pc-windows-msvc.zip")
TECTONIC_SHA256 = "f61ce51f0b0ade1015b7de7ef368541c5424e9756ecbd0d7af97d6d48030845f"

_setup = {"running": False, "error": None}
_compile_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()


def engine() -> str | None:
    """Name of the engine that will be used, or None if there is none."""
    if shutil.which("pdflatex") and shutil.which("bibtex"):
        return "pdflatex"
    if shutil.which("tectonic"):
        return "tectonic"
    if os.path.exists(TECTONIC_EXE):
        return "tectonic"
    return None


def status() -> dict:
    return {
        "engine": engine(),
        "installing": _setup["running"],
        "error": _setup["error"],
        "can_install": os.name == "nt",
    }


def download_tectonic() -> None:
    """Download Tectonic, check it against the pinned SHA-256, and put tectonic.exe in tools/tectonic.
    Raises on any problem; nothing is installed unless the checksum matches."""
    net.check("downloads", what="Downloading the LaTeX engine")
    r = requests.get(TECTONIC_URL, timeout=300)
    r.raise_for_status()
    if hashlib.sha256(r.content).hexdigest() != TECTONIC_SHA256:
        raise RuntimeError("The downloaded file did not match the expected checksum, so it was not installed.")
    with zipfile.ZipFile(io.BytesIO(r.content)) as z:
        member = next((n for n in z.namelist() if os.path.basename(n).lower() in ("tectonic.exe", "tectonic")), None)
        if not member:
            raise RuntimeError("The download did not contain tectonic.exe.")
        data = z.read(member)
    os.makedirs(TOOLS_DIR, exist_ok=True)
    tmp = TECTONIC_EXE + ".part"
    with open(tmp, "wb") as f:
        f.write(data)
    os.replace(tmp, TECTONIC_EXE)


def install_tectonic():
    """Set up Tectonic in a background thread (used by the 'Set up PDF preview' button)."""
    if _setup["running"] or engine():
        return
    _setup.update(running=True, error=None)

    def work():
        try:
            download_tectonic()
        except Exception as e:
            _setup["error"] = f"Could not set up Tectonic: {e}"
        finally:
            _setup["running"] = False

    threading.Thread(target=work, daemon=True).start()


def _lock(path: str) -> threading.Lock:
    with _locks_guard:
        return _compile_locks.setdefault(os.path.abspath(path), threading.Lock())


FILE_LINE_RE = re.compile(r"^(?:\./)?((?:[A-Za-z]:)?[^:\s][^:]*?\.(?:tex|sty|cls|bib|bbl|ltx|def|cfg)):(\d+):\s*(.+)$")


def _norm_file(name: str | None) -> str | None:
    if not name:
        return None
    name = name.replace("\\", "/")
    return name[2:] if name.startswith("./") else name


def _errors(log_text: str, out_text: str) -> list[dict]:
    """Pull readable errors out of a LaTeX log (and Tectonic's console output). Each has file, line, message."""
    errs = []
    lines = log_text.splitlines()
    for i, line in enumerate(lines):
        fm = FILE_LINE_RE.match(line)          # -file-line-error style: ./sections/intro.tex:12: Undefined ...
        if line.startswith("! ") or fm:
            msg = (fm.group(3) if fm else line[2:]).strip()
            where = int(fm.group(2)) if fm else None
            for nxt in lines[i + 1:i + 12]:
                m = re.match(r"l\.(\d+)\s?(.*)", nxt)
                if m:
                    where = where or int(m.group(1))
                    if m.group(2).strip():
                        msg += f" (near: {m.group(2).strip()[:80]})"
                    break
            errs.append({"file": _norm_file(fm.group(1)) if fm else None, "line": where, "message": msg})
        elif line.startswith("!pdfTeX error:"):   # a picture or font pdfTeX can't use; it stops there
            errs.append({"file": None, "line": None, "message": line[1:].strip()})
    if not errs:
        for line in out_text.splitlines():
            m = re.match(r"error:\s*(?:(\S+?\.(?:tex|sty|cls|bib)):(\d+):\s*)?(.*)", line.strip())
            if m and m.group(3) and "halted on potentially-recoverable error" not in m.group(3):
                errs.append({"file": _norm_file(m.group(1)), "line": int(m.group(2)) if m.group(2) else None,
                             "message": m.group(3).strip()})
    detail = _pdf_step_detail(out_text)
    if detail:  # "something bad happened inside xdvipdfmx" alone tells no one (author or model) what to fix
        hit = [e for e in errs if "xdvipdfmx" in e["message"].lower()]
        for e in hit:
            e["message"] += f" Cause: {detail}"
        if not hit:  # the log had LaTeX errors of its own, so the engine's lines weren't read: add this one first
            errs.insert(0, {"file": None, "line": None, "message": f"The PDF step (xdvipdfmx) failed. Cause: {detail}"})
    seen, out = set(), []
    for e in errs:
        key = (e["file"], e["line"], e["message"])
        if key not in seen:
            seen.add(key)
            out.append(e)
    return out[:8]


_FONT_SWAP = re.compile(r"Font shape [`']([^']+)' undefined\s*\(Font\)\s*using [`']([^']+)' instead")
_SYMBOL_ENCODINGS = {"OMS", "OML", "OMX", "TS1", "U"}  # swaps for single symbols, which look the same
_FAMILIES = {"ptm": "Times", "phv": "Helvetica", "pcr": "Courier", "ppl": "Palatino", "pbk": "Bookman",
             "pnc": "New Century Schoolbook", "pag": "Avant Garde", "lmr": "Latin Modern", "lmss": "Latin Modern Sans",
             "lmtt": "Latin Modern Mono", "cmr": "Computer Modern", "cmss": "Computer Modern Sans",
             "cmtt": "Computer Modern Typewriter"}


def _font_name(shape: str) -> str:
    """'TU/ptm/b/it' -> 'Times bold italic'."""
    _enc, family, series, form = (shape.split("/") + ["", "", ""])[:4]
    style = ["bold"] if re.match(r"(?:[suel]?b|b[a-z]*)$", series) else []
    style += [word for code, word in (("sc", "small caps"), ("it", "italic"), ("sl", "slanted")) if code in form]
    return " ".join([_FAMILIES.get(family, family), *(style or ["regular"])])


def font_swaps(log_text: str) -> list[dict]:
    """The text fonts LaTeX didn't find and what it used instead: [{"font": "Times bold", "used": ...}]. LaTeX only
    writes this in the log, while headings lose their bold in the PDF."""
    text = re.sub(r"(?m)^(.{79})\n", r"\1", log_text.replace("\r\n", "\n"))  # LaTeX wraps its log at 79 characters
    swaps = {m.group(1): m.group(2) for m in _FONT_SWAP.finditer(text)
             if m.group(1).split("/")[0] not in _SYMBOL_ENCODINGS}
    out = []
    for shape, used in swaps.items():
        seen = {shape}
        while used in swaps and used not in seen:  # the replacement was missing too
            seen.add(used)
            used = swaps[used]
        item = {"font": _font_name(shape), "used": _font_name(used)}
        if item["font"] != item["used"] and item not in out:
            out.append(item)
    return out


_PDF_STEP_CLUE = re.compile(r"xdvipdfmx|fatal|caused by|cannot|could not|couldn't|failed|invalid|not found|"
                            r"unsupported|image|font|\.(?:png|jpe?g|pdf|eps)\b", re.I)


def _pdf_step_detail(out_text: str) -> str:
    """The reason Tectonic's last step (xdvipdfmx, which packs pages, images and fonts into the PDF) failed: the
    engine prints it on the lines around "something bad happened inside xdvipdfmx". Empty when that step didn't fail."""
    lines = [l.strip() for l in out_text.splitlines() if l.strip()]
    at = next((i for i, l in enumerate(lines) if "something bad happened inside xdvipdfmx" in l.lower()), None)
    if at is None:
        return ""
    near = lines[max(0, at - 12):at] + lines[at + 1:at + 6]
    clues = []
    for l in near:
        if _PDF_STEP_CLUE.search(l) and "something bad happened" not in l.lower() and l not in clues:
            clues.append(re.sub(r"^(?:warning|error|note):\s*", "", l, flags=re.I))
    text = " | ".join(clues[-5:])[:500]
    if re.search(r"\.(?:png|jpe?g|pdf|eps)\b|image", text, re.I):
        text += (" (An image it can't embed: open the file named here and re-save it as a plain PNG or PDF, or "
                 "replace it.)")
    elif re.search(r"font|\.tfm|\.vf|\.otf|\.ttf", text, re.I):
        text += " (A font it can't use: switch the template to a font that is installed, or remove the font setting.)"
    return text or ("No reason was printed. This step fails most often on an image file it can't embed: check the "
                    "figures for one that is damaged, unusually large, or not a real PNG, JPG or PDF.")


def compile_project(paper_dir: str, main: str = "main.tex", timeout: int = 600, search_dirs=(), job: str = "") -> dict:
    """Compile paper_dir/main. Returns {ok, pdf, engine, errors, seconds, message, status, problems}, plus fonts
    (font_swaps) when the engine finished. problems says what is wrong, whose fault it is and how to fix it
    (diagnosis.of_compile), including what LaTeX doesn't call an error, such as a figure that covers the next column.
    status: ok (a fresh PDF, no errors), errors (a fresh PDF, with errors), no_pdf (the engine ran and produced
    no fresh, non-empty PDF), timeout, crashed (the engine couldn't run) or no_engine. pdf is the path of a PDF
    this run produced, never an older one left in the folder; message keeps the engine's last words when no PDF
    was produced (a missing format file gives no LaTeX error to parse).
    job: another name for the files LaTeX writes, for a paper whose own name is that of a figure.
    search_dirs: extra folders LaTeX also looks in (used for placeholder images of missing figures).
    Like Overleaf, compiling continues past errors so a PDF is produced whenever possible."""
    res = _compile(paper_dir, main, timeout, search_dirs, job)
    log = res.pop("log", "")
    return {**res, "problems": diagnosis.of_compile(res, log, paper_dir, main)}


def _compile(paper_dir: str, main: str, timeout: int, search_dirs, job: str) -> dict:
    """compile_project() without the problems, and with the LaTeX log."""
    eng = engine()
    own = os.path.splitext(os.path.basename(main))[0]
    stem = job or own           # outputs land in paper_dir, named after the file or the job
    pdf = os.path.join(paper_dir, stem + ".pdf")
    if not eng:
        return {"ok": False, "pdf": None, "engine": None, "errors": [], "seconds": 0,
                "message": "No LaTeX engine is installed yet.", "status": "no_engine"}
    with _lock(paper_dir):
        t0 = time.time()
        before = os.path.getmtime(pdf) if os.path.exists(pdf) else 0
        out_parts = []
        try:
            source = main
            if job:
                if os.path.exists(os.path.join(paper_dir, own + ".bbl")):       # a bibliography that came with the paper
                    shutil.copyfile(os.path.join(paper_dir, own + ".bbl"), os.path.join(paper_dir, job + ".bbl"))
                if eng != "pdflatex":           # Tectonic names its files after the file it reads
                    source = job + ".tex"
                    with open(os.path.join(paper_dir, source), "w", encoding="utf-8") as f:
                        f.write(f"\\input{{{main}}}\n")
            if eng == "pdflatex":
                tex = open(os.path.join(paper_dir, main), encoding="utf-8", errors="replace").read()
                bib = ["biber", stem] if ("\\addbibresource" in tex and shutil.which("biber")) else ["bibtex", stem]
                pl = ["pdflatex", "-interaction=nonstopmode", "-file-line-error", "-synctex=1", *([f"-jobname={job}"] if job else []), main]
                cmds = [pl, bib, pl, pl]
            else:
                exe = shutil.which("tectonic") or TECTONIC_EXE
                extra = [a for d in (*search_dirs, FONTS_DIR) for a in ("-Z", f"search-path={d}")]
                if not net.allows("downloads"):  # use only LaTeX packages Tectonic downloaded before
                    extra.append("--only-cached")
                cmds = [[exe, "--keep-logs", "--synctex", "-Z", "continue-on-errors", *extra, "--outdir", ".", source]]
            env = dict(os.environ)
            if search_dirs:  # pdflatex/bibtex (TeX Live and MiKTeX): a trailing separator keeps the default paths
                env["TEXINPUTS"] = os.pathsep.join(search_dirs) + os.pathsep + env.get("TEXINPUTS", "")
            for cmd in cmds:
                left = max(30, timeout - (time.time() - t0))
                p = subprocess.run(cmd, cwd=paper_dir, capture_output=True, text=True,
                                   encoding="utf-8", errors="replace", timeout=left, env=env)
                out_parts.append((p.stdout or "") + (p.stderr or ""))
        except subprocess.TimeoutExpired:   # a PDF in the folder is from an earlier run: never reported as new
            return {"ok": False, "pdf": None, "engine": eng, "errors": [], "seconds": round(time.time() - t0, 1),
                    "message": "Compiling took too long and was stopped.", "status": "timeout"}
        except Exception as e:
            return {"ok": False, "pdf": None, "engine": eng, "errors": [], "seconds": round(time.time() - t0, 1),
                    "message": f"Could not run {eng}: {e}", "status": "crashed"}
        log_path = os.path.join(paper_dir, stem + ".log")
        log_text = open(log_path, encoding="utf-8", errors="replace").read() if os.path.exists(log_path) else ""
        out_text = "\n".join(out_parts)
        errors = _errors(log_text, out_text)
        fresh = os.path.exists(pdf) and os.path.getmtime(pdf) > before and os.path.getsize(pdf) > 0
        last_words = [l for l in out_text.strip().splitlines() if "checked for MiKTeX updates" not in l]
        msg = "" if fresh else (last_words or ["The PDF was not produced."])[-1][:300]
        if not fresh and _pdf_step_detail(out_text):
            msg = f"The PDF step (xdvipdfmx) failed. Cause: {_pdf_step_detail(out_text)}"[:700]
        if not fresh and eng == "tectonic" and not net.allows("downloads"):
            msg += (f" ({net.mode().capitalize()} mode: Tectonic could use only the LaTeX packages it downloaded "
                    "before. Compile once in cloud mode, or allow 'downloads', to fetch the missing ones.)")
        return {"ok": fresh and not errors, "pdf": pdf if fresh else None, "engine": eng, "errors": errors,
                "seconds": round(time.time() - t0, 1), "message": msg, "fonts": font_swaps(log_text), "log": log_text,
                "status": ("errors" if errors else "ok") if fresh else "no_pdf"}
