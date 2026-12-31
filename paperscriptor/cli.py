"""Command-line interface for PaperScriptor. Everything the web app does, from a terminal.

Run it as `paperscriptor <command>` (after `pip install -e .`) or `python -m paperscriptor <command>`.
With no command, it starts the web app.

Examples
  paperscriptor write my_study_folder/ --template nature
  paperscriptor write --idea notes.md --log results.csv --template nature
  paperscriptor write my_study_folder/ --template ieee_kit.zip --author "Ada Lovelace; Univ. of London; ada@lon.ac.uk"
  paperscriptor import my-overleaf-project.zip
  paperscriptor list
  paperscriptor ask last "Shorten the abstract to 150 words"
  paperscriptor ask last "Add citations for the claims in the introduction" --file sections/intro.tex
  paperscriptor compile last
  paperscriptor undo last
  paperscriptor export last -o paper.zip
  paperscriptor serve
  paperscriptor ask last "Tighten the intro" --model ollama/qwen3:14b   # fully local
  paperscriptor pull bartowski/Inkling-2-Mini-GGUF                     # local model from Hugging Face
  paperscriptor write my_study_folder/ --reasoning low                  # think less, pay less
  paperscriptor --offline write my_study_folder/ --writer ollama/qwen3:14b --no-literature
  paperscriptor --network hybrid --allow literature write my_study_folder/ --writer ollama/qwen3:14b
  paperscriptor network                                                 # what is sent where
  paperscriptor evidence last import results.csv --mapping mapping.json  # keep a results file as evidence
  paperscriptor evidence last show results.csv                          # its values and where each one is
  paperscriptor evidence last runs wandb/ history.csv --preview         # W&B runs: what would be imported
  paperscriptor evidence last runs --wandb lab/toy --preview           # the same, read from W&B (pip install wandb)
  paperscriptor evidence last refresh rerun.csv --name results.csv      # new results: what they change in the paper
  paperscriptor evidence last apply r_1a2b3c4d5e --accept i1,i2         # write those replacements (undo RID: back)
  paperscriptor verify last                                             # check the paper's numbers against them

PROJECT can be "last" (the most recently changed paper), a full id from `list`, or its start or end
(e.g. the last 8 characters).
The OpenRouter key comes from --api-key, the OPENROUTER_API_KEY environment variable, or the .env file.
You need it only for cloud models (OpenRouter). Local models (ollama/<model>) need no key.

Network modes (--network, or PAPERSCRIPTOR_NETWORK in .env):
  offline  only models on this computer; no reference check, web search, price list, W&B or downloads
  hybrid   models on this computer, plus the services you name with --allow
           (remote_models, literature, web_search, prices, trackers, downloads)
  cloud    every service (the default, as in earlier versions)
"""

import argparse
import os
import shutil
import sys
import threading
import time

import json

from . import config, diagnosis, evidence, fit, ingest, journal, latex, llm, locking, net, pipeline, server, workspace
from .evidence import experiments
from .verification import refresh as vrefresh

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")


class CliError(Exception):
    pass


EFFORT_CHOICES = ["default", *llm.EFFORTS]
EFFORT_HELP = ("how long the model thinks before answering: default lets the model decide; none is cheapest, "
               "high costs more output tokens. Ignored by models without reasoning and by local models")


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def resolve(project: str) -> str:
    """Turn 'last', a full id or an id prefix into a run folder."""
    projects = workspace.list_projects(config.RUNS_DIR)
    if not projects:
        raise CliError("There are no papers yet. Use `write` or `import` first.")
    if project in ("last", "latest", ""):
        pid = projects[0]["id"]
    else:
        hits = [p["id"] for p in projects if p["id"] == project] or \
               [p["id"] for p in projects if p["id"].startswith(project) or p["id"].endswith(project)]
        if not hits:
            raise CliError(f"No paper matches '{project}'. Run `paperscriptor list` to see them.")
        if len(hits) > 1:
            raise CliError(f"'{project}' matches several papers: {', '.join(hits)}")
        pid = hits[0]
    run = workspace.run_dir(config.RUNS_DIR, pid)
    if journal.recover(run):   # a change that was interrupted is rolled back before anything else
        print("A change that was interrupted earlier was rolled back first.", file=sys.stderr)
    return run


def read_doc(path: str, keep: list | None = None) -> str:
    """Text of a document. keep: a list that receives the raw file too (for the evidence store)."""
    with open(path, "rb") as f:
        data = f.read()
    text, warning = ingest.extract_text(os.path.basename(path), data)
    if warning:
        print(f"  note: {os.path.basename(path)}: {warning}")
    if keep is not None:
        keep.append({"name": os.path.basename(path), "data": data, "text": text, "origin": "cli-file"})
    return text


def split_suffix(arg: str, choices=None) -> tuple[str, str]:
    """'file.pdf:results' -> ('file.pdf', 'results'); keeps Windows drive letters like C:\\x intact."""
    if ":" in arg and not os.path.exists(arg):
        path, _, extra = arg.rpartition(":")
        if path and (choices is None or extra in choices):
            return path, extra
    return arg, ""


def need_key(args, *models) -> str:
    """The OpenRouter key; not needed when every model used is local (ollama/<model>). Models that the network
    policy doesn't allow are refused first, with what to do instead."""
    for m in models:
        problem = net.check_model(m, llm.is_local(m))
        if problem:
            raise CliError(problem)
    key = (args.api_key or os.environ.get("OPENROUTER_API_KEY", "")).strip()
    if not key and not (models and all(llm.is_local(m) for m in models)):
        raise CliError("No OpenRouter key. Pass --api-key, set OPENROUTER_API_KEY or put it in .env, "
                       "or use local models (ollama/<model>).")
    return key


def print_compile(d: dict):
    c = d.get("compile") or {}
    if not c.get("engine"):
        print("No LaTeX engine yet. Run `paperscriptor setup-latex` (or install MiKTeX / TeX Live).")
        return
    pdf = workspace.pdf_path(d["run_dir"])
    print(f"Compiled {c.get('main')} with {c.get('engine')} in {c.get('seconds')}s.")
    for m in c.get("missing") or []:
        print(f"  missing figure (placeholder used): {m['name']}  ({m['file']}, line {m['line']})")
    problems = c.get("problems") or []
    for p in problems:
        where = f"{p['file']}, line {p['line']}: " if p.get("file") and p.get("line") else ""
        print(f"  [{diagnosis.CAUSES[p['cause']]}] {where}{p['what']}\n      {p['fix']}")
    if diagnosis.verdict(problems):
        print(f"  {diagnosis.verdict(problems)}")
    if n := fit.can_fix(problems):
        print(f"  PaperScriptor can fix {n} of these: paperscriptor fix {os.path.basename(d['run_dir'])}")
    if c.get("message") and not c.get("pdf"):
        print(f"  {c['message']}")
    print(f"PDF: {pdf}" if pdf and c.get("pdf") else "No PDF was produced.")


