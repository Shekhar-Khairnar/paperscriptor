"""Web server: the FastAPI app behind the browser UI. Start it with `python -m paperscriptor`."""

import asyncio
import contextlib
import hashlib
import json
import os
import re
import shutil
import threading
import time
import uuid
import webbrowser

import requests
import uvicorn
from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from starlette.background import BackgroundTask

from . import writing_guides
from . import config, frontmatter, ingest, journal, latex, llm, locking, net, pipeline, sharing, voice, workspace
from .workspace import presence
from .config import DEFAULT_SEARCH, DEFAULT_WRITER, TEMPLATE_LABELS
from . import evidence
from .evidence import capture
from .evidence import experiments
from .verification import jobs as vjobs
from .verification import refresh as vrefresh
from .verification import report as vreport


def _code_stamp() -> str:
    """Fingerprint of the package's Python files, to notice when they change while the server keeps running."""
    h = hashlib.sha256()
    for root, dirs, files in sorted(os.walk(config.PACKAGE_DIR)):
        dirs[:] = sorted(d for d in dirs if d not in ("__pycache__", "static", "templates"))
        for name in sorted(files):
            if name.endswith(".py"):
                with open(os.path.join(root, name), "rb") as f:
                    h.update(os.path.relpath(os.path.join(root, name), config.PACKAGE_DIR).encode() + f.read())
    return h.hexdigest()[:16]


LOADED_CODE = _code_stamp()
app = FastAPI(title="PaperScriptor")
app.mount("/static", StaticFiles(directory=config.STATIC_DIR), name="static")
sharing.install(app)   # a password page when other computers can reach the app
JOBS: dict[str, llm.Job] = {}


@app.middleware("http")
async def no_stale_ui(request: Request, call_next):
    """Always revalidate the page and its CSS/JS, so an update shows up after a reload."""
    response = await call_next(request)
    if request.url.path == "/" or request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache"
    return response


@app.get("/")
def index():
    return FileResponse(os.path.join(config.STATIC_DIR, "index.html"))


@app.get("/api/config")
def get_config():
    ids = [d for d in os.listdir(config.TEMPLATES_DIR) if os.path.exists(os.path.join(config.TEMPLATES_DIR, d, "template.tex"))]
    order = list(TEMPLATE_LABELS)
    ids.sort(key=lambda d: (order.index(d) if d in order else len(order), d))
    return {
        "templates": [{"id": d, "label": TEMPLATE_LABELS.get(d, d)} for d in ids],
        "default_writer": DEFAULT_WRITER,
        "default_search": DEFAULT_SEARCH,
        "default_reasoning": config.DEFAULT_REASONING,
        "efforts": list(llm.EFFORTS),
        "default_cutoff": pipeline.default_cutoff(),
        "guides": writing_guides.list_guides(),
        "guides_dir": writing_guides.user_dir(),
        "env_key": bool(os.environ.get("OPENROUTER_API_KEY")),
        "runs_dir": config.RUNS_DIR,
        "restart_needed": _code_stamp() != LOADED_CODE,
        "ollama_url": config.OLLAMA_URL,
        "network": net.status(),
        "sharing": config.sharing(),
    }


class NetworkBody(BaseModel):
    mode: str
    allow: list[str] = []


@app.get("/api/network")
def network_status():
    """The network policy: mode, which outside services may be used, where data goes, and what it can't control."""
    return net.status()


@app.post("/api/network")
def network_set(body: NetworkBody):
    """Change the network policy until the app restarts (PAPERSCRIPTOR_NETWORK in .env makes it last)."""
    try:
        net.set_mode(body.mode, body.allow, source="home page")
    except ValueError as e:
        raise HTTPException(400, str(e))
    return net.status()


def ollama_models() -> tuple[bool, list[dict]]:
    """(whether Ollama answered, the models installed in it) as [{"id": "ollama/<name>", "size_gb": 9.3}, ...].
    (False, []) if Ollama isn't running, or if it runs on another computer that the network policy doesn't allow."""
    if net.check_model("", True):
        return False, []
    try:
        tags = requests.get(f"{config.OLLAMA_URL}/api/tags", timeout=1.5).json().get("models") or []
    except Exception:
        return False, []
    found = [{"id": llm.LOCAL_PREFIX + m["name"], "size_gb": round(float(m.get("size") or 0) / 1e9, 1)}
             for m in tags if m.get("name")]
    return True, sorted(found, key=lambda m: m["id"])


def local_models() -> list[str]:
    """Models installed in the local Ollama server, as "ollama/<name>" (empty if Ollama isn't running)."""
    return [m["id"] for m in ollama_models()[1]]


def local_recommended(installed: list[str]) -> list[dict]:
    """The recommended local models (config.LOCAL_RECOMMENDED), each as the installed copy if there is one, else
    the name to download. Among installed copies, the recommended Ollama name wins, then a copy that Ollama runs
    with its own renderer (no "hf.co/" in the name: the one that writes text when a raw download doesn't, see
    llm.check_model)."""
    out = []
    for s in config.LOCAL_RECOMMENDED:
        exact = (llm.LOCAL_PREFIX + s["pull"]).lower() if s.get("pull") else ""
        have = sorted((m for m in installed if re.search(s["match"], m, re.I)),
                      key=lambda m: (m.lower() != exact, "hf.co/" in m, m))
        want = s.get("pull") or f"hf.co/{s['repo']}"
        out.append({"id": have[0] if have else llm.LOCAL_PREFIX + want, "label": s["label"], "installed": bool(have),
                    "download": "" if have else want, "repo": s.get("repo", ""), "note": s.get("note", ""),
                    "download_gb": s.get("size_gb", 0)})
    return out


@app.get("/api/voice")
def voice_status():
    """Voice input: whether faster-whisper is installed (or installing) and which Whisper model is used."""
    return voice.status()


@app.post("/api/voice/setup")
def voice_setup():
    return voice.install()


@app.post("/api/voice/transcribe")
async def voice_transcribe(audio: UploadFile = File(...), language: str = Form("")):
    data = await audio.read()
    if not data:
        raise HTTPException(400, "No audio was recorded.")
    if len(data) > 25 * 1024 * 1024:
        raise HTTPException(400, "The recording is too long. Keep voice commands under a few minutes.")
    try:
        return await asyncio.to_thread(voice.transcribe, data, language)
    except RuntimeError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        raise HTTPException(500, f"Couldn't transcribe the recording: {e}")


PULL = {"name": "", "status": "", "completed": 0, "total": 0, "error": "", "running": False}
_pull_lock = threading.Lock()


@app.get("/api/hf/files")
def hf_files(repo: str):
    """GGUF builds of a Hugging Face model, with sizes and the best one for this computer's GPU."""
    try:
        name, _ = llm.hf_repo(repo)
        return llm.hf_gguf_files(name)
    except llm.LLMError as e:
        raise HTTPException(400, str(e))


class PullBody(BaseModel):
    name: str  # "hf.co/user/repo:quant", a Hugging Face link, or an Ollama library name such as qwen3:14b


