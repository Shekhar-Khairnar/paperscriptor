"""Venue context and edits through both chat protocols, without network calls."""
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from paperscriptor import config, latex, llm, workspace
from paperscriptor.workspace import agent, venue

chat = sys.modules["paperscriptor.workspace.chat"]
config.RUNS_DIR = tempfile.mkdtemp()
latex.engine = lambda: None
llm.supports_tools = lambda model: model == "ollama/tools"
llm.num_ctx = lambda: 32768
DOC = "\\documentclass{article}\n\\begin{document}\nOur results.\n\\bibliography{ours}\n\\end{document}\n"
CVPR = "\\documentclass[10pt,twocolumn,letterpaper]{article}\n\\usepackage[review]{cvpr}\n\\def\\confYear{2025}"
ICLR = "\\documentclass{article}\n\\usepackage{iclr2025_conference,times}"


def project(tex=DOC):
    run = Path(tempfile.mkdtemp(dir=config.RUNS_DIR))
    paper = run / "paper"
    paper.mkdir()
    (paper / "main.tex").write_text(tex, encoding="utf-8")
    (paper / "ours.bib").write_text("% author's bibliography\n", encoding="utf-8")
    workspace.load_state(str(run), "main.tex")
    return str(run), paper


prompts, replies = [], []


def stream(self, model, system, user, **kwargs):
    prompts.append(user)
    return replies.pop(0)


llm.LLM.stream_chat = stream
run, paper = project()
before = workspace.load_state(run)["version"]
replies.extend(["Here are the steps to follow.", "Formatted.\nmain.tex\n<<<<<<< SEARCH\n"
                "\\documentclass{article}\n=======\n" + CVPR + "\n>>>>>>> REPLACE"])
workspace.chat(run, "Please format the paper for CVPR 2025", "", "", "ollama/text", "")
assert len(prompts) == 2 and "CVPR 2025 Paper Writing Guidelines" in prompts[0]
assert "VENUE TEMPLATE" in prompts[0] and "twocolumn" in prompts[0]
assert (paper / "main.tex").read_text() == DOC.replace(r"\documentclass{article}", CVPR)
assert (paper / "cvpr.sty").stat().st_size > 1000 and (paper / "ieeenat_fullname.bst").exists()
assert not (paper / "references.bib").exists() and not (paper / "preamble.tex").exists()
assert workspace.outline(run)["limit"]["pages"] == 8
workspace.restore(run, before)
assert (paper / "main.tex").read_text() == DOC and not (paper / "cvpr.sty").exists()

# A question remains a question. A later request that fails to edit must say so.
replies.append("Use a two-column layout.")
workspace.chat(run, "How do I format this for CVPR 2025?", "", "", "ollama/text", "")
assert not replies and (paper / "main.tex").read_text() == DOC
replies.extend(["Formatted.", "Done."])
result = workspace.chat(run, "Format this for ICLR 2025", "", "", "ollama/text", "")
assert "No formatting edits" in result["messages"][-1]["text"] and (paper / "main.tex").read_text() == DOC

# A tool model that initially gives advice is asked to perform the edit.
turns = ["Here are the required changes.", {"path": "main.tex", "old_text": r"\documentclass{article}",
         "new_text": ICLR}, "Updated."]


def tool_turn(self, model, messages, tools, on_text):
    prompts.append(messages[-1]["content"])
    step = turns.pop(0)
    calls = [{"name": "edit_file", "args": step}] if isinstance(step, dict) else []
    text = "" if calls else step
    return {"calls": calls, "text": text, "message": {"role": "assistant", "content": text}, "cut": False}


llm.LLM.tool_turn = tool_turn
workspace.chat(run, "Convert main.tex to ICLR 2025", "", "", "ollama/tools", "")
assert not turns and "ICLR 2025 Paper Writing Guidelines" in prompts[-3]
assert (paper / "iclr2025_conference.sty").exists() and (paper / "iclr2025_conference.bst").exists()
assert workspace.outline(run)["limit"]["pages"] == 10
assert (paper / "main.tex").read_text().startswith(ICLR)

# Existing imported papers and moved projects retain the matching guidance.
assert "ICLR 2025" in venue.reference(run, ICLR, "Shorten the abstract")
assert not venue.reference(run, ICLR, "Format for CVPR 2026")
assert not venue.detect("% " + ICLR.replace("\n", "\n% "))
assert not venue.detect(r"\documentclass[sn-mathphys-num]{sn-jnl}")
nature = r"\documentclass[pdflatex,sn-nature,lineno,referee]{sn-jnl}"
assert "Nature Article" in venue.reference(run, nature, "Fix the title")
assert set(venue.support_files("nature", nature, {"sn-jnl.cls"})) == {"sn-nature.bst"}
assert not venue.support_files("nature", ICLR, set())
assert "preamble" in venue.check_format("iclr2025", DOC)
assert "twocolumn" in venue.check_format("cvpr2025", CVPR.replace("twocolumn", ""))
assert not venue.check_format("cvpr2025", CVPR)
assert "single manuscript" in venue.check_format("nature", nature + r"\input{intro}")
inputs = Path(run) / "inputs"
inputs.mkdir()
settings = inputs / "settings.json"
settings.write_text(json.dumps({"template_dir": r"C:\old\templates\nature"}))
assert "Nature Article" in venue.reference(run, DOC, "Fix the title")
settings.write_text(json.dumps({"template_dir": "/old/project/template_src"}))
custom = Path(run) / "template_src"
custom.mkdir()
(custom / "guidelines.md").write_text("Use a structured abstract.")
(custom / "template.tex").write_text(r"\documentclass{example}")
ref = venue.reference(run, DOC, "Apply the journal template")
assert "structured abstract" in ref and r"\documentclass{example}" in ref

# Large single-file papers still expose editable preamble and bibliography snippets.
long = DOC.replace("Our results.", "Our results.\n" * 8000)
context, shown = chat._context(run, {"main": "main.tex"}, {"main.tex": long}, "main.tex", 6000, "Format the paper")
assert "main.tex" not in shown and r"\documentclass{article}" in context and r"\bibliography{ours}" in context
assert "middle omitted" in context
new, placed, failed = chat.apply_edits({"main.tex": long}, [("main.tex", "", DOC)], shown)
assert not placed and failed and new["main.tex"] == long
new, placed, failed = chat.apply_edits({"main.tex": long}, [("main.tex", r"\documentclass{article}", CVPR)], shown)
assert placed and not failed and new["main.tex"] == long.replace(r"\documentclass{article}", CVPR)
ws = agent.Workspace(run, workspace.load_state(run), {"main.tex": long}, None, llm.Job("test", run), shown=set())
assert ws.call("write_file", {"path": "main.tex", "content": DOC}).startswith("Error")
assert not ws.changed()
print("ALL VENUE TESTS PASSED")