# --------------------------------------------------------------------------- #
# Commands
# --------------------------------------------------------------------------- #
def cmd_write(args):
    docs, idea_parts, log_parts = [], [], []
    figures, raw = [], []
    if args.folder:
        try:
            found = ingest.collect_folder(args.folder)
        except ingest.InputError as e:
            raise CliError(str(e))
        docs += found["documents"]
        figures += found["figures"]
        raw += found.get("source_files") or []
        for line in found["notes"]:
            print(f"  {line}")
        for name, why in found["skipped"]:
            print(f"  skipped {name}: {why}")
    for path in args.idea or []:
        idea_parts.append(read_doc(path, raw))
    for path in args.log or []:
        log_parts.append(read_doc(path, raw))
    for arg in args.doc or []:
        path, role = split_suffix(arg, ("idea", "results", "both"))
        docs.append({"name": os.path.basename(path), "role": role or ingest.guess_role(path), "text": read_doc(path, raw)})
    for arg in args.figure or []:
        path, caption = split_suffix(arg)
        with open(path, "rb") as f:
            figures.append((os.path.basename(path), f.read(), caption))

    template, uploads = args.template, []
    if os.path.exists(template):  # a journal's own kit: .zip, folder or .tex file
        if os.path.isdir(template):
            for root, _, files in os.walk(template):
                for n in files:
                    full = os.path.join(root, n)
                    with open(full, "rb") as f:
                        uploads.append((os.path.relpath(full, template).replace("\\", "/"), f.read()))
        else:
            with open(template, "rb") as f:
                uploads.append((os.path.basename(template), f.read()))
        template = "__custom__"
    try:
        job, cfg = server.prepare_run(
            api_key=need_key(args, args.writer, *([] if args.no_literature else [args.searcher])), writer_model=args.writer, search_model=args.searcher, template=template,
            template_rules=args.rules or "", cutoff=args.cutoff or "", use_literature=not args.no_literature,
            use_web=args.web and not args.no_literature, refine_rounds=args.rounds,
            max_searches=args.max_searches, budget=args.budget, reasoning=args.reasoning, careful=args.careful,
            s2_api_key=os.environ.get("SEMANTIC_SCHOLAR_API_KEY", ""), openalex_api_key=os.environ.get("OPENALEX_API_KEY", ""),
            materials={"idea": "\n\n".join(idea_parts), "experimental_log": "\n\n".join(log_parts), "documents": docs,
                       "source_files": raw, "origin": "cli", "instructions": args.instructions or "", "guide": args.guide or "",
                       "authors": "\n".join(args.author or [])},
            figures=figures, template_uploads=uploads)
    except server.RunError as e:
        raise CliError(str(e))

    t = threading.Thread(target=pipeline.run_pipeline, args=(job, cfg), daemon=True)
    t.start()
    shown = 0
    try:
        while t.is_alive() or shown < len(job.logs):
            for line in job.logs[shown:]:
                print(line)
            shown = len(job.logs)
            time.sleep(0.5)
    except KeyboardInterrupt:
        print("\nStopping after the current model call...")
        job.cancel_requested = True
        t.join()
        for line in job.logs[shown:]:
            print(line)
    pid = os.path.basename(job.run_dir)
    if job.status == "done":
        print(f"\nDone. Project: {pid}\nFolder:  {job.run_dir}")
        if "paper.pdf" in job.files:
            print(f"PDF:     {job.files['paper.pdf']}")
        print(f'Next:    paperscriptor ask {pid[-8:]} "your change"   or   paperscriptor serve')
        return 0
    return 1


def cmd_import(args):
    uploads = []
    for path in args.paths:
        if os.path.isdir(path):
            for root, _, files in os.walk(path):
                for n in files:
                    full = os.path.join(root, n)
                    with open(full, "rb") as f:
                        uploads.append((os.path.join(os.path.basename(os.path.abspath(path)),
                                                     os.path.relpath(full, path)).replace("\\", "/"), f.read()))
        else:
            with open(path, "rb") as f:
                uploads.append((os.path.basename(path), f.read()))
    pid = f"{time.strftime('%Y%m%d-%H%M%S')}-{os.urandom(4).hex()}"
    run = os.path.join(config.RUNS_DIR, pid)
    try:
        main = ingest.unpack_project(uploads, os.path.join(run, "paper"))
        os.makedirs(os.path.join(run, "workspace"), exist_ok=True)
        open(os.path.join(run, "workspace", "imported"), "w").close()
        workspace.load_state(run, main)
    except (ingest.InputError, workspace.WorkspaceError) as e:
        shutil.rmtree(run, ignore_errors=True)
        raise CliError(str(e))
    d = workspace.summary(run)
    print(f"Imported {len(d['files'])} file(s) as project {pid}. Main file: {d['main']}")
    if len(d["main_candidates"]) > 1:
        print(f"Other documents you can compile: {', '.join(c for c in d['main_candidates'] if c != d['main'])}")
    return 0


def cmd_list(args):
    projects = workspace.list_projects(config.RUNS_DIR)
    if not projects:
        print("No papers yet.")
    for p in projects:
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(p["updated"]))
        print(f"{p['id']}  {when}  {'imported ' if p['imported'] else 'written  '}  {p['title']}")
    return 0


def cmd_guides(args):
    from . import writing_guides
    for g in writing_guides.list_guides():
        print(f"{g['id']}  {g['title']}{'' if g['builtin'] else '  (yours)'}")
        if g["source"]:
            print(f"    {g['source']}")
    print(f"\nUse one with:  paperscriptor write <folder> --guide <id>\nAdd your own: put a .md file with the rules in "
          f"{writing_guides.user_dir()}")
    return 0


def cmd_models(args):
    local = server.local_models()
    if not local:
        print(f"No local models found at {config.OLLAMA_URL}. Install Ollama, then e.g.:  ollama pull qwen3:14b")
    for m in local:
        print(m)
    print("\nAny OpenRouter model id also works, e.g. " + config.DEFAULT_WRITER)
    return 0


def cmd_pull(args):
    """Download a model from Hugging Face (or the Ollama library) into Ollama, picking the best build for the GPU."""
    name = args.model.strip()
    if "/" in name:
        try:
            repo, quant = llm.hf_repo(name)
            quant = args.quant or quant
            if not quant:
                info = llm.hf_gguf_files(repo)
                for f in info["files"]:
                    mark = "  <- best for your GPU" if f["quant"] == info["best"] else ("" if f["fits"] else "  (too big for the GPU)")
                    print(f"  {f['quant']:<16} {f['size_gb']:>5} GB{mark}")
                if info["vram_gb"] is not None:
                    print(f"GPU memory: {info['vram_gb']} GB")
                quant = info["best"] or (info["files"][0]["quant"] if info["files"] else "")
                if not quant:
                    raise CliError("This model has no GGUF files. Look for a repo whose name ends in -GGUF.")
        except llm.LLMError as e:
            raise CliError(str(e))
        name = f"hf.co/{repo}:{quant}"
    print(f"Downloading {name} with Ollama...")
    last = [0.0]

    def progress(status, done, total):
        if total and time.time() - last[0] > 2:
            last[0] = time.time()
            print(f"\r  {status}: {done / 1e9:.1f} of {total / 1e9:.1f} GB   ", end="", flush=True)
    try:
        llm.pull_model(name, progress)
        print("\nTesting that the model writes text...")
        use = llm.check_model(name)
    except llm.LLMError as e:
        raise CliError(str(e))
    print(f"Ready. Use it with:  --writer ollama/{use}")
    return 0