@app.post("/api/ollama/pull")
def ollama_pull(body: PullBody):
    """Start downloading a model into Ollama; progress at GET /api/ollama/pull."""
    raw = body.name.strip()
    if raw.lower().startswith(llm.LOCAL_PREFIX):
        raw = raw[len(llm.LOCAL_PREFIX):]
    if "/" in raw:
        try:
            repo, quant = llm.hf_repo(raw)
        except llm.LLMError as e:
            raise HTTPException(400, str(e))
        name = f"hf.co/{repo}" + (f":{quant}" if quant else "")
    else:
        name = raw
    if not name:
        raise HTTPException(400, "Choose a model to download.")
    try:
        net.check("downloads", what="Downloading models")
    except net.NetworkBlocked as e:
        raise HTTPException(400, str(e))
    with _pull_lock:
        if PULL["running"]:
            raise HTTPException(409, f"Still downloading {PULL['name']}.")
        PULL.update(name=name, status="Starting…", completed=0, total=0, error="", running=True)

    def work():
        try:
            llm.pull_model(name, lambda s, c, t: PULL.update(status=s, completed=c, total=t))
            PULL.update(status="Testing that the model writes text…")
            PULL.update(use=llm.check_model(name), status="success")
        except llm.LLMError as e:
            PULL.update(error=str(e))
        finally:
            PULL["running"] = False
    PULL["use"] = ""
    threading.Thread(target=work, daemon=True).start()
    return ollama_pull_status()


@app.get("/api/ollama/pull")
def ollama_pull_status():
    use = PULL.get("use") or PULL["name"]
    return {**PULL, "model": llm.LOCAL_PREFIX + use if use else ""}


@app.get("/api/prices")
def prices():
    """Price per 1M input and output tokens for every OpenRouter model (from OpenRouter's public list, cached)."""
    return {"prices": llm.openrouter_prices()}


@app.get("/api/models")
def models():
    """Model boxes, in two sections. local: the recommended models, installed or not (a fresh install lists only
    these; the app adds the ones the user types). installed: every model Ollama has, so a typed name that is already
    there is selected instead of downloaded. online: the short OpenRouter list (empty; the app adds typed ids)."""
    running, installed = ollama_models()
    sizes = {m["id"]: m["size_gb"] for m in installed}
    local = [{**m, "size_gb": sizes.get(m["id"], 0)} for m in local_recommended([m["id"] for m in installed])]
    online = [{"id": m, "label": label} for m, label in config.RECOMMENDED_MODELS]
    return {"local": local, "installed": installed, "online": online, "ollama": running,
            "ollama_url": config.OLLAMA_URL}


def _safe_name(name: str, used: set) -> str:
    base, ext = os.path.splitext(os.path.basename(name or "figure.png"))
    base = re.sub(r"[^A-Za-z0-9_-]+", "_", base).strip("_") or "figure"
    ext = ext.lower()
    candidate, n = f"{base}{ext}", 2
    while candidate.lower() in used:
        candidate, n = f"{base}_{n}{ext}", n + 1
    used.add(candidate.lower())
    return candidate


@app.post("/api/extract")
async def extract(file: UploadFile = File(...)):
    """Read text out of an uploaded document (md, txt, tex, pdf, docx, csv, json...)."""
    data = await file.read()
    try:
        text, warning = ingest.extract_text(file.filename, data)
    except ingest.InputError as e:
        raise HTTPException(400, str(e))
    # truncated: only a preview of the file comes back, so evidence made from it is never marked complete
    return {"name": file.filename, "text": text, "chars": len(text), "warning": warning,
            "truncated": len(text) >= ingest.MAX_DOC_CHARS, "sha256": hashlib.sha256(data).hexdigest()}


class RunError(ValueError):
    """A problem with the inputs of a new run; the message is shown to the user."""


def network_problems(*, writer_model="", search_model="", use_literature=True, use_web=False, careful=False,
                     api_key="") -> list[str]:
    """Settings of a new run that the network policy doesn't allow, each with what to do instead. Nothing falls back
    to a cloud service on its own: the run is refused until the settings fit the policy."""
    writer = (writer_model or "").strip() or DEFAULT_WRITER
    search = (search_model or "").strip() or DEFAULT_SEARCH
    out = []
    problem = net.check_model(writer, llm.is_local(writer), f"The writing model ({writer})")
    if problem:
        out.append(problem)
    if use_literature:
        if not net.allows("literature"):
            out.append(net.blocked_message("literature", "Finding and checking references") +
                       " Or turn off 'Find and cite papers'.")
        problem = net.check_model(search, llm.is_local(search), f"The paper-search model ({search})")
        if problem and problem not in out:
            out.append(problem)
    if use_web and use_literature and not net.allows("web_search"):
        out.append(net.blocked_message("web_search") + " Or turn off web search.")
    if careful and not llm.is_local(writer) and api_key:  # careful mode adds a second cloud model
        problem = net.check_model(config.CAREFUL_MODEL, False, f"Careful mode's second model ({config.CAREFUL_MODEL})")
        if problem and problem not in out:
            out.append(problem)
    return out


