"""Audit of 935b6e5, writing: every citation command is recognised before a bibliography entry is dropped, and no
optional model call starts once the spending limit is reached. No network. Run: python tests/test_audit_pipeline.py"""
import json
import os
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
from paperscriptor import latex, llm, pipeline, references  # noqa: E402

latex.engine = lambda: None
ENTRY = "@article{%s,\n  title={T},\n  year={2020}%s\n}\n"


# ---------------------------------------------------------------- 11. which entries the paper uses
def test_prune_knows_every_command():
    for tex in ("\\autocite{K}", "\\parencite[see][12]{A,K}", "\\textcite{K}", "\\footcite{K}", "\\Textcite*{K}", "\\nocite{K}",
                "\\parencites(see)(){A}[3]{K}", "\\cites{A}{K}", "\\volcite{2}[5]{K}", "\\cite [p. 3] {A,\n  K}",
                "\\citeauthor{K}", "\\mycite{K}", "\\newcommand{\\source}[1]{\\cite{#1}} \\source{K}"):
        bib, removed = pipeline.prune_bib(ENTRY % ("K", "") + "\n" + ENTRY % ("Unused2019", ""), tex)
        assert "{K," in bib and "Unused2019" not in bib and removed == 1, (tex, bib)


def test_prune_keeps_what_may_be_used():
    everything = "@string{acl = \"ACL\"}\n" + ENTRY % ("K", ",\n  crossref={Whole}") + ENTRY % ("Whole", "") + ENTRY % ("X", "")
    assert pipeline.prune_bib(everything, "\\nocite{*}") == (everything, 0)
    bib, removed = pipeline.prune_bib(everything, "\\cite{K}")
    assert "@string" in bib and "{Whole," in bib and "{X," not in bib and removed == 1, bib
    bib, _ = pipeline.prune_bib(ENTRY % ("Alias", ",\n  ids={Old, Older}"), "\\cite{Older}")
    assert "Alias" in bib


def test_fix_citations_reads_the_same_commands():
    job = llm.Job("t", tempfile.mkdtemp())

    def fix(tex):
        return pipeline.fix_citations(tex, {"A", "B"}, job)
    assert fix("\\parencite[see][3]{A,Bad} \\autocite{Bad}.") == "\\parencite[see][3]{A} ."
    assert fix("\\parencites(see)(){A}[3]{Bad}[4]{B}") == "\\parencites(see)(){A}[4]{B}"
    for same in ("\\nocite{*}", "\\citestyle{acmauthoryear}", "\\newcommand{\\c}[1]{\\cite{#1}}", "\\citetext{see \\citealt{A}}",
                 "\\volcite{2}[5]{A}", "\\cite{A, B}"):
        assert fix(same) == same, fix(same)
    assert fix("\\footcite[see \\cite{Bad}]{A,Bad}") == "\\footcite[see ]{A}"


# ---------------------------------------------------------------- 12. the spending limit
OUTLINE = {"intro_related_work_plan": {"introduction_strategy": {"search_directions": [f"topic {i}" for i in range(20)]}},
           "section_plan": [{"section_title": "Experiments", "subsections": []}]}
TEX = "```latex\n\\documentclass{article}\n\\begin{document}\nText.\n\\bibliography{references}\n\\end{document}\n```"


def write_paper(costs, budget=0.01, rounds=1):
    """Run the pipeline with fake calls that cost costs[step]; returns the calls that were started."""
    run = tempfile.mkdtemp()
    os.makedirs(os.path.join(run, "paper"))
    job, calls, guard = llm.Job("t", run), [], threading.Lock()

    def spend(step):
        with guard:
            calls.append(step)
        time.sleep(0.02)
        job.add_cost(costs.get(step, 0))

    def chat(self, model, system, user, **k):
        step = ("outline" if system.startswith(pipeline.prompts.outline_agent_system_prompt[:60]) else
                "refine" if system.startswith(pipeline.prompts.content_refinement_agent_system_prompt[:60]) else "write")
        spend(step)
        return json.dumps(OUTLINE) if step == "outline" else TEX

    def search(*a, **k):
        spend("search")
        return []

    def review(*a, **k):
        spend("review")
        return {"Overall": 5}
    saved = llm.LLM.chat, pipeline.discover_candidates, pipeline.review_paper
    llm.LLM.chat, pipeline.discover_candidates, pipeline.review_paper = chat, search, review
    references.verify_paper = lambda *a: (None, None)
    try:
        go(job, run, budget, rounds)
    finally:
        llm.LLM.chat, pipeline.discover_candidates, pipeline.review_paper = saved
    assert job.status == "done", job.error
    return calls


def go(job, run, budget, rounds):
    template = tempfile.mkdtemp()
    for name, text in (("template.tex", TEX[9:-4]), ("guidelines.md", "Short.")):
        with open(os.path.join(template, name), "w", encoding="utf-8") as f:
            f.write(text)
    pipeline.run_pipeline(job, {"api_key": "k", "writer_model": "m", "search_model": "m", "use_literature": True, "use_web": False,
              "refine_rounds": rounds, "budget": budget, "max_searches": 20, "fact_check": False, "idea": "i",
              "experimental_log": "l", "figures": [], "cutoff": "2025-01", "template_dir": template})


def test_nothing_optional_starts_over_the_limit():
    calls = write_paper({"outline": 0.02})
    assert "search" not in calls and "review" not in calls and "refine" not in calls, calls
    assert "write" in calls                                    # the paper itself is still written


def test_searches_stop_soon_after_the_limit():
    calls = write_paper({"search": 0.002}, budget=0.01)
    n = calls.count("search")
    assert 3 <= n <= 3 + pipeline.SEARCHES_AT_ONCE, n          # those already running are paid for, no new ones
    assert write_paper({"search": 0.0001}, budget=1).count("search") == 20


def test_review_is_checked_before_every_call():
    assert write_paper({"write": 0.02}).count("review") == 0
    calls = write_paper({"refine": 0.02}, rounds=2)            # the first revision uses up the limit
    assert calls.count("review") == 1 and calls.count("refine") == 1, calls
    assert write_paper({}, rounds=2).count("review") == 3


failed = []
for name, test in list(globals().items()):
    if name.startswith("test_"):
        try:
            test()
        except Exception as e:   # noqa: BLE001 (every test runs, so one failure doesn't hide the next)
            failed.append(name)
            print(f"FAIL {name}: {type(e).__name__}: {str(e)[:300]}")
assert not failed, failed
print("ALL AUDIT PIPELINE TESTS PASSED")