def cmd_files(args):
    d = workspace.summary(resolve(args.project))
    for f in d["files"]:
        tag = "  [main]" if f["path"] == d["main"] else ""
        print(f"{f['size']:>10,}  {f['path']}{tag}")
    return 0


def with_progress(run, job):
    """job(), a request to the model, with what it is doing printed meanwhile. Ctrl+C stops it."""
    result, error = {}, {}

    def work():
        try:
            result["d"] = job()
        except (workspace.WorkspaceError, CliError) as e:
            error["e"] = str(e)

    t = threading.Thread(target=work, daemon=True)
    t.start()
    last_stage = None
    try:
        while t.is_alive():
            st = workspace.chat_status(run)
            if st.get("busy") and st.get("stage") != last_stage:
                last_stage = st["stage"]
                print(f"  {last_stage}", file=sys.stderr)
            time.sleep(0.4)
    except KeyboardInterrupt:
        print("Stopping...")
        workspace.stop(run)
        t.join()
    if error:
        raise CliError(error["e"])
    return result["d"]


def cmd_reviews(args):
    run, reviews = resolve(args.project), workspace.reviews
    model, name = args.model or config.DEFAULT_WRITER, os.path.basename(run)
    if args.action == "add":
        if not args.what:
            raise CliError("Which file holds the reviews? For example: paperscriptor reviews last add reviews.txt")
        reviews.add(run, "\n\n".join(read_doc(p) for p in args.what), "" if args.no_model else model, "" if args.no_model else need_key(args, model), args.reasoning)
    d = reviews.view(run)
    if args.action == "letter":
        text = reviews.letter(run, "tex" if (args.output or "").lower().endswith(".tex") else "md")
        if not args.output:
            print(text)
            return 0
        with open(args.output, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        print(f"Saved {args.output}." + (f" {d['counts']['open']} points have no reply yet." if d["counts"]["open"] else ""))
        return 0
    if args.action == "answer":
        numbers = {str(n): p for n, p in enumerate(d["points"], 1)}
        unknown = [w for w in args.what if w not in numbers]
        if unknown:
            raise CliError(f"No point {', '.join(unknown)}. `paperscriptor reviews {name}` lists them.")
        chosen = [numbers[w] for w in args.what] or [p for p in d["points"] if p["status"] == "open"]
        for p in chosen:
            print(f"{p['label']}: {p['ask']}")
            d = with_progress(run, lambda p=p: reviews.answer(run, p["id"], model, need_key(args, model), args.reasoning, args.say or "", not args.reply_only))
    if args.json:
        print(json.dumps(d, indent=2, ensure_ascii=False))
        return 0
    if not d["points"]:
        print(f"No reviews yet. Add them: paperscriptor reviews {name} add reviews.txt")
        return 0
    words = {"open": "open", "yours": "NEEDS YOU", "check": "CHECK", "answered": "answered", "done": "done"}
    for n, p in enumerate(d["points"], 1):
        print(f"\n{n}. [{words[p['status']]}] {p['label']}: {p['ask']}")
        if p["reply"]:
            print("   " + p["reply"].replace("\n", "\n   "))
        for x in p["problems"]:
            print(f"   ! {x['what']} {x['fix']}")
        if p["needs"]:
            print(f"   ! Only you can give this: {p['needs']}")
        if p["places"]:
            print(f"   Changed in: {'; '.join(p['places'])}")
    c = d["counts"]
    print(f"\n{c['answered'] + c['done']} of {len(d['points'])} answered, {c['open']} open, {c['check']} to check, {c['yours']} need something from you."
          + (f" {len(d['left'])} passages had nothing to answer (--json lists them)." if d["left"] else ""))
    return 0


def cmd_sources(args):
    run, model = resolve(args.project), "" if args.no_model else args.model or config.DEFAULT_WRITER
    d = with_progress(run, lambda: workspace.sources.check(run, model, need_key(args, model) if model else "", args.reasoning))
    if args.json:
        print(json.dumps(d, indent=2, ensure_ascii=False))
        return 0
    n, found = d["counts"], [i for i in workspace.list_issues(run)["issues"] if i["kind"] in ("retracted", "source", "support")]
    for i in found:
        print(f"  {'MUST  ' if i['level'] == 'must' else 'should'} {i['file']}, line {i['line']}: {i['what']}\n         {i['fix']}")
    print(f"{len(d['places'])} citations: " + (f"{n['supports']} supported by the abstract, {n['unclear']} not settled by it, " if model else "")
          + f"{n['no_abstract']} without an abstract. {len(found)} to look at." + (f" Cost ${d['cost']:.4f}." if d["cost"] else ""))
    return 1 if any(i["level"] == "must" for i in found) else 0


def cmd_gaps(args):
    run, model = resolve(args.project), "" if args.no_model else args.model or config.DEFAULT_WRITER
    d = with_progress(run, lambda: workspace.gaps.check(run, model, need_key(args, model), args.reasoning)) if model else workspace.gaps.view(run)
    if args.json:
        print(json.dumps(d, indent=2, ensure_ascii=False))
    else:
        for g in d["gaps"]:
            if g["status"] != "skipped":
                at = f"{g['file']}, line {g['line']}: \"{g['claim']}\"\n    " if g["file"] else ""
                print(f"- {at}{g['what']}\n    {'You have these results now: put them in the paper.' if g['status'] == 'have' else g['do']}")
        print(f"{d['open']} missing." + ("" if d["results"] else " Add your results to check them too: paperscriptor evidence PROJECT import results.csv")
              + (f" Cost ${d['cost']:.4f}." if d.get("cost") else ""))
    if args.plan:
        os.makedirs(args.plan, exist_ok=True)
        for f in workspace.gaps.plan(run):
            path = os.path.join(args.plan, f["name"])
            with open(path, "w", encoding="utf-8", newline="") as out:
                out.write(f["text"])
            print(f"Wrote {path} ({f['rows']} rows)", file=sys.stderr)
    return 0


def cmd_ask(args):
    run = resolve(args.project)
    attachments = [{"name": os.path.basename(p), "text": read_doc(p)} for p in args.attach or []]
    model = args.model or config.DEFAULT_WRITER
    d = with_progress(run, lambda: workspace.chat(run, args.message, args.selection or "", args.file or "", model, need_key(args, model), attachments, args.reasoning))
    m = d["messages"][-1]
    print("\n" + m["text"])
    if m.get("version"):
        diff = m["diff"]
        print(f"\nChanged {', '.join(diff['files'])} (+{diff['added']} -{diff['removed']} lines), now version {m['version']}."
              f" Cost ${m.get('cost', 0):.4f} for {llm.token_summary(m.get('tokens'))}.")
        if args.diff:
            print("\n" + diff["text"])
        if not args.no_compile and d["latex"]["engine"]:
            print()
            done = (d.get("compile") or {}).get("version") == d["version"]  # the chat compiled to check its edit
            print_compile(d if done else workspace.compile_run(run))
    else:
        print(f"\nNo files changed. Cost ${m.get('cost', 0):.4f} for {llm.token_summary(m.get('tokens'))}.")
    return 1 if m.get("error") else 0


def cmd_compile(args):
    run = resolve(args.project)
    if args.main:
        workspace.set_main(run, args.main)
    if not latex.engine():
        raise CliError("No LaTeX engine yet. Run `paperscriptor setup-latex` (or install MiKTeX / TeX Live).")
    print("Compiling... (the first time can take a few minutes while LaTeX packages download)")
    print_compile(workspace.compile_run(run))
    return 0


def cmd_check(args):
    run = resolve(args.project)
    if latex.engine() and not args.no_compile and not workspace.list_issues(run)["compiled"]:
        if not args.json:
            print("Compiling...")
        workspace.compile_run(run)
    d = workspace.list_issues(run)
    if args.json:
        print(json.dumps(d, indent=2, ensure_ascii=False))
        return 1 if d["must"] else 0
    print(f"Venue: {d['venue'] or 'unknown (only general checks)'}"
          + ({"review": ", review version", "final": ", camera-ready version"}.get(d["version"], ""))
          + (f"; {d['pages']} of {d['limit']} pages" if d["pages"] else ""))
    print(f"Checked: {d['main']}")
    if d["kind"] != "paper":
        papers = [p for p in d["papers"] if p != d["main"]]
        print(f"  {d['main']} looks like {d['files'][d['main']]['label']}, not the paper, so title, abstract, sections and venue rules weren't checked."
              + (f"\n  To check the paper: paperscriptor compile {os.path.basename(run)} --main {papers[0]}" if papers else ""))
    for p in d["issues"]:
        where = f"{p['file']}, line {p['line']}: " if p.get("file") and p.get("line") else ""
        print(f"  {'MUST  ' if p['level'] == 'must' else 'should'} [{diagnosis.CAUSES[p['cause']]}] {where}{p['what']}\n         {p['fix']}"
              + (f"\n         Rule: {p['rule']}" if p["rule"] else ""))
    if d["verdict"]:
        print(f"  {d['verdict']}")
    if not d["compiled"]:
        print("  The PDF wasn't built, so pages, fonts and fit were not checked.")
    print(f"{d['must']} to fix before you submit, {d['should']} to look at."
          + (f" PaperScriptor can fix {d['fixable']}: paperscriptor fix {os.path.basename(run)}" if d["fixable"] else ""))
    return 1 if d["must"] else 0


def cmd_fix(args):
    if not latex.engine():
        raise CliError("No LaTeX engine yet. Run `paperscriptor setup-latex` (or install MiKTeX / TeX Live).")
    print("Trying the fixes on a copy...")
    d = workspace.fix(resolve(args.project))
    for line in d["fixed"]:
        print(f"  fixed: {line}")
    print(f"Saved as version {d['version']}. Undo with: paperscriptor undo {d['id']}")
    print_compile(d)
    return 0


def cmd_versions(args):
    d = workspace.summary(resolve(args.project))
    for v in d["versions"]:
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(v["time"]))
        print(f"{'*' if v['n'] == d['version'] else ' '} v{v['n']:<4} {when}  {v['note']}")
    return 0