def prepare_run(*, api_key="", writer_model=DEFAULT_WRITER, search_model=DEFAULT_SEARCH, template="iclr2025",
                template_rules="", cutoff="", use_literature=True, use_web=False, refine_rounds=1,
                max_searches=20, budget=1.0, reasoning="", careful=False,
                s2_api_key="", openalex_api_key="", materials=None, figures=(), template_uploads=()):
    """Validate the inputs, create the run folder and return (job, cfg). Shared by the web app and the CLI.
    materials: {idea, experimental_log, documents: [{name, role, text}]}
    figures: [(filename, bytes, caption)]; template_uploads: [(path, bytes)] when template == "__custom__"."""
    api_key = (api_key or "").strip() or os.environ.get("OPENROUTER_API_KEY", "")
    problems = network_problems(writer_model=writer_model, search_model=search_model, use_literature=use_literature,
                                use_web=use_web, careful=careful, api_key=api_key)
    if problems:
        raise RunError(" ".join(problems))
    all_local = llm.is_local(writer_model or DEFAULT_WRITER) and (not use_literature or llm.is_local(search_model or DEFAULT_SEARCH))
    if not api_key and not all_local:
        raise RunError("Add your OpenRouter API key, or use local models (ollama/<model>) for every step.")
    mat = materials or {}
    try:
        idea, experimental_log = ingest.combine_materials(
            str(mat.get("idea") or ""), str(mat.get("experimental_log") or ""), mat.get("documents") or []
        )
    except ingest.InputError as e:
        raise RunError(str(e))
    # "Name; Affiliation; email" per line, for the template's own author commands (none: the template's placeholder)
    authors = frontmatter.parse_authors(str(mat.get("authors") or ""))
    if len(authors) > 100:
        raise RunError("Add at most 100 authors.")
    # The authors' standing instructions ("the data is complete: fill in only what is there, placeholders for the rest")
    instructions = str(mat.get("instructions") or "").strip()
    try:  # the writing guide chosen for the paper: its rules go into every prompt
        guide_id = str(mat.get("guide") or "").strip()
        guide = writing_guides.guide_text(guide_id)
    except writing_guides.GuideError as e:
        raise RunError(str(e))
    if len(instructions) > 5000:
        raise RunError("Keep the instructions for the model under 5,000 characters; put material in the notes instead.")
    custom = template == "__custom__"
    if not custom:
        template_dir = os.path.join(config.TEMPLATES_DIR, os.path.basename(template))
        if not os.path.exists(os.path.join(template_dir, "template.tex")):
            raise RunError(f"Unknown template '{template}'.")
    if cutoff and not re.fullmatch(r"\d{4}-\d{2}", cutoff):
        raise RunError("Research cutoff must look like 2025-06.")
    for name, _data, _cap in figures:
        if not name.lower().endswith((".png", ".jpg", ".jpeg", ".pdf")):
            raise RunError(f"'{name}' is not a PNG, JPG or PDF figure.")

    job_id = uuid.uuid4().hex[:8]
    run_dir = os.path.join(config.RUNS_DIR, f"{time.strftime('%Y%m%d-%H%M%S')}-{job_id}")
    template_label = template
    if custom:
        try:
            main_name, other_mains = ingest.build_custom_template(list(template_uploads), template_rules,
                                                     os.path.join(run_dir, "template_src"))
        except ingest.InputError as e:
            shutil.rmtree(run_dir, ignore_errors=True)
            raise RunError(str(e))
        template_dir = os.path.join(run_dir, "template_src")
        template_label = f"your template (main file: {main_name})"
        if other_mains:
            template_label += (f"; other .tex files in it: {', '.join(other_mains)}. To use one of them, upload it "
                               "with the class files but without the others")
    fig_dir = os.path.join(run_dir, "paper", "figures")
    os.makedirs(fig_dir, exist_ok=True)

    # Save inputs so every run is reproducible from its folder
    os.makedirs(os.path.join(run_dir, "inputs", "documents"), exist_ok=True)
    with open(os.path.join(run_dir, "inputs", "idea.md"), "w", encoding="utf-8") as f:
        f.write(idea)
    with open(os.path.join(run_dir, "inputs", "experimental_log.md"), "w", encoding="utf-8") as f:
        f.write(experimental_log)
    if guide:  # kept with the paper: the chat follows it too, and the run can be repeated if the guide changes
        with open(os.path.join(run_dir, "inputs", "writing_guide.md"), "w", encoding="utf-8") as f:
            f.write(guide)
    if instructions:  # the editor's chat reads it too, so later edits follow the same rules
        with open(os.path.join(run_dir, "inputs", "instructions.md"), "w", encoding="utf-8") as f:
            f.write(instructions)
    used = set()
    for doc in mat.get("documents") or []:
        name = _safe_name(os.path.splitext(str(doc.get("name") or "document"))[0] + ".txt", used)
        with open(os.path.join(run_dir, "inputs", "documents", name), "w", encoding="utf-8") as f:
            f.write(f"role: {doc.get('role', 'idea')}\n\n{doc.get('text') or ''}")

    fig_info, used = [], set()
    for filename, data, caption in figures:
        name = _safe_name(filename, used)
        with open(os.path.join(fig_dir, name), "wb") as f:
            f.write(data)
        fig_info.append({"name": name, "caption": (caption or "").strip()})
    with open(os.path.join(fig_dir, "info.json"), "w", encoding="utf-8") as f:
        json.dump(fig_info, f, indent=2)

    cfg = {
        "api_key": api_key,
        "writer_model": (writer_model or "").strip() or DEFAULT_WRITER,
        "search_model": (search_model or "").strip() or DEFAULT_SEARCH,
        "reasoning": llm.normalize_effort(reasoning),
        "template_dir": template_dir,
        "idea": idea,
        "experimental_log": experimental_log,
        "instructions": instructions,
        "authors": authors,
        "guide": guide,
        "guide_id": guide_id if guide else "",
        "cutoff": cutoff or pipeline.default_cutoff(),
        "use_literature": use_literature,
        "use_web": use_web,
        "refine_rounds": max(0, min(3, int(refine_rounds))),
        "max_searches": max(0, min(200, int(max_searches))),
        "budget": max(0.0, float(budget)),
        "careful": bool(careful),
        # a local writer double-checks with itself, so the paper never leaves the computer (and needs no key)
        "careful_model": ((writer_model or "").strip() or DEFAULT_WRITER)
                         if llm.is_local(writer_model or "") or not api_key else config.CAREFUL_MODEL,
        "s2_api_key": (s2_api_key or "").strip() or os.environ.get("SEMANTIC_SCHOLAR_API_KEY", ""),
        "openalex_api_key": (openalex_api_key or "").strip() or os.environ.get("OPENALEX_API_KEY", ""),
        "figures": fig_info,
        "network": net.settings(),
    }
    settings = {k: v for k, v in cfg.items()
                if k not in ("api_key", "s2_api_key", "openalex_api_key", "idea", "experimental_log", "instructions", "guide")}
    with open(os.path.join(run_dir, "inputs", "settings.json"), "w", encoding="utf-8") as f:
        json.dump(settings, f, indent=2)

    job = llm.Job(job_id, run_dir)
    JOBS[job_id] = job
    try:  # keep the submitted results files as evidence before prompts merge and shorten them
        captured = capture.capture_inputs(run_dir, mat, origin=str(mat.get("origin") or "web"))
    except Exception as e:
        captured = {"tables": [], "texts": [], "errors": [f"evidence store: {e}"]}
    n_docs = len(mat.get("documents") or [])
    careful_note = f", careful mode (second check by {cfg['careful_model']})" if cfg["careful"] else ""
    job.log(f"Run started. Template: {template_label}, writer: {cfg['writer_model']}, "
            f"search: {cfg['search_model']}, reasoning effort: {cfg['reasoning'] or 'model default'}, "
            f"cutoff: {cfg['cutoff']}"
            f"{careful_note}{f', {n_docs} document(s)' if n_docs else ''}.")
    if capture.summary(captured):
        job.log(capture.summary(captured))
    if guide:
        job.log(f"Writing guide: {guide.splitlines()[0]}.")
    if instructions:
        first = instructions.splitlines()[0]
        more = "…" if len(first) > 120 or len(instructions.splitlines()) > 1 else ""
        job.log(f"Following your instructions in every step: \"{first[:120]}{more}\"")
    return job, cfg


@app.post("/api/jobs")
async def create_job(
    api_key: str = Form(""),
    writer_model: str = Form(DEFAULT_WRITER),
    search_model: str = Form(DEFAULT_SEARCH),
    template: str = Form("iclr2025"),
    template_rules: str = Form(""),
    cutoff: str = Form(""),
    use_literature: bool = Form(True),
    use_web: bool = Form(False),
    refine_rounds: int = Form(1),
    max_searches: int = Form(20),
    budget: float = Form(1.0),
    reasoning: str = Form(""),
    careful: bool = Form(False),
    s2_api_key: str = Form(""),
    openalex_api_key: str = Form(""),
    captions: str = Form("[]"),
    # JSON {idea, experimental_log, documents:[{name, role, text}]}, sent as a file part so
    # long documents are not limited by the 1 MB cap on plain form fields.
    materials: UploadFile = File(...),
    figures: list[UploadFile] = File(default=[]),
    template_files: list[UploadFile] = File(default=[]),
):
    try:
        mat = json.loads(await materials.read())
        if not isinstance(mat, dict):
            raise ValueError
    except ValueError:
        raise HTTPException(400, "Could not read the submitted materials.")
    try:
        caption_list = json.loads(captions or "[]")
    except ValueError:
        caption_list = []
    figs = []
    for i, up in enumerate(figures or []):
        if up.filename:
            cap = caption_list[i] if i < len(caption_list) and isinstance(caption_list[i], str) else ""
            figs.append((up.filename, await up.read(), cap))
    uploads = [(up.filename or "", await up.read()) for up in template_files or []] if template == "__custom__" else []
    try:
        job, cfg = prepare_run(api_key=api_key, writer_model=writer_model, search_model=search_model, template=template,
                               template_rules=template_rules, cutoff=cutoff, use_literature=use_literature,
                               use_web=use_web, refine_rounds=refine_rounds, max_searches=max_searches,
                               budget=budget, reasoning=reasoning, careful=careful, s2_api_key=s2_api_key,
                               openalex_api_key=openalex_api_key, materials=mat, figures=figs,
                               template_uploads=uploads)
    except RunError as e:
        raise HTTPException(400, str(e))
    threading.Thread(target=pipeline.run_pipeline, args=(job, cfg), daemon=True).start()
    return {"id": job.id}


