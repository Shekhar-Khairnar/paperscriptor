"""Writing guides: listed, added to every prompt of a run and to the chat, never above the authors' instructions.
Offline, fake model. Run: python tests/test_guides.py"""
import json
import os
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
os.environ["OPENROUTER_API_KEY"] = ""
from fastapi.testclient import TestClient  # noqa: E402

from paperscriptor import config, latex, llm, server, writing_guides  # noqa: E402

config.RUNS_DIR = tempfile.mkdtemp()
config.HOME = tempfile.mkdtemp()
latex.engine = lambda: None
c = TestClient(server.app)

# ---- the built-in guide: listed with its credit; the prompt gets the rules, not the header
g = {x["id"]: x for x in c.get("/api/config").json()["guides"]}["zhuang-liu-lab"]
assert g["title"] == "Zhuang Liu Lab writing guide" and g["builtin"] and g["source"].startswith("https://github.com/zlab-princeton-internal")
assert "Zhuang Liu" in g["credit"] and "adopt or adapt" in g["credit"], g["credit"]
assert len(g["credit"]) < 160, "short enough for the hint under the picker"
text = writing_guides.guide_text("zhuang-liu-lab")
assert text.startswith("Zhuang Liu Lab writing guide\n\n## Focus") and "Source:" not in text and "Credit:" not in text and "Note:" not in text, text[:200]
assert "\\citep" in text and "No contractions" in text and len(text) < writing_guides.MAX_CHARS
# rules that would make a model invent things, or that only people can follow, are not in it
for bad in ("60+", "Grammarly", "Overleaf", "arXiv", "Dropbox", "OpenReview"):
    assert bad not in text, bad
assert writing_guides.guide_text("") == "" and writing_guides.guide_text("none") == ""
for bad in ("nope", "../secrets", "a/b"):
    try:
        writing_guides.guide_text(bad); raise SystemExit(f"{bad}: expected an error")
    except writing_guides.GuideError:
        pass

# ---- your own guides: a .md file in HOME/guides; one with a built-in's name replaces it; too long is refused
os.makedirs(writing_guides.user_dir())
with open(os.path.join(writing_guides.user_dir(), "our lab.md"), "w", encoding="utf-8") as f:
    f.write("# Our lab's rules\nSource: internal wiki\n\n- Write British English.\n")
with open(os.path.join(writing_guides.user_dir(), "notes.txt"), "w") as f:
    f.write("not a guide")
ids = {x["id"]: x for x in writing_guides.list_guides()}
assert set(ids) == {"zhuang-liu-lab", "our lab"} and not ids["our lab"]["builtin"] and ids["our lab"]["source"] == "internal wiki"
assert writing_guides.guide_text("our lab") == "Our lab's rules\n\n- Write British English."
with open(os.path.join(writing_guides.user_dir(), "long.md"), "w") as f:
    f.write("# Long\n" + "- rule\n" * 3000)
try:
    writing_guides.guide_text("long"); raise SystemExit("expected an error")
except writing_guides.GuideError as e:
    assert "longer than" in str(e)

# ---- in the prompt: after the system prompt, before the authors' instructions, once; not at all without a guide
job = llm.Job("g", tempfile.mkdtemp())
client = llm.LLM("", job)
assert client._with_instructions("SYS") == "SYS"
client.guide, client.instructions = "GUIDE RULES", "AUTHOR RULES"
out = client._with_instructions("SYS")
assert out.index("SYS") < out.index(llm.GUIDE_HEAD) < out.index("GUIDE RULES") < out.index(llm.INSTRUCTIONS_HEAD) < out.index("AUTHOR RULES")
assert "do not invent" in llm.GUIDE_HEAD and "template" in llm.GUIDE_HEAD
assert client._with_instructions(out) == out, "added once"

# ---- a run: every model call carries the guide; it is saved with the paper; an unknown guide is refused
SYSTEMS = []
def fake_chat(self, model, system, user, **k):
    SYSTEMS.append(self._with_instructions(system)); return "Plain answer."
llm.LLM.chat = fake_chat
llm.LLM.stream_chat = lambda self, model, system, user, **k: (SYSTEMS.append(self._with_instructions(system)), "Nothing to change.")[1]
llm.supports_tools = lambda model: False


def start(**mat):
    return c.post("/api/jobs", data={"api_key": "", "writer_model": "ollama/x:1b", "search_model": "ollama/x:1b",
                                     "use_literature": "false", "refine_rounds": "0"},
                  files=[("materials", ("m.json", json.dumps({"idea": "idea", "experimental_log": "acc 91", **mat}), "application/json"))])


r = start(guide="zhuang-liu-lab", instructions="Keep it short.")
assert r.status_code == 200, r.text
for _ in range(300):
    snap = c.get(f"/api/jobs/{r.json()['id']}").json()
    if snap["status"] in ("done", "error", "cancelled"):
        break
    time.sleep(0.1)
assert SYSTEMS and all(s.count("Most paragraphs are 5 to 8 lines") == 1 and "Keep it short." in s for s in SYSTEMS), len(SYSTEMS)
assert any("Writing guide: Zhuang Liu Lab writing guide." in l for l in snap["logs"]), snap["logs"]
saved = open(os.path.join(snap["run_dir"], "inputs", "writing_guide.md"), encoding="utf-8").read()
assert saved == text
settings = json.load(open(os.path.join(snap["run_dir"], "inputs", "settings.json")))
assert settings["guide_id"] == "zhuang-liu-lab" and "guide" not in settings
r = start(guide="nope")
assert r.status_code == 400 and "no writing guide called 'nope'" in r.json()["detail"]
SYSTEMS.clear()
r = start()                                               # no guide: prompts as before
for _ in range(300):
    snap2 = c.get(f"/api/jobs/{r.json()['id']}").json()
    if snap2["status"] in ("done", "error", "cancelled"):
        break
    time.sleep(0.1)
assert SYSTEMS and not any(llm.GUIDE_HEAD in s for s in SYSTEMS)
assert not os.path.exists(os.path.join(snap2["run_dir"], "inputs", "writing_guide.md"))

# ---- the editor's chat of a paper written with a guide follows it too
from paperscriptor import workspace  # noqa: E402
wchat = sys.modules["paperscriptor.workspace.chat"]
run = os.path.join(config.RUNS_DIR, "20990108-000001-abcdef12")
os.makedirs(os.path.join(run, "paper")); os.makedirs(os.path.join(run, "inputs"))
with open(os.path.join(run, "paper", "main.tex"), "w") as f:
    f.write("\\documentclass{article}\n\\begin{document}\nHi.\n\\end{document}\n")
with open(os.path.join(run, "inputs", "writing_guide.md"), "w", encoding="utf-8") as f:
    f.write(text)
state = workspace.load_state(run, "main.tex")
context, _ = wchat._context(run, state, {"main.tex": "x"}, None)
assert "--- WRITING GUIDE" in context and "No contractions" in context

print("ALL GUIDE TESTS PASSED")