def cmd_restore(args):
    run = resolve(args.project)
    d = workspace.summary(run)
    target = args.version
    if target is None:  # undo: go back to the version before the current one
        older = [v["n"] for v in d["versions"] if v["n"] < d["version"]]
        if not older:
            raise CliError("Nothing to undo.")
        target = max(older)
    try:
        d = workspace.restore(run, target, text_only=args.text_only)
    except workspace.WorkspaceError as e:
        if e.code == 409 and "text only" in str(e):
            raise CliError(f"{e} Add --text-only to do that.")
        raise
    results = f" and the results of {', '.join(d['restored_results'])}" if d.get("restored_results") else ""
    print(f"Went back to version {target}{results} (saved as version {d['version']}).")
    if d.get("results_note"):
        print(d["results_note"])
    return 0


def cmd_export(args):
    run = resolve(args.project)
    if args.pdf:
        path = workspace.pdf_path(run)
        if not path:
            raise CliError("This paper has no PDF yet. Run `paperscriptor compile` first.")
        if args.output:
            shutil.copy(path, args.output)
            path = args.output
        print(f"Saved {path}")
        return 0
    path = workspace.build_zip(run, args.anyway)
    if args.output:
        shutil.copy(path, args.output)
        path = args.output
    print(f"Saved {path}")
    return 0


def cmd_setup_latex(args):
    from . import setup_latex
    return setup_latex.main()


def cmd_network(args):
    s = net.status()
    print(f"{s['text']}  (set by: {s['source']})")
    for svc in s["services"]:
        print(f"  [{'on ' if svc['allowed'] else 'off'}] {svc['id']:<14} {svc['name']}: {svc['destination']}")
        print(f"        sends: {svc['data']}")
    print(f"  Local models: Ollama at {config.OLLAMA_URL}"
          f"{'' if s['ollama_url_local'] else ' (NOT this computer)'}")
    for w in s["warnings"]:
        print(f"  note: {w}")
    return 0


def _where(o: dict) -> str:
    if o.get("pointer"):
        return o["pointer"]
    lines = f"line {o['line_start']}" + (f"-{o['line_end']}" if o.get("line_end") not in (None, o["line_start"]) else "")
    return f"record {o['record']}, column {o['column_name']} ({lines})"


def _dims(o: dict) -> str:
    return ", ".join(f"{k}={v}" for k, v in sorted(o["dims"].items()) if k != "metric")


def _wandb_files(args) -> list:
    ids = [x for x in (args.run_ids or "").split(",") if x.strip()]
    print(f"Reading {len(ids) or 'all'} run(s) of {args.wandb} from W&B…", file=sys.stderr)
    return experiments.fetch_wandb(args.wandb, ids)