def _job(job_id: str) -> pipeline.Job:
    job = JOBS.get(job_id)
    if not job:
        raise HTTPException(404, "Run not found (the server may have restarted).")
    return job


@app.get("/api/jobs/{job_id}")
def job_status(job_id: str, since: int = 0):
    return _job(job_id).snapshot(since)


@app.post("/api/jobs/{job_id}/cancel")
def cancel(job_id: str):
    job = _job(job_id)
    job.cancel_requested = True
    job.log("Cancel requested; stopping after the current model call...")
    return {"ok": True}


@app.get("/api/jobs/{job_id}/files/{name}")
def download(job_id: str, name: str):
    path = _job(job_id).files.get(name)  # only files the pipeline registered
    if path and name == "paper.pdf" and os.path.exists(os.path.join(run := os.path.dirname(path), "workspace", "state.json")):
        path = _ws(workspace.pdf_path, run) or path       # the PDF the editor shows, also when the copy couldn't be replaced
    if not path or not os.path.exists(path):
        raise HTTPException(404, "File not available.")
    return FileResponse(path, filename=name)


# --------------------------------------------------------------------------- #
# Editor: chat edits, versions, PDF preview
# --------------------------------------------------------------------------- #
def _run(pid: str) -> str:
    """The project's folder. A change that was interrupted (a crash, a power cut) is rolled back first, so the
    project is never shown or changed half written."""
    try:
        run = workspace.run_dir(config.RUNS_DIR, pid)
    except workspace.WorkspaceError as e:
        raise HTTPException(e.code, str(e))
    try:
        journal.recover(run)
    except locking.ProjectBusy as e:
        raise HTTPException(409, str(e))
    return run


def _ws(fn, *args):
    try:
        return fn(*args)
    except (workspace.WorkspaceError, locking.ProjectBusy) as e:
        raise HTTPException(e.code, str(e))


class Attachment(BaseModel):
    name: str
    text: str


class SelectionSpan(BaseModel):
    path: str
    start: int     # code points into the saved file (the editor converts from UTF-16)
    end: int
    text: str


class ChatBody(BaseModel):
    message: str
    selection: str = ""
    selection_span: SelectionSpan | None = None   # where the selection is: an edit changes that occurrence
    open_path: str = ""
    model: str = ""
    reasoning: str = ""
    api_key: str = ""
    attachments: list[Attachment] = []


class RenameBody(BaseModel):
    path: str
    new_path: str


class FileBody(BaseModel):
    path: str
    text: str = ""
    base: str | None = None    # the text the editor started from: someone else's changes since are merged
    by: str = ""               # who saves, as shown to others
    force: bool = False        # save over changes to the same lines


class PulseBody(BaseModel):
    client: str = ""
    name: str = ""
    file: str = ""
    editing: bool = False


class PathBody(BaseModel):
    path: str


class PreviewBody(PathBody):
    text: str | None = None
    sheet: int = 0


class RestoreBody(BaseModel):
    version: int
    text_only: bool = False   # a version saved before versions kept their results: bring back its text only


@app.get("/api/projects")
def projects():
    return {"projects": workspace.list_projects(config.RUNS_DIR)}


@app.post("/api/projects/import")
async def import_project(files: list[UploadFile] = File(default=[])):
    """Open an existing LaTeX project (e.g. an Overleaf download) in the editor."""
    uploads = [(up.filename or "", await up.read()) for up in files or []]
    pid = f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:8]}"
    run = os.path.join(config.RUNS_DIR, pid)
    try:
        main = ingest.unpack_project(uploads, os.path.join(run, "paper"))
        os.makedirs(os.path.join(run, "workspace"), exist_ok=True)
        open(os.path.join(run, "workspace", "imported"), "w").close()
        workspace.load_state(run, main)
    except (ingest.InputError, workspace.WorkspaceError) as e:
        shutil.rmtree(run, ignore_errors=True)
        raise HTTPException(400, str(e))
    return {"id": pid}


@app.get("/api/projects/{pid}")
def project(pid: str):
    return _ws(workspace.summary, _run(pid))


@app.delete("/api/projects/{pid}")
def project_delete_all(pid: str):
    run = os.path.join(config.RUNS_DIR, pid)
    if any(j.status == "running" and os.path.abspath(j.run_dir) == os.path.abspath(run) for j in JOBS.values()):
        raise HTTPException(409, "This paper is still being written. Cancel the run first.")
    return {"moved_to": _ws(workspace.delete_project, config.RUNS_DIR, pid)}


@app.get("/api/projects/{pid}/file")
def project_file(pid: str, path: str):
    return _ws(workspace.read_file, _run(pid), path)


@app.post("/api/projects/{pid}/preview")
def project_preview(pid: str, body: PreviewBody):
    return _ws(workspace.preview_file, _run(pid), body.path, body.text, body.sheet)


@app.get("/api/projects/{pid}/raw")
def project_raw(pid: str, path: str, download: bool = False):
    full = _ws(workspace.raw_path, _run(pid), path)
    if download:
        return FileResponse(full, filename=os.path.basename(full), headers={"Cache-Control": "no-store"})
    return FileResponse(full, headers={"Cache-Control": "no-store"})


@app.post("/api/projects/{pid}/file")
def project_save(pid: str, body: FileBody):
    run = _run(pid)
    out = _ws(workspace.save_file, run, body.path, body.text, body.base, body.by.strip()[:40], body.force)
    presence.saved(run, out["saved"]["path"], body.by.strip()[:40], out["saved"]["hash"])
    return out


@app.post("/api/projects/{pid}/pulse")
def project_pulse(pid: str, body: PulseBody):
    """Every few seconds from each open editor: who else is here, and whether the project or the open file changed."""
    return presence.pulse(_run(pid), body.client, body.name, body.file, body.editing)


@app.post("/api/projects/{pid}/new")
def project_new(pid: str, body: PathBody):
    return _ws(workspace.new_file, _run(pid), body.path)


@app.post("/api/projects/{pid}/folder")
def project_new_folder(pid: str, body: PathBody):
    return _ws(workspace.new_folder, _run(pid), body.path)


@app.post("/api/projects/{pid}/copy")
def project_copy(pid: str, body: RenameBody):
    return _ws(workspace.copy_file, _run(pid), body.path, body.new_path)


@app.post("/api/projects/{pid}/delete")
def project_delete(pid: str, body: PathBody):
    return _ws(workspace.delete_file, _run(pid), body.path)


@app.post("/api/projects/{pid}/upload")
async def project_upload(pid: str, files: list[UploadFile] = File(default=[]), folder: str = Form("")):
    run = _run(pid)
    uploads = [(up.filename or "file", await up.read()) for up in files or []]
    return _ws(workspace.upload, run, uploads, folder)


@app.post("/api/projects/{pid}/main")
def project_main(pid: str, body: PathBody):
    return _ws(workspace.set_main, _run(pid), body.path)


@app.post("/api/projects/{pid}/chat")
def project_chat(pid: str, body: ChatBody):
    key = body.api_key.strip() or os.environ.get("OPENROUTER_API_KEY", "")
    return _ws(workspace.chat, _run(pid), body.message, body.selection, body.open_path,
               body.model.strip() or DEFAULT_WRITER, key, [a.model_dump() for a in body.attachments],
               body.reasoning, body.selection_span.model_dump() if body.selection_span else None)


@app.post("/api/projects/{pid}/chat/clear")
def project_chat_clear(pid: str):
    return _ws(workspace.clear_chat, _run(pid))


@app.get("/api/projects/{pid}/chat/status")
def project_chat_status(pid: str):
    return workspace.chat_status(_run(pid))


@app.post("/api/projects/{pid}/rename")
def project_rename(pid: str, body: RenameBody):
    return _ws(workspace.rename_file, _run(pid), body.path, body.new_path)


@app.get("/api/projects/{pid}/synctex/forward")
def project_sync_forward(pid: str, path: str, line: int):
    return _ws(workspace.sync_forward, _run(pid), path, line)


@app.get("/api/projects/{pid}/synctex/inverse")
def project_sync_inverse(pid: str, page: int, x: float, y: float):
    return _ws(workspace.sync_inverse, _run(pid), page, x, y)


@app.post("/api/projects/{pid}/stop")
def project_stop(pid: str):
    workspace.stop(_run(pid))
    return {"ok": True}


@app.post("/api/projects/{pid}/restore")
def project_restore(pid: str, body: RestoreBody):
    run = _run(pid)
    vjobs.cancel_run(run)   # a check of the text before the restore is of no use
    return _ws(workspace.restore, run, body.version, body.text_only)


class UndoChangeBody(BaseModel):
    version: int  # the version the AI edit created
    change: int   # the change's id within that edit


@app.post("/api/projects/{pid}/undo-change")
def project_undo_change(pid: str, body: UndoChangeBody):
    return _ws(workspace.undo_change, _run(pid), body.version, body.change)


@app.get("/api/projects/{pid}/docinfo")
def project_docinfo(pid: str):
    return _ws(workspace.doc_info, _run(pid))


@app.get("/api/projects/{pid}/outline")
def project_outline(pid: str):
    return _ws(workspace.outline, _run(pid))


@app.get("/api/projects/{pid}/compare")
def project_compare(pid: str, a: int, b: int = 0):
    return _ws(workspace.compare_versions, _run(pid), a, b)


class RestorePartBody(BaseModel):
    version: int
    key: str        # the change as the comparison showed it: refused (409) when it isn't there any more
    line: int = 0


@app.post("/api/projects/{pid}/restore-part")
def project_restore_part(pid: str, body: RestorePartBody):
    return _ws(workspace.restore_part, _run(pid), body.version, body.key, body.line)


# ----- evidence: results files kept as immutable snapshots (paperscriptor/evidence) -----
def _ev(fn, *args, **kw):
    try:
        return fn(*args, **kw)
    except evidence.EvidenceError as e:
        raise HTTPException(e.code, str(e))


def _ev_mapping(text: str):
    if not (text or "").strip():
        return None
    try:
        return json.loads(text)
    except ValueError:
        raise HTTPException(400, "The mapping isn't valid JSON.")


@app.get("/api/projects/{pid}/evidence")
def evidence_sources(pid: str):
    run = _run(pid)
    if not evidence.has_store(run):  # projects made before v2 open as before, without creating a store
        return {"sources": [], "excerpts": []}
    store = evidence.open_store(run)
    sources = store.list_sources()
    for s in sources:   # made from experiment runs: a refresh takes run folders, read with the source's settings
        s["experiments"] = s["kind"] == "table" and (s["display_name"] or "").lower().endswith(".json") and \
            experiments.source_document(store, s["id"]) is not None
    return {"sources": sources, "excerpts": store.excerpts()}


@app.post("/api/projects/{pid}/evidence/preview")
async def evidence_preview(pid: str, file: UploadFile = File(...), mapping: str = Form("")):
    store = evidence.open_store(_run(pid))
    return _ev(store.preview, file.filename or "", await file.read(), _ev_mapping(mapping))


@app.post("/api/projects/{pid}/evidence/import")
async def evidence_import(pid: str, file: UploadFile = File(...), mapping: str = Form(""), confirm: bool = Form(False)):
    """Import a results file (a new snapshot when the content or mapping changed). Returns the snapshot and, when the
    source had one before, the differences from it by result identity."""
    store = evidence.open_store(_run(pid))
    name = os.path.basename((file.filename or "").replace("\\", "/"))
    previous = None
    try:
        previous = store.get_source(name)["active_snapshot_id"]
    except evidence.EvidenceError:
        pass
    snap = _ev(store.import_table, name, await file.read(), _ev_mapping(mapping), origin="web", confirm=confirm)
    diff = store.diff(previous, snap["id"]) if previous and previous != snap["id"] else None
    return {"snapshot": snap, "diff": diff}


class EvidenceMappingBody(BaseModel):
    source: str
    mapping: dict
    confirmed: bool = True


@app.post("/api/projects/{pid}/evidence/mapping")
def evidence_mapping(pid: str, body: EvidenceMappingBody):
    """Save the author's columns for a source: its content is read again with them (a new snapshot). The diff says
    which results changed, appeared or disappeared, by identity."""
    store = _table_store(pid)
    previous = _ev(store.get_source, body.source)["active_snapshot_id"]
    snap = _ev(store.set_mapping, body.source, body.mapping, body.confirmed)
    diff = store.diff(previous, snap["id"]) if previous and previous != snap["id"] else None
    return {"snapshot": snap, "diff": diff}


class SourcePreviewBody(BaseModel):
    mapping: dict | None = None    # None: the source's saved mapping


@app.post("/api/projects/{pid}/evidence/sources/{ref}/preview")
def evidence_source_preview(pid: str, ref: str, body: SourcePreviewBody | None = None):
    """What a results file already in the project gives with other columns, without saving anything."""
    store = _table_store(pid)
    src = _ev(store.get_source, ref)
    if src["kind"] != "table" or not src["active_snapshot_id"]:
        raise HTTPException(400, f"'{src['display_name']}' is not a results table.")
    content = store.content(src["active_snapshot_id"])
    return _ev(store.preview, src["display_name"], content, body.mapping if body else None)


def _table_store(pid: str):
    run = _run(pid)
    if not evidence.has_store(run):    # don't create a store just to say there is nothing in it
        raise HTTPException(404, "This project has no results files yet.")
    return evidence.open_store(run)


@app.get("/api/projects/{pid}/evidence/observations")
def evidence_observations(pid: str, source: str = "", snapshot: str = ""):
    store = evidence.open_store(_run(pid))
    return {"observations": _ev(store.observations, snapshot_id=snapshot or None, source=source or None)}


@app.get("/api/projects/{pid}/evidence/diff")
def evidence_diff(pid: str, old: str, new: str):
    store = evidence.open_store(_run(pid))
    _ev(store.snapshot, old)
    _ev(store.snapshot, new)
    return store.diff(old, new)


class ExcerptBody(BaseModel):
    source: str
    start: int
    end: int
    text: str
    note: str = ""


@app.post("/api/projects/{pid}/evidence/excerpts")
def evidence_excerpt(pid: str, body: ExcerptBody):
    return _ev(evidence.open_store(_run(pid)).add_excerpt, body.source, body.start, body.end, body.text, body.note)