def _print_runs(runs: list, problems: list, notes: list) -> None:
    used = [r for r in runs if r["imported"]]
    print(f"Runs: {len(runs)} ({len(used)} imported)")
    for r in runs:
        bits = [r.get("model") or "", f"seed {r['seed']}" if r.get("seed") else "", r.get("state") or "",
                f"commit {str(r['commit'])[:10]}" if r.get("commit") else "", r.get("hardware") or ""]
        print(f"  {r['id']}  {r['name']}  " + "  ".join(b for b in bits if b) + ("" if r["imported"] else "  (left out)"))
        for o in r.get("overrides") or []:
            print(f"      override {o}")
    for n in notes:
        print(f"  note: {n}")
    for p in problems:
        print(f"  {'problem' if p.get('blocking') else 'check'}: {p['message']}")


def _print_refresh(p: dict) -> None:
    if p["status"] == "unchanged":
        print(f"The new file gives the same results as {p['source']}. Nothing to refresh.")
        return
    d = p["diff"]
    print(f"New results for {p['source']}: " + ", ".join(f"{d[k]} {k.replace('_', ' ')}" for k in
                                                         ("changed", "unit_changed", "added", "removed", "duplicate",
                                                          "unchanged") if d.get(k)) + ".")
    for e in d["entries"]:
        print(f"    {e['kind'].replace('_', ' ')}: {e['dims'].get('metric')} ({_dims({'dims': e['dims']})}): "
              f"{', '.join(e['old']) or '-'} -> "
              f"{', '.join(e['new']) or '-'}")
    for e in p["errors"][:10]:
        print(f"  problem in the new file: {e['message']}" + (f" (line {e['line']})" if e.get("line") else ""))
    patches = [i for i in p["items"] if i["patch"]]
    other = [i for i in p["items"] if not i["patch"]]
    print(f"Replacements ({len(patches)}):")
    for i in patches:
        print(f"  {i['id']}  {i['anchor']['path']}:{i['anchor']['line']}  {i['patch']['old']} -> {i['patch']['new']}")
    if other:
        print(f"Rewrite or check these yourself ({len(other)}):")
        for i in other:
            print(f"  {i['id']}  {i['anchor']['path']}:{i['anchor']['line']}  {i['why']}")
    for x in p["possible"]:
        print(f"  check  {x['anchor']['path']}:{x['anchor']['line']}  {x['why']}")
    for f in p["figures"]:
        print(f"  figure {f['path']}:{f['line']}  {', '.join(f['images'])}: {f['why']}")
    print(f"Nothing has changed yet. Apply with: paperscriptor evidence PROJECT apply {p['id']} "
          "[--accept i1,i2] (or cancel it).")