# ----- verification: claims in the paper checked against the evidence (paperscriptor/verification) -----
def _claims_view(rep: dict | None, status: str = "", file: str = "") -> dict:
    if rep is None:
        return {"report": None}
    claims = [c for c in rep["claims"] if (not status or c["status"] in status.split(","))
              and (not file or c["anchor"]["path"] == file)]
    head = {k: rep[k] for k in ("revision", "evidence_version", "freshness", "summary", "message", "coverage",
                                "created", "main")}
    return {"report": head, "claims": claims}


class ScanBody(BaseModel):
    expected_revision: str = ""
    background: bool | None = None   # None: in the background when the paper is long (vjobs.BACKGROUND_CHARS)


@app.post("/api/projects/{pid}/evidence/scan")
def evidence_scan(pid: str, body: ScanBody | None = None):
    """Check the paper against the evidence (no model). A short paper is checked in the request; a long one (or
    background=true) in a job: the answer is then 202 {"job": ...}, to poll at /evidence/scan/{job_id}. The
    response says whether the files changed after the caller's expected revision, so a page can drop results
    computed for older text."""
    run = _run(pid)
    body = body or ScanBody()
    background = body.background
    if background is None:
        background = _ws(vreport.current_revision, run)[1] > vjobs.BACKGROUND_CHARS
    if background:
        job = vjobs.start(run, body.expected_revision)
        return JSONResponse({"job": job.view()}, status_code=202)
    vjobs.cancel_run(run)   # this check is newer than any background one
    rep = _ws(vreport.verify_project, run)
    view = _claims_view(rep)
    view["saved"] = evidence.has_store(run)
    view["superseded"] = bool(body.expected_revision and body.expected_revision != rep["revision"])
    return view


def _scan_job(pid: str, job_id: str) -> vjobs.ScanJob:
    job = vjobs.get(job_id)
    if job is None or job.run != _run(pid):
        raise HTTPException(404, "This check is no longer known. Check again.")
    return job


@app.get("/api/projects/{pid}/evidence/scan/{job_id}")
def evidence_scan_job(pid: str, job_id: str):
    """A background check: its phase while it runs; the findings once it is done."""
    job = _scan_job(pid, job_id)
    out: dict = {"job": job.view()}
    if job.status == "done" and job.result is not None:
        out.update(_claims_view(job.result))
        out["saved"] = evidence.has_store(job.run)
        out["superseded"] = job.superseded or bool(job.expected_revision and
                                                    job.expected_revision != job.result["revision"])
    return out


@app.post("/api/projects/{pid}/evidence/scan/{job_id}/cancel")
def evidence_scan_cancel(pid: str, job_id: str):
    """Stop a background check. It saves nothing; the last saved report stays."""
    _scan_job(pid, job_id)
    return {"job": vjobs.cancel(job_id).view()}


@app.get("/api/projects/{pid}/evidence/claims")
def evidence_claims(pid: str, status: str = "", file: str = ""):
    run = _run(pid)
    view = _claims_view(vreport.latest_report(run), status, file)
    view["has_evidence"] = evidence.has_store(run) and bool(evidence.open_store(run).list_sources())
    return view


@app.get("/api/projects/{pid}/evidence/claims/{claim_id}")
def evidence_claim(pid: str, claim_id: str):
    detail = vreport.claim_detail(_run(pid), claim_id)
    if detail is None:
        raise HTTPException(404, "This finding is no longer in the latest check. Rescan.")
    return detail


class LinkBody(BaseModel):
    claim_id: str
    logical_key: str = ""          # empty: remove the author's link
    expected_revision: str = ""


@app.post("/api/projects/{pid}/evidence/links")
def evidence_link(pid: str, body: LinkBody):
    """Link a claim to one result (by its identity, so the link survives new snapshots of the same file)."""
    run = _run(pid)
    rep = vreport.latest_report(run)
    claim = vreport.find_claim(rep, body.claim_id) if rep else None
    if claim is None:
        raise HTTPException(404, "This finding is no longer in the latest check. Rescan.")
    if rep["freshness"] != "current" or (body.expected_revision and body.expected_revision != rep["revision"]):
        raise HTTPException(409, "The paper or the results changed since this check. Rescan, then link again.")
    if claim["type"] != "value":
        raise HTTPException(400, "Only a single reported value can be linked to a result.")
    store = evidence.open_store(run)
    if body.logical_key:
        obs = store.observations(key=body.logical_key)
        if not obs:
            raise HTTPException(400, "That result isn't in this project's current evidence.")
        wanted = claim["context"].get("metric")
        wanted = set(wanted) if isinstance(wanted, list) else {wanted}
        if obs[0]["metric"] not in wanted:
            raise HTTPException(400, f"That result is {obs[0]['metric']}, but the sentence reports "
                                     f"{' or '.join(sorted(map(str, wanted)))}.")
    store.add_decision(body.claim_id, rep["revision"], rep["evidence_version"],
                       "link" if body.logical_key else "unlink", json.dumps({"logical_key": body.logical_key}))
    new = vreport.verify_project(run)
    return {"claim": vreport.find_claim(new, body.claim_id), "report": _claims_view(new)["report"]}


class DecisionBody(BaseModel):
    claim_id: str
    action: str = "exception"
    reason: str


@app.post("/api/projects/{pid}/evidence/decisions")
def evidence_decision(pid: str, body: DecisionBody):
    """Explain why a finding is acceptable. It is recorded with the paper and evidence versions and shown with the
    finding; the finding keeps its status."""
    run = _run(pid)
    rep = vreport.latest_report(run)
    if body.action != "exception":
        raise HTTPException(400, "Unknown action.")
    if not body.reason.strip():
        raise HTTPException(400, "Write a short reason.")
    if not rep or not vreport.find_claim(rep, body.claim_id):
        raise HTTPException(404, "This finding is no longer in the latest check. Rescan.")
    d = evidence.open_store(run).add_decision(body.claim_id, rep["revision"], rep["evidence_version"], "exception",
                                              body.reason.strip()[:1000])
    new = vreport.verify_project(run)
    return {"decision": d, "claim": vreport.find_claim(new, body.claim_id)}


# ----- experiment runs (W&B exports) -----
async def _run_files(files: list[UploadFile], paths: list[str]) -> list:
    """Uploaded files with their paths inside the chosen folder (sent apart: browsers send only the base name)."""
    out = []
    for i, f in enumerate(files):
        rel = paths[i] if i < len(paths) and paths[i] else (f.filename or f"file{i}")
        out.append((rel.replace("\\", "/"), await f.read()))
    return out


def _ev_profile(text: str):
    if not (text or "").strip():
        return None
    try:
        return json.loads(text)
    except ValueError:
        raise HTTPException(400, "The import settings aren't valid JSON.")


class RunsFetchBody(BaseModel):
    project: str
    runs: list[str] = []


@app.post("/api/projects/{pid}/evidence/runs/fetch")
def evidence_runs_fetch(pid: str, body: RunsFetchBody):
    """Runs read from W&B with its client (blocked unless the network mode allows 'trackers'), returned as the
    export files the browser then previews and imports like files it chose itself."""
    _run(pid)
    files = _ev(experiments.fetch_wandb, body.project, body.runs)
    return {"files": [{"path": p, "text": data.decode("utf-8")} for p, data in files]}


@app.post("/api/projects/{pid}/evidence/runs/preview")
async def evidence_runs_preview(pid: str, files: list[UploadFile] = File(...), paths: list[str] = Form([]),
                                profile: str = Form(""), tracker: str = Form("wandb")):
    """What importing these exported runs would give (runs, settings, checks, first values); saves nothing."""
    _run(pid)
    return _ev(experiments.preview, await _run_files(files, paths), _ev_profile(profile), tracker)


@app.post("/api/projects/{pid}/evidence/runs/import")
async def evidence_runs_import(pid: str, files: list[UploadFile] = File(...), paths: list[str] = Form([]),
                               profile: str = Form(""), name: str = Form(""), tracker: str = Form("wandb")):
    """Import exported runs as one results source (default name <tracker>_runs.json)."""
    p = _ev_profile(profile)
    return _ev(experiments.import_runs, _run(pid), name.strip() or f"{tracker}_runs.json",
               await _run_files(files, paths), p, tracker, origin="web", confirm=p is not None)


@app.post("/api/projects/{pid}/evidence/runs/refresh")
async def evidence_runs_refresh(pid: str, source: str = Form(...), files: list[UploadFile] = File(...),
                                paths: list[str] = Form([])):
    """New exports for a source made from runs: read with its own settings and staged like any refresh."""
    run = _run(pid)
    if not evidence.has_store(run):
        raise HTTPException(404, "This project has no results yet.")
    data, mapping, _ = _ev(experiments.refresh_data, evidence.open_store(run), source,
                           await _run_files(files, paths))
    return vrefresh._public(_rf(vrefresh.stage, run, source, data, mapping, origin="web-runs"))


# ----- results refresh: a rerun's file replaces a source after the author reviewed what it changes in the paper -----
def _rf(fn, *args, **kw):
    try:
        return fn(*args, **kw)
    except vrefresh.RefreshError as e:
        raise HTTPException(e.code, {"message": str(e), **e.details} if e.details else str(e))
    except workspace.WorkspaceError as e:
        raise HTTPException(e.code, str(e))


@app.post("/api/projects/{pid}/evidence/refresh")
async def evidence_refresh(pid: str, file: UploadFile = File(...), source: str = Form(""), mapping: str = Form("")):
    """Stage the new version of a results file (source: the file it replaces; default: the same name) and list every
    statement it affects, with exact replacements where they are safe. Nothing changes until apply."""
    run = _run(pid)
    name = source.strip() or os.path.basename((file.filename or "").replace("\\", "/"))
    prop = _rf(vrefresh.stage, run, name, await file.read(), _ev_mapping(mapping))
    return vrefresh._public(prop)


@app.get("/api/projects/{pid}/evidence/refresh")
def evidence_refresh_undoable(pid: str):
    """The latest applied refresh that can still be undone on its own (after reopening the project), or null."""
    return {"undoable": _rf(vrefresh.undoable, _run(pid))}


@app.get("/api/projects/{pid}/evidence/refresh/{rid}")
def evidence_refresh_get(pid: str, rid: str):
    return _rf(vrefresh.public, _run(pid), rid)


class RefreshApplyBody(BaseModel):
    accept: list[str] | None = None   # replacement ids to write; None: all of them
    allow_new_errors: bool = False    # write even if the new text adds LaTeX errors


@app.post("/api/projects/{pid}/evidence/refresh/{rid}/apply")
def evidence_refresh_apply(pid: str, rid: str, body: RefreshApplyBody | None = None):
    """Write the accepted replacements and make the new results active, as one version (409 when the paper or the
    results changed since the refresh was prepared; 422 with detail.compile when the new text adds LaTeX errors,
    unless allow_new_errors)."""
    vjobs.cancel_run(_run(pid))
    return _rf(vrefresh.apply, _run(pid), rid, body.accept if body else None,
               bool(body and body.allow_new_errors))


@app.post("/api/projects/{pid}/evidence/refresh/{rid}/cancel")
def evidence_refresh_cancel(pid: str, rid: str):
    return _rf(vrefresh.cancel, _run(pid), rid)


@app.post("/api/projects/{pid}/evidence/refresh/{rid}/undo")
def evidence_refresh_undo(pid: str, rid: str):
    """Put back the paper's text and the previous results together."""
    vjobs.cancel_run(_run(pid))
    return _rf(vrefresh.undo, _run(pid), rid)


@app.get("/api/projects/{pid}/evidence/export")
def evidence_export(pid: str, format: str = "md"):
    from fastapi.responses import Response
    rep = vreport.latest_report(_run(pid))
    if rep is None:
        raise HTTPException(404, "Check the paper first.")
    fmt = "json" if format == "json" else "md"
    return Response(vreport.export(rep, fmt), media_type="application/json" if fmt == "json" else "text/markdown",
                    headers={"Content-Disposition": f'attachment; filename="results-check.{fmt}"'})


class CommentBody(BaseModel):
    path: str
    line: int = 1
    anchor: str = ""
    text: str


class CommentUpdate(BaseModel):
    id: int
    resolved: bool | None = None
    delete: bool = False


@app.post("/api/projects/{pid}/comments")
def project_add_comment(pid: str, body: CommentBody):
    return _ws(workspace.add_comment, _run(pid), body.path, body.line, body.anchor, body.text)


@app.post("/api/projects/{pid}/comments/update")
def project_update_comment(pid: str, body: CommentUpdate):
    return _ws(workspace.update_comment, _run(pid), body.id, body.resolved, body.delete)


class AcceptBody(BaseModel):
    version: int | None = None  # None: every change still waiting for review
    change: int | None = None   # None: every change of that edit


@app.post("/api/projects/{pid}/accept-changes")
def project_accept_changes(pid: str, body: AcceptBody):
    return _ws(workspace.accept_changes, _run(pid), body.version, body.change)


@app.post("/api/projects/{pid}/compile")
def project_compile(pid: str):
    return _ws(workspace.compile_run, _run(pid))


class FixBody(BaseModel):
    ids: list[str] | None = None   # None: every issue that needs no model


class VersionBody(BaseModel):
    version: str                   # review or final


class GuidelinesBody(BaseModel):
    text: str = ""


class ReviewBody(BaseModel):
    model: str = ""
    reasoning: str = ""
    api_key: str = ""


@app.get("/api/projects/{pid}/issues")
def project_issues(pid: str):
    return _ws(workspace.list_issues, _run(pid))


@app.post("/api/projects/{pid}/fix")
def project_fix(pid: str, body: FixBody | None = None):
    """Fix issues that need no model, as one new version."""
    return _ws(workspace.fix, _run(pid), body.ids if body else None)


@app.post("/api/projects/{pid}/paper-version")
def project_paper_version(pid: str, body: VersionBody):
    """The review version (anonymous) or the camera-ready one."""
    return _ws(workspace.set_version, _run(pid), body.version)


@app.post("/api/projects/{pid}/guidelines")
def project_guidelines(pid: str, body: GuidelinesBody):
    return _ws(workspace.set_guidelines, _run(pid), body.text)


@app.post("/api/projects/{pid}/issues/review")
def project_review_rules(pid: str, body: ReviewBody):
    key = body.api_key.strip() or os.environ.get("OPENROUTER_API_KEY", "")
    return _ws(workspace.review_rules, _run(pid), body.model.strip() or DEFAULT_WRITER, key, body.reasoning)


def _asked(body: ReviewBody) -> tuple[str, str, str]:
    return body.model.strip() or DEFAULT_WRITER, body.api_key.strip() or os.environ.get("OPENROUTER_API_KEY", ""), body.reasoning