def cmd_evidence(args):
    """Results files kept as evidence: list, preview, import, show values, diff snapshots, rebuild."""
    run = resolve(args.project)
    rest = list(args.args or [])
    out = None
    if args.action in ("list", None):
        out = {"sources": evidence.open_store(run).list_sources() if evidence.has_store(run) else []}
        if not args.json:
            if not out["sources"]:
                print("No evidence yet. Add results with `paperscriptor evidence PROJECT import results.csv`.")
            for s in out["sources"]:
                a = s.get("active") or {}
                state = "" if a.get("complete", 1) else ", only part received"
                mapped = "" if s["kind"] != "table" else (", mapping confirmed" if s["mapping_confirmed"]
                                                          else ", mapping guessed (confirm it)")
                rows = f", {a.get('n_records')} rows" if s["kind"] == "table" else ""
                print(f"{s['display_name']}  [{s['kind']}]  {len(s['snapshots'])} snapshot(s), active {a.get('id')}"
                      f"{rows}{mapped}{state}")
                for e in (a.get("errors") or [])[:10]:
                    print(f"    problem: {e['message']}" + (f" (line {e['line']})" if e.get("line") else ""))
    elif args.action in ("preview", "import"):
        if not rest:
            raise CliError(f"Name the results file: paperscriptor evidence PROJECT {args.action} results.csv")
        path = rest[0]
        with open(path, "rb") as f:
            data = f.read()
        mapping = None
        if args.mapping:
            with open(args.mapping, encoding="utf-8") as f:
                mapping = json.load(f)
        store = evidence.open_store(run)
        name = args.name or os.path.basename(path)
        if args.action == "preview":
            out = store.preview(name, data, mapping)
            if not args.json:
                print(f"{name}: {out['format']}, {out['n_records']} rows; columns: {', '.join(out['headers'])}")
                print("Mapping" + (" (saved)" if out["mapping_confirmed"] else " (guessed: check it)") + ":")
                print("  " + json.dumps(out["mapping"]))
                for n in out["notes"]:
                    print(f"  note: {n}")
                for e in out["errors"]:
                    print(f"  problem: {e['message']}" + (f" (line {e['line']})" if e.get("line") else ""))
                print(f"{out['n_observations']} value(s) would be kept.")
        else:
            try:
                previous = store.get_source(name)["active_snapshot_id"]
            except evidence.EvidenceError:
                previous = None
            snap = store.import_table(name, data, mapping, origin="cli-file", confirm=args.confirm)
            diff = store.diff(previous, snap["id"]) if previous and previous != snap["id"] else None
            out = {"snapshot": snap, "diff": diff}
            if not args.json:
                print(f"{'Already kept' if snap['reused'] else 'Kept'} {name} as snapshot {snap['id']} "
                      f"({snap['n_records']} rows, sha256 {snap['sha256'][:12]}).")
                for e in snap["errors"] or []:
                    print(f"  problem: {e['message']}" + (f" (line {e['line']})" if e.get("line") else ""))
                if not snap["source"]["mapping_confirmed"]:
                    print("  The column mapping was guessed. Check it with `preview`, then import with --mapping "
                          "FILE --confirm.")
                if diff:
                    counts = {k: len(v) for k, v in diff.items() if v}
                    print("  Compared with the previous snapshot: " + ", ".join(f"{v} {k.replace('_', ' ')}"
                                                                              for k, v in counts.items()))
                    for d in diff["changed"] + diff["unit_changed"]:
                        o, n = d["old"][0], d["new"][0]
                        print(f"    {o['metric']} ({_dims(o)}): {o['raw_value']} {o['unit']} -> {n['raw_value']} {n['unit']}")
    elif args.action == "show":
        store = evidence.open_store(run)
        obs = store.observations(source=rest[0] if rest else None)
        out = {"observations": obs}
        if not args.json:
            for o in obs:
                value = o["raw_value"] if o["decimal_value"] is not None else "(empty: unknown)"
                print(f"{o['metric']} = {value} {o['unit']}  [{_dims(o)}]  {_where(o)}")
            print(f"{len(obs)} value(s).")
    elif args.action == "diff":
        if len(rest) != 2:
            raise CliError("Give two snapshot ids: paperscriptor evidence PROJECT diff OLD NEW")
        store = evidence.open_store(run)
        for sid in rest:
            store.snapshot(sid)
        out = store.diff(rest[0], rest[1])
        if not args.json:
            for k, v in out.items():
                print(f"{k.replace('_', ' ')}: {len(v)}")
                if k != "unchanged":
                    for d in v:
                        print(f"    {d['key']}")
    elif args.action == "runs":
        if not rest and not args.wandb:
            raise CliError("Give the exported runs (files or run folders): paperscriptor evidence PROJECT runs "
                           "wandb/ history.csv [--profile settings.json] [--preview], or read them from W&B with "
                           "--wandb entity/project")
        files = _wandb_files(args) if args.wandb else experiments.collect(rest)
        profile = None
        if args.profile:
            with open(args.profile, encoding="utf-8") as f:
                profile = json.load(f)
        if args.preview:
            out = experiments.preview(files, profile, tracker=args.tracker)
            if not args.json:
                _print_runs(out["runs"], out["problems"], out["notes"])
                print("Settings" + (" (guessed: check them)" if profile is None else "") + ":")
                print("  " + json.dumps(out["profile"]))
                print(f"Metrics: {', '.join(out['metrics'])}")
                print(f"{out['n_records']} value(s) would be kept. Nothing was saved.")
        else:
            name = args.name or f"{args.tracker}_runs.json"
            out = experiments.import_runs(run, name, files, profile, tracker=args.tracker, origin="cli-runs",
                                          confirm=profile is not None)
            if not args.json:
                ex = out["experiments"]
                _print_runs(ex["runs"], ex["problems"], [])
                print(f"{'Already kept' if out['reused'] else 'Kept'} {ex['n_records']} value(s) as {name}, snapshot "
                      f"{out['id']}. The original files are kept with it.")
                if profile is None:
                    print("  The settings were guessed. Check them with --preview, then import with --profile FILE.")
    elif args.action == "better":
        if len(rest) != 2 or rest[1] not in ("higher", "lower", "neither", "auto"):
            raise CliError("Say it like this: paperscriptor evidence PROJECT better error_rate lower   (higher, lower, neither or auto)")
        out = workspace.live.say_better(run, rest[0], {"neither": "", "auto": None}.get(rest[1], rest[1]))
        if not args.json:
            m = next(m for m in out["measures"] if m["id"] == rest[0])
            way = m["name_says"] if m["better"] is None else m["better"]
            print(f"{rest[0]}: " + (f"{way} is better." if way else "no value is called the best."))
    elif args.action == "refresh":
        if not rest and not args.wandb:
            raise CliError("Name the new results file: paperscriptor evidence PROJECT refresh rerun.csv "
                           "[--name results.csv]")
        name = args.name or ("wandb_runs.json" if args.wandb else os.path.basename(rest[0]))
        doc = None
        if evidence.has_store(run):
            try:
                doc = experiments.source_document(evidence.open_store(run), name)
            except evidence.EvidenceError:
                doc = None
        if args.wandb and doc is None:
            raise CliError(f"'{name}' wasn't imported from experiment runs. Name the runs source with --name.")
        if doc is not None:   # new exports of experiment runs, read with the source's own settings
            data, mapping, _ = experiments.refresh_data(evidence.open_store(run), name,
                                                        _wandb_files(args) if args.wandb else experiments.collect(rest))
            origin = "cli-runs"
        else:
            with open(rest[0], "rb") as f:
                data = f.read()
            mapping = None
            if args.mapping:
                with open(args.mapping, encoding="utf-8") as f:
                    mapping = json.load(f)
            origin = "cli-file"
        out = vrefresh._public(vrefresh.stage(run, name, data, mapping, origin=origin))
        if not args.json:
            _print_refresh(out)
    elif args.action in ("apply", "cancel", "undo"):
        if not rest:
            raise CliError(f"Give the refresh id: paperscriptor evidence PROJECT {args.action} r_...")
        if args.action == "apply":
            accept = [x.strip() for x in args.accept.split(",") if x.strip()] if args.accept else None
            try:
                out = vrefresh.apply(run, rest[0], accept, allow_new_errors=args.allow_errors)
            except vrefresh.RefreshError as e:
                for err in (e.details.get("compile") or {}).get("new_errors", []):
                    where = f"{err['file']}:{err['line']}: " if err.get("file") and err.get("line") else ""
                    print(f"  new LaTeX error: {where}{err['message']}", file=sys.stderr)
                if e.details.get("compile"):
                    raise CliError(f"{e} Fix the text, or write it anyway with --allow-errors.")
                raise
            if not args.json:
                n = len(out["refresh"]["applied"])
                if out.get("compile"):
                    print(out["compile"]["note"])
                print(f"Updated {n} number{'' if n == 1 else 's'} and switched to the new results (version "
                      f"{out['version']}). {out['report']['message']}")
                print(f"Undo both with: paperscriptor evidence PROJECT undo {rest[0]}")
        elif args.action == "cancel":
            out = vrefresh.cancel(run, rest[0])
            if not args.json:
                print("Cancelled. The paper and the active results are unchanged.")
        else:
            out = vrefresh.undo(run, rest[0])
            if not args.json:
                print(f"Text and results are back as they were before the refresh (version {out['version']}).")
    elif args.action == "rebuild":
        n = evidence.open_store(run).rebuild()
        out = {"observations": n}
        if not args.json:
            print(f"Rebuilt {n} value(s) from the kept snapshots.")
    if args.json:
        print(json.dumps(out, indent=2, default=str))
    return 0


def cmd_verify(args):
    """Check every measured number and comparison in the paper against the project's evidence. Exit code 0: no
    blocking findings; 1: contradictions (with --strict also open reviews, incomplete coverage or no claims);
    2: invalid input."""
    from .verification import report as vreport
    if args.verify_offline:
        net.set_mode("offline", source="command line")
    run = resolve(args.project)
    rep = vreport.verify_project(run)
    if args.format == "json":
        print(json.dumps(rep, indent=1, ensure_ascii=False))
    else:
        print(vreport.render_text(rep))
    problems = vreport.blocking(rep, strict=args.strict)
    for p in problems:
        print(f"Blocking: {p}", file=sys.stderr)
    return 1 if problems else 0


def cmd_serve(args):
    server.serve(port=args.port, open_browser=not args.no_browser)
    return 0


# --------------------------------------------------------------------------- #
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="paperscriptor", description="PaperScriptor from the command line.",
                                formatter_class=argparse.RawDescriptionHelpFormatter,
                                epilog='PROJECT can be "last", a full id from `list`, or its start or end (e.g. the last 8 characters).')
    p.add_argument("--api-key", help="OpenRouter key (default: OPENROUTER_API_KEY or .env)")
    p.add_argument("--network", choices=net.MODES,
                   help="offline, hybrid or cloud (default: PAPERSCRIPTOR_NETWORK in .env, else cloud)")
    p.add_argument("--offline", action="store_true", help="same as --network offline")
    p.add_argument("--allow", metavar="SERVICES",
                   help="hybrid mode: outside services to allow, comma-separated: " + ", ".join(net.SERVICES))
    sub = p.add_subparsers(dest="command")

    w = sub.add_parser("write", help="write a new paper from your notes and results")
    w.add_argument("folder", nargs="?", help="a folder with your notes, results, figures (and a captions file)")
    w.add_argument("--idea", action="append", metavar="FILE", help="idea / method notes (md, txt, pdf, docx...); repeatable")
    w.add_argument("--log", action="append", metavar="FILE", help="experimental results; repeatable")
    w.add_argument("--doc", action="append", metavar="FILE[:ROLE]", help="extra document, ROLE = idea, results or both")
    w.add_argument("--figure", action="append", metavar="FILE[:CAPTION]", help="figure (png, jpg, pdf) with a caption")
    w.add_argument("--template", default="iclr2025",
                   help="iclr2025, cvpr2025, nature, or a path to your own template (.zip, folder or .tex)")
    w.add_argument("--rules", help="formatting rules for your own template, e.g. '8 pages max'")
    w.add_argument("--author", action="append", metavar="'NAME; AFFILIATION; EMAIL'",
                   help="an author, in the template's own author commands; repeatable, in order. Leave out for a "
                        "double-blind submission (the template's placeholder stays)")
    w.add_argument("--guide", help="writing guide to follow, e.g. zhuang-liu-lab (see `paperscriptor guides`)")
    w.add_argument("--instructions", help="how every step should treat your material, e.g. 'the data is complete: "
                                          "use only what is there and placeholders for the rest'")
    w.add_argument("--writer", default=config.DEFAULT_WRITER,
                   help=f"writing model (default {config.DEFAULT_WRITER}); ollama/<model> runs locally")
    w.add_argument("--searcher", default=config.DEFAULT_SEARCH, help=f"paper-search model (default {config.DEFAULT_SEARCH})")
    w.add_argument("--reasoning", choices=EFFORT_CHOICES, default="default", help=EFFORT_HELP)
    w.add_argument("--cutoff", help="only cite papers up to this month, e.g. 2025-06")
    w.add_argument("--rounds", type=int, default=1, help="review-and-refine rounds, 0 to 3 (default 1)")
    w.add_argument("--no-literature", action="store_true", help="don't search for and cite papers")
    w.add_argument("--web", action="store_true",
                   help="use web search when finding papers (about $0.012 per search; off by default)")
    w.add_argument("--no-web", action="store_true", help=argparse.SUPPRESS)  # web search is off by default now
    w.add_argument("--max-searches", type=int, default=20, help="most paper searches to run (default 20)")
    w.add_argument("--budget", type=float, default=1.0,
                   help="spending limit in USD; optional steps stop when it is reached (default 1.00, 0 = none)")
    w.add_argument("--careful", action="store_true",
                   help=f"a second model ({config.CAREFUL_MODEL}) double-checks the editor pass and fact check "
                        "before their changes are applied (a few cents more)")
    w.set_defaults(func=cmd_write)

    i = sub.add_parser("import", help="import an existing LaTeX project (Overleaf .zip, folder or files)")
    i.add_argument("paths", nargs="+")
    i.set_defaults(func=cmd_import)

    sub.add_parser("list", help="list your papers").set_defaults(func=cmd_list)

    pl = sub.add_parser("pull", help="download a local model from Hugging Face into Ollama (best build for your GPU)")
    pl.add_argument("model", help="Hugging Face repo or link, e.g. unsloth/Inkling-2-Mini-GGUF, or an Ollama name")
    pl.add_argument("--quant", help="which build, e.g. UD-Q3_K_XL (default: the largest that fits your GPU)")
    pl.set_defaults(func=cmd_pull)
    sub.add_parser("models", help="list local Ollama models you can use").set_defaults(func=cmd_models)
    sub.add_parser("guides", help="list the writing guides a paper can follow").set_defaults(func=cmd_guides)

    f = sub.add_parser("files", help="list a paper's files")
    f.add_argument("project")
    f.set_defaults(func=cmd_files)

    a = sub.add_parser("ask", help="ask the model to change the paper (or ask a question about it)")
    a.add_argument("project")
    a.add_argument("message")
    a.add_argument("--file", help="the file you are talking about, e.g. sections/intro.tex")
    a.add_argument("--selection", help="a passage you want changed (copied from the file)")
    a.add_argument("--attach", action="append", metavar="FILE", help="attach notes, results or reviews; repeatable")
    a.add_argument("--model", help=f"model to use (default {config.DEFAULT_WRITER}); ollama/<model> runs locally")
    a.add_argument("--reasoning", choices=EFFORT_CHOICES, default="default", help=EFFORT_HELP)
    a.add_argument("--diff", action="store_true", help="print the exact changes")
    a.add_argument("--no-compile", action="store_true", help="don't recompile after a change")
    a.set_defaults(func=cmd_ask)

    rv = sub.add_parser("reviews", help="answer the reviewers point by point, and check that each reply is true")
    rv.add_argument("project")
    rv.add_argument("action", nargs="?", choices=["list", "add", "answer", "letter"], default="list",
                    help="list the points (default), add reviews from files, answer points, or write the letter")
    rv.add_argument("what", nargs="*", help="add: the files with the reviews; answer: the numbers of the points (all open ones without)")
    rv.add_argument("--say", help="what the reply should say, for example: we disagree, see Table 2")
    rv.add_argument("--reply-only", action="store_true", help="write the reply and leave the paper as it is")
    rv.add_argument("--no-model", action="store_true", help="add: make a point of every passage, without asking a model")
    rv.add_argument("-o", "--output", metavar="FILE", help="letter: save as .md or .tex instead of printing it")
    rv.add_argument("--json", action="store_true", help="print the points as JSON")
    rv.add_argument("--model", help=f"model to use (default {config.DEFAULT_WRITER}); ollama/<model> runs locally")
    rv.add_argument("--reasoning", choices=EFFORT_CHOICES, default="default", help=EFFORT_HELP)
    rv.set_defaults(func=cmd_reviews)

    so = sub.add_parser("sources", help="check the cited papers: retracted? does the abstract say what your sentence says?")
    so.add_argument("project")
    so.add_argument("--no-model", action="store_true", help="look for retractions and wrong DOIs only")
    so.add_argument("--json", action="store_true", help="print every citation with its verdict as JSON")
    so.add_argument("--model", help=f"model to use (default {config.DEFAULT_WRITER}); ollama/<model> runs locally")
    so.add_argument("--reasoning", choices=EFFORT_CHOICES, default="default", help=EFFORT_HELP)
    so.set_defaults(func=cmd_sources)

    ga = sub.add_parser("gaps", help="find experiments the paper still needs, and write a plan of the runs")
    ga.add_argument("project")
    ga.add_argument("--no-model", action="store_true", help="look at the results only: missing runs, seeds and measures (free)")
    ga.add_argument("--plan", metavar="FOLDER", help="write the runs to do as rows for your results file, with empty values")
    ga.add_argument("--json", action="store_true", help="print the list as JSON")
    ga.add_argument("--model", help=f"model to use (default {config.DEFAULT_WRITER}); ollama/<model> runs locally")
    ga.add_argument("--reasoning", choices=EFFORT_CHOICES, default="default", help=EFFORT_HELP)
    ga.set_defaults(func=cmd_gaps)

    c = sub.add_parser("compile", help="compile the paper to PDF")
    c.add_argument("project")
    c.add_argument("--main", help="compile this .tex file instead (it becomes the main file)")
    c.set_defaults(func=cmd_compile)

    ck = sub.add_parser("check", help="list what keeps the paper from being submitted: setup, LaTeX, the venue's rules")
    ck.add_argument("project")
    ck.add_argument("--json", action="store_true", help="print the issues as JSON")
    ck.add_argument("--no-compile", action="store_true", help="check the text only, without building the PDF first")
    ck.set_defaults(func=cmd_check)

    fx = sub.add_parser("fix", help="fix the issues that need no model: things that don't fit the page, venue rules")
    fx.add_argument("project")
    fx.set_defaults(func=cmd_fix)

    v = sub.add_parser("versions", help="show the saved versions")
    v.add_argument("project")
    v.set_defaults(func=cmd_versions)

    u = sub.add_parser("undo", help="go back to the previous version (its text and its results)")
    u.add_argument("project")
    u.add_argument("--text-only", action="store_true", help="for a version saved before versions kept their "
                   "results: bring back the text only, and leave the active results as they are")
    u.set_defaults(func=cmd_restore, version=None)

    r = sub.add_parser("restore", help="go back to a specific version (its text and its results)")
    r.add_argument("project")
    r.add_argument("version", type=int)
    r.add_argument("--text-only", action="store_true", help="for a version saved before versions kept their "
                   "results: bring back the text only, and leave the active results as they are")
    r.set_defaults(func=cmd_restore)

    e = sub.add_parser("export", help="save the project as a .zip (for Overleaf), or the PDF with --pdf")
    e.add_argument("project")
    e.add_argument("--pdf", action="store_true", help="save the compiled PDF instead of the .zip")
    e.add_argument("--anyway", action="store_true", help="export also when a figure or table can't be made from the results")
    e.add_argument("-o", "--output", help="where to save the file")
    e.set_defaults(func=cmd_export)

    sub.add_parser("network", help="show the network mode and what is sent where").set_defaults(func=cmd_network)

    ev = sub.add_parser("evidence", help="keep results files (CSV, TSV, JSON) as evidence and look at their values",
                        description="Actions: list (default); preview FILE; import FILE; show [SOURCE]; "
                                    "diff OLD NEW (snapshot ids); rebuild; runs PATH... (experiment runs exported "
                                    "from W&B: run folders, history tables, the API's runs export); refresh FILE "
                                    "(new results for a file "
                                    "already kept: lists what they change in the paper, changes nothing); apply RID "
                                    "(compile a copy with the replacements, then write them and use the new results, "
                                    "as one version); cancel RID; "
                                    "undo RID (text and results back together); better MEASURE higher|lower|neither|auto "
                                    "(which way is better, for bold values and for claims such as \"outperforms\")")
    ev.add_argument("project")
    ev.add_argument("action", nargs="?", choices=["list", "preview", "import", "runs", "show", "diff", "rebuild",
                                                  "refresh", "apply", "cancel", "undo", "better"])
    ev.add_argument("args", nargs="*")
    ev.add_argument("--mapping", metavar="FILE", help="column mapping JSON (see tests/fixtures/evidence_demo/mapping.json)")
    ev.add_argument("--confirm", action="store_true", help="mark the mapping as checked by you")
    ev.add_argument("--name", help="import or refresh the file as this source, e.g. new results for results.csv")
    ev.add_argument("--accept", metavar="IDS", help="apply: only these replacements, e.g. i1,i3 (default: all)")
    ev.add_argument("--profile", metavar="FILE", help="runs: import settings JSON (model, dataset, seed, checkpoints, "
                                                     "overrides); without it they are guessed")
    ev.add_argument("--preview", action="store_true", help="runs: show what would be imported, save nothing")
    ev.add_argument("--tracker", default="wandb", choices=["wandb"], help="runs: where the exports come from")
    ev.add_argument("--wandb", metavar="ENTITY/PROJECT", help="runs, refresh: read the runs from W&B with its client "
                    "(pip install wandb; uses your W&B login; needs the 'trackers' service or cloud mode)")
    ev.add_argument("--run-ids", metavar="IDS", help="with --wandb: only these runs, comma-separated")
    ev.add_argument("--allow-errors", action="store_true",
                    help="apply: write the replacements even if the new text adds LaTeX errors (checked by "
                         "compiling a copy first)")
    ev.add_argument("--json", action="store_true", help="print machine-readable JSON")
    ev.set_defaults(func=cmd_evidence)

    vf = sub.add_parser("verify", help="check the paper's numbers against your results and its parts against each other",
                        description="Checks measured numbers and comparisons against the project's results, and the "
                                    "parts of the paper against each other and its own tables (values, counts, "
                                    "settings, dataset names, metric direction, 'best' claims); the second check needs "
                                    "no results file. Exit codes: 0 no blocking findings; 1 contradictions or "
                                    "disagreements between parts (with --strict also claims that need review, "
                                    "incomplete coverage or no claims found); 2 invalid input.")
    vf.add_argument("project")
    vf.add_argument("--format", choices=["text", "json"], default="text")
    vf.add_argument("--strict", action="store_true",
                    help="also fail on claims that need review, files or macros that couldn't be checked, or no claims")
    vf.add_argument("--offline", dest="verify_offline", action="store_true",
                    help="same as the global --offline (the check never uses the network)")
    vf.set_defaults(func=cmd_verify)

    sub.add_parser("setup-latex", help="download the LaTeX engine used for PDFs (one time)").set_defaults(func=cmd_setup_latex)

    s = sub.add_parser("serve", help="start the web app")
    s.add_argument("--port", type=int, default=config.PORT)
    s.add_argument("--no-browser", action="store_true")
    s.set_defaults(func=cmd_serve)
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    if not args.command:  # no command: start the web app
        args.command, args.func, args.port, args.no_browser = "serve", cmd_serve, config.PORT, False
    try:
        if args.offline or args.network:
            if args.offline and args.network not in (None, "offline"):
                raise CliError("--offline and --network don't agree.")
            net.set_mode("offline" if args.offline else args.network, args.allow or os.environ.get("PAPERSCRIPTOR_ALLOW", ""),
                         source="command line")
        elif args.allow:
            raise CliError("--allow works with --network hybrid.")
    except ValueError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 2
    except CliError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 2
    try:
        return args.func(args) or 0
    except (CliError, workspace.WorkspaceError, ingest.InputError, evidence.EvidenceError, vrefresh.RefreshError,
            locking.ProjectBusy, FileNotFoundError) as e:
        print(f"Error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