class SourcesBody(ReviewBody):
    ask: bool = True         # compare the sentences with the abstracts (needs a model)


@app.post("/api/projects/{pid}/sources")
def project_sources(pid: str, body: SourcesBody):
    """Look up the cited papers: retracted? does each support the sentence that cites it?"""
    model, key, reasoning = _asked(body)
    return _ws(workspace.sources.check, _run(pid), model if body.ask else "", key, reasoning)


@app.post("/api/projects/{pid}/gaps")
def project_gaps(pid: str, body: ReviewBody):
    """Ask a model which claims of the paper no experiment backs up."""
    return _ws(workspace.gaps.check, _run(pid), *_asked(body))


@app.get("/api/projects/{pid}/gaps/plan")
def project_gaps_plan(pid: str):
    """The runs to do, as rows for the author's results files."""
    return {"files": _ws(workspace.gaps.plan, _run(pid))}


class GapBody(BaseModel):
    skip: bool = True


@app.put("/api/projects/{pid}/gaps/{gap}")
def project_gaps_skip(pid: str, gap: str, body: GapBody):
    return _ws(workspace.gaps.skip, _run(pid), gap, body.skip)


class ReviewsBody(ReviewBody):
    text: str = ""
    note: str = ""           # what the author wants the reply to say
    edit: bool = True        # may the paper change too?


class PointBody(BaseModel):
    reply: str | None = None
    ask: str | None = None
    done: bool | None = None


@app.get("/api/projects/{pid}/reviews")
def project_reviews(pid: str):
    """The reviewers' points, the reply to each, and what in a reply isn't true of the paper."""
    return _ws(workspace.reviews.view, _run(pid))


@app.post("/api/projects/{pid}/reviews")
def project_reviews_add(pid: str, body: ReviewsBody):
    return _ws(workspace.reviews.add, _run(pid), body.text, *_asked(body))


@app.delete("/api/projects/{pid}/reviews")
def project_reviews_clear(pid: str):
    return _ws(workspace.reviews.clear, _run(pid))


@app.post("/api/projects/{pid}/reviews/{point}/answer")
def project_reviews_answer(pid: str, point: int, body: ReviewsBody):
    """Write the reply to one point and make the change it needs (through the chat)."""
    run = _run(pid)
    seen = _ws(workspace.reviews.answer, run, point, *_asked(body), body.note, body.edit)
    return {**workspace.summary(run), "reviews": seen}


@app.put("/api/projects/{pid}/reviews/{point}")
def project_reviews_change(pid: str, point: int, body: PointBody):
    return _ws(lambda: workspace.reviews.change(_run(pid), point, reply=body.reply, ask=body.ask, done=body.done))


@app.delete("/api/projects/{pid}/reviews/{point}")
def project_reviews_drop(pid: str, point: int):
    return _ws(lambda: workspace.reviews.change(_run(pid), point, delete=True))


@app.post("/api/projects/{pid}/reviews/passages/{passage}")
def project_reviews_point(pid: str, passage: int):
    """Answer a passage that was not taken for a point."""
    return _ws(workspace.reviews.make_point, _run(pid), passage)


@app.get("/api/projects/{pid}/reviews/letter")
def project_reviews_letter(pid: str, fmt: str = "md"):
    text = _ws(workspace.reviews.letter, _run(pid), fmt)
    return Response(text, media_type="text/plain; charset=utf-8", headers={"Content-Disposition": f'attachment; filename="response-to-reviews.{fmt}"',
                                                                         "Cache-Control": "no-store"})


class LiveBody(BaseModel):
    kind: str
    spec: dict
    name: str = ""
    caption: str = ""
    path: str = ""           # the figure or table to change; empty makes a new one
    file: str = ""           # where a new one goes: the paragraph at this line of this file
    line: int | None = None
    insert: bool = True


@app.get("/api/projects/{pid}/live")
def project_live(pid: str):
    """The figures and tables made from the results, and what new ones can show."""
    return _ws(workspace.live_options, _run(pid))


class BetterBody(BaseModel):
    measure: str
    better: str | None = None


@app.put("/api/projects/{pid}/evidence/better")
def evidence_better(pid: str, body: BetterBody):
    """Which way is better for a measure: higher, lower, "" (neither) or null (what its name says)."""
    run = _run(pid)
    have = _ws(workspace.live.say_better, run, body.measure, body.better)
    return {**have, "project": _ws(workspace.summary, run)}


@app.post("/api/projects/{pid}/live/preview")
def project_live_preview(pid: str, body: LiveBody):
    return _ws(workspace.live_preview, _run(pid), body.kind, body.spec)


@app.post("/api/projects/{pid}/live")
def project_live_save(pid: str, body: LiveBody):
    run = _run(pid)
    made = _ws(workspace.live_save, run, body.kind, body.spec, body.name, body.caption, body.path, body.file, body.line, body.insert)
    return {**workspace.summary(run), "made": made}


@app.get("/api/projects/{pid}/pdf")
def project_pdf(pid: str, download: bool = False):
    path = _ws(workspace.pdf_path, _run(pid))
    if not path:
        raise HTTPException(404, "No PDF yet.")
    if download:  # "Download PDF" button: save as a file instead of showing it
        stem = os.path.splitext(os.path.basename(path))[0]
        return FileResponse(path, media_type="application/pdf", filename="paper.pdf" if stem == "main" else f"{stem}.pdf",
                            headers={"Cache-Control": "no-store"})
    return FileResponse(path, media_type="application/pdf", headers={"Cache-Control": "no-store"})


def _remove(path: str) -> None:
    with contextlib.suppress(OSError):
        os.remove(path)


@app.get("/api/projects/{pid}/zip")
def project_zip(pid: str, anyway: bool = False):
    """anyway: also when a figure or table can't be made from the results."""
    path = _ws(workspace.download_zip, _run(pid), anyway)
    return FileResponse(path, filename="paper.zip", background=BackgroundTask(_remove, path))


@app.get("/api/latex")
def latex_status():
    return latex.status()


@app.post("/api/latex/setup")
def latex_setup():
    try:
        net.check("downloads", what="Downloading the LaTeX engine")
    except net.NetworkBlocked as e:
        raise HTTPException(400, str(e))
    latex.install_tectonic()
    return latex.status()


def serve(port: int | None = None, open_browser: bool = True):
    port = port or config.PORT
    if config.sharing() and not config.SHARE_PASSWORD:
        raise SystemExit(f"\n  HOST={config.HOST} lets other computers open PaperScriptor, so it needs a password.\n"
                         "  Add SHARE_PASSWORD=<a password> to .env (and give it to the people you share with),\n"
                         "  or remove HOST from .env to use the app on this computer only.\n")
    url = f"http://127.0.0.1:{port}" if config.sharing() else f"http://{config.HOST}:{port}"
    print(f"\n  PaperScriptor is running at {url}\n  Outputs are saved in {config.RUNS_DIR}\n")
    if config.sharing():
        others = [f"http://{a}:{port}" for a in sharing.lan_addresses()] or [f"http://<this computer's IP>:{port}"]
        print("  Shared on the network. Others open " + " or ".join(others) + "\n  and sign in with SHARE_PASSWORD."
              " Windows may ask once to allow it through the firewall: allow it on private networks.\n")
    if open_browser:
        threading.Timer(1.5, lambda: webbrowser.open(url)).start()
    uvicorn.run(app, host=config.HOST, port=port, log_level="warning")


if __name__ == "__main__":
    serve()
