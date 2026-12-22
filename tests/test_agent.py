"""The chat's tool mode: a local model changes the project by calling tools, against a fake Ollama (no network, no
LaTeX). Run: python tests/test_agent.py"""
import json
import os
import sys
import tempfile
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
os.environ["OPENROUTER_API_KEY"] = ""
from fastapi.testclient import TestClient  # noqa: E402

from paperscriptor import config, latex, llm, server, workspace  # noqa: E402
from paperscriptor.workspace import agent  # noqa: E402

wchat = sys.modules["paperscriptor.workspace.chat"]
config.RUNS_DIR = tempfile.mkdtemp()
config.OLLAMA_URL = "http://ollama.test:11434"
latex.engine = lambda: None
c = TestClient(server.app)

CAPS = ["completion", "tools"]
SCRIPT, BODIES = [], []


class Resp:
    def __init__(self, status, data=None, lines=None):
        self.status_code, self._data, self._lines, self.encoding = status, data, lines or [], None
        self.text = json.dumps(data) if data is not None else ""
    def json(self): return self._data
    def iter_lines(self, decode_unicode=True): yield from self._lines
    def close(self): pass


def fake_post(url, json=None, stream=False, timeout=None, headers=None):
    if url.endswith("/api/show"):
        return Resp(200, {"capabilities": CAPS})
    BODIES.append(__import__("copy").deepcopy(json))
    step = SCRIPT.pop(0)
    if isinstance(step, Resp):
        return step
    msg = {"role": "assistant", "content": step} if isinstance(step, str) else \
          {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": n, "arguments": a}} for n, a in step]}
    dumps = __import__("json").dumps
    return Resp(200, lines=[dumps({"message": msg, "done": False}),
                            dumps({"message": {"content": ""}, "done": True, "done_reason": "stop"})])


llm.requests.post = fake_post
DOC = "\\documentclass{vgtc}\n\\begin{document}\nHello world.\n\\includegraphics{Fig1 Overview.png}\n\\end{document}\n"
MODEL = "ollama/gpt-oss:20b"


def project(files, main):
    pid = f"20990106-{uuid.uuid4().int % 1000000:06d}-{uuid.uuid4().hex[:8]}"
    run = os.path.join(config.RUNS_DIR, pid)
    for rel, data in files.items():
        path = os.path.join(run, "paper", *rel.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data if isinstance(data, bytes) else data.encode())
    workspace.load_state(run, main)
    return pid, run


def ask(pid, message, *script, **extra):
    SCRIPT[:] = script
    BODIES.clear()
    r = c.post(f"/api/projects/{pid}/chat", json={"message": message, "model": MODEL, **extra})
    assert r.status_code == 200, r.text
    assert not SCRIPT, f"the model was not asked again: {SCRIPT}"
    return r.json()["messages"][-1]["text"], workspace.load_state(run)


has = lambda rel: os.path.isfile(os.path.join(run, "paper", *rel.split("/")))
read = lambda rel: open(os.path.join(run, "paper", *rel.split("/")), encoding="utf-8").read()

# ---- 1. "move main.tex to the root": one real move, the main file follows, the app says what happened
pid, run = project({"to/main.tex": DOC, "vgtc.cls": "% class\n", "template.tex": DOC, "README": b"x",
                    "Fig1 Overview.png": b"\x89PNG1", "Fig2 Data.png": b"\x89PNG2"}, "to/main.tex")
text, st = ask(pid, "move main tex to root folder then",
               [("list_files", {})], [("move_file", {"path": "to/main.tex", "new_path": "main.tex"})],
               "main.tex is now in the root, next to vgtc.cls.")
assert has("main.tex") and not has("to/main.tex") and st["main"] == "main.tex", st["main"]
assert text == "main.tex is now in the root, next to vgtc.cls.\n\nDone: Moved to/main.tex to main.tex.", text
assert BODIES[0]["tools"] == agent.TOOLS and BODIES[0]["messages"][0]["content"] == agent.AGENT_SYSTEM_PROMPT
listing, moved = BODIES[1]["messages"][-1], BODIES[2]["messages"][-1]
assert listing["role"] == "tool" and "to/main.tex  (MAIN FILE)" in listing["content"] and "Fig1 Overview.png" in listing["content"]
assert moved == {"role": "tool", "tool_name": "move_file", "content": "Moved to/main.tex to main.tex. main.tex is the main file."}
assert BODIES[2]["messages"][-2]["tool_calls"][0]["function"]["name"] == "move_file"   # its own call is in the conversation

# ---- 2. the next message works, and undo brings the old place and main file back
text, st = ask(pid, "thanks", "You're welcome.")
assert text == "You're welcome." and st["version"] == 2
c.post(f"/api/projects/{pid}/restore", json={"version": 1})
assert has("to/main.tex") and not has("main.tex") and workspace.load_state(run)["main"] == "to/main.tex"

# ---- 3. only talking: asked once to do it; still only talking: the author is told nothing changed
text, st = ask(pid, "make main.tex in the root", "I'll create main.tex at the root with the paper content.",
               [("copy_file", {"path": "to/main.tex", "new_path": "main.tex"}), ("set_main_file", {"path": "main.tex"})],
               "Done.")
assert "did not call a tool" in BODIES[1]["messages"][-1]["content"]
assert has("main.tex") and has("to/main.tex") and st["main"] == "main.tex"
assert "Copied to/main.tex to main.tex; Main file is now main.tex" in text, text
v = st["version"]
text, st = ask(pid, "fix it", "I replaced the broken file and removed the old one.", "I have removed the old file.")
assert "didn't make it" in text and st["version"] == v, text

# ---- 4. edits: a wrong passage gets the closest place back, then the right one is applied; LaTeX survives JSON
text, st = ask(pid, "say hi", [("edit_file", {"path": "main.tex", "old_text": "Hello  wrld.", "new_text": "Hi."})],
               [("edit_file", {"path": "main.tex", "old_text": "Hello world.", "new_text": "\x08egin{center}\textbf{Hi} \x0crac12\\end{center}"})],
               "Changed the greeting.")
miss = BODIES[1]["messages"][-1]["content"]
assert miss.startswith("Error: old_text was not found in main.tex") and "Hello world." in miss, miss
assert "\\begin{center}\\textbf{Hi} \\frac12\\end{center}" in read("main.tex"), read("main.tex")
assert "Done: Edited main.tex." in text

# ---- 5. guards: shortening a file, emptying the main file, unknown files and tools, deleting figures or the main file
ws = agent.Workspace(run, workspace.load_state(run), {"main.tex": DOC, "long.tex": "word " * 1000, "a.tex": "x\nx\n"}, None, llm.Job("a", tempfile.mkdtemp()))
short = {"path": "long.tex", "content": "% rest unchanged"}
assert ws.call("write_file", short).startswith("Error: nothing was written") and not ws.changed()
assert ws.call("write_file", short).startswith("Replaced")                              # asked for on purpose
assert "no \\documentclass" in ws.call("write_file", {"path": "main.tex", "content": "Hi"})
assert "more than once" in ws.call("edit_file", {"path": "a.tex", "old_text": "x", "new_text": "y"})
assert ws.call("edit_file", {"path": "a.tex", "old_text": "x", "new_text": "y", "replace_all": True}) == "Edited a.tex."
assert "Did you mean main.tex" in ws.call("read_file", {"path": "sub/main.tex"})
assert "there is no tool called 'rm'" in ws.call("rm", {}) and "not valid JSON" in ws.call("read_file", "{bad")
assert ws.call("functions.read_file", '{"file_path": "main.tex"}').startswith("main.tex, lines 1-")   # as some models write it
assert "main file" in ws.call("delete_file", {"path": "main.tex"})
assert "can't delete it" in ws.call("delete_file", {"path": "Fig1 Overview.png"}) and "Fig1 Overview.png" in ws.others
assert ws.call("delete_file", {"path": "../../x.tex"}).startswith("Error")                # never outside the project
assert ws.call("write_file", {"path": "../evil.tex", "content": "x"}).startswith("Error")

# ---- 6. figures with spaces in their names: moved and copied on disk, two can swap names
text, st = ask(pid, "put the figures in figures/",
               [("move_file", {"path": "Fig1 Overview.png", "new_path": "figures/Fig1 Overview.png"}),
                ("copy_file", {"path": "figures/Fig1 Overview.png", "new_path": "figures/copy.png"})],
               [("move_file", {"path": "Fig2 Data.png", "new_path": "tmp.png"}),
                ("move_file", {"path": "figures/Fig1 Overview.png", "new_path": "Fig2 Data.png"}),
                ("move_file", {"path": "tmp.png", "new_path": "figures/Fig1 Overview.png"})], "Moved them.")
raw = lambda rel: open(os.path.join(run, "paper", *rel.split("/")), "rb").read()
assert raw("figures/Fig1 Overview.png") == b"\x89PNG2" and raw("Fig2 Data.png") == b"\x89PNG1", "swapped"
assert raw("figures/copy.png") == b"\x89PNG1" and not has("Fig1 Overview.png") and not has("tmp.png")
text, _ = ask(pid, "and now?", "Nothing left.")                                           # the next message still works

# ---- 7. a call that isn't JSON, a cut-off reply and a model that can't call tools after all
bad = Resp(200, lines=[json.dumps({"error": "error parsing tool call: raw='{\"path\"' invalid"})])
cut = Resp(200, lines=[json.dumps({"message": {"content": ""}, "done": True, "done_reason": "length"})])
text, st = ask(pid, "add notes", bad, cut, [("append_to_file", {"path": "notes.txt", "content": "one"})],
               [("append_to_file", {"path": "notes.txt", "content": "two"})], "Added notes.")
assert read("notes.txt") == "one\ntwo\n" and "Done: Created notes.txt." in text, text
assert "double every backslash" in BODIES[1]["messages"][-1]["content"] and "cut off" in BODIES[2]["messages"][-1]["content"]
text, st = ask(pid, "rename the notes", Resp(400, {"error": "registry/x does not support tools"}),
               'Renamed.\nMOVE notes.txt -> my notes.txt\n')
assert has("my notes.txt") and not has("notes.txt") and "tools" not in BODIES[1], text     # edits written as text
assert llm.supports_tools(MODEL) is False
llm._tool_models.clear()

# ---- 8. paths with spaces in text commands; ordinary sentences are not commands
ops = wchat.parse_file_ops('MOVE Fig1 A.png -> figures/Fig1 A.png\nCOPY "my a.tex" to `b c.tex`\nDELETE `old file.tex`\n'
                           "Move the introduction before the method.\nDelete the old text.\n")
assert ops == [("move", "Fig1 A.png", "figures/Fig1 A.png"), ("copy", "my a.tex", "b c.tex"), ("delete", "old file.tex", "")], ops

# ---- 9. LaTeX errors: the model sees them and fixes them; a project that was broken before keeps its edits
builds = []
def fake_compile(paper_dir, main="main.tex", timeout=600, search_dirs=()):
    src = open(os.path.join(paper_dir, main), encoding="utf-8").read()
    builds.append(paper_dir)
    errs = [{"file": main, "line": 3, "message": "Undefined control sequence."}] if "\\oops" in src else []
    pdf = os.path.join(paper_dir, os.path.splitext(os.path.basename(main))[0] + ".pdf")
    if "\\nopdf" in src:
        return {"ok": False, "pdf": None, "engine": "fake", "errors": errs or [{"file": main, "line": 2, "message": "Missing begin."}],
                "seconds": 0, "message": "no pdf", "status": "no_pdf"}
    open(pdf, "wb").write(b"%PDF")
    return {"ok": not errs, "pdf": pdf, "engine": "fake", "errors": errs, "seconds": 0, "message": "", "status": "errors" if errs else "ok"}
latex.engine, latex.compile_project = (lambda: "fake"), fake_compile
SIMPLE = "\\documentclass{article}\n\\begin{document}\nText.\n\\end{document}\n"
pid, run = project({"main.tex": SIMPLE}, "main.tex")
text, st = ask(pid, "change it", [("edit_file", {"path": "main.tex", "old_text": "Text.", "new_text": "\\\\oops New."})],
               "Changed.", [("edit_file", {"path": "main.tex", "old_text": "\\oops ", "new_text": ""})],
               [("compile_project", {})], "Changed and fixed.")
assert "Undefined control sequence" in BODIES[2]["messages"][-1]["content"], BODIES[2]["messages"][-1]
assert BODIES[4]["messages"][-1]["content"].startswith("Compiled without errors")
assert "New." in read("main.tex") and "oops" not in read("main.tex") and text.startswith("Changed and fixed."), text
assert st["compile"]["pdf"] and st["compile"]["version"] == st["version"]
# it built before and the model can't fix it: undone, with the reason
v, before = st["version"], read("main.tex")
text, st = ask(pid, "break it", [("edit_file", {"path": "main.tex", "old_text": "New.", "new_text": "\\oops"})], "Ok.", "Ok.", "Ok.")
assert read("main.tex") == before and st["version"] == v and "It was undone" in text and "Done:" not in text, text
# it did not build before: moving the file is kept, although errors remain (they were there before)
pid, run = project({"to/main.tex": SIMPLE.replace("Text.", "\\nopdf")}, "to/main.tex")
text, st = ask(pid, "move it to the root", [("move_file", {"path": "to/main.tex", "new_path": "main.tex"})], "Moved.", "Moved.", "Moved.")
assert has("main.tex") and not has("to/main.tex") and st["main"] == "main.tex", text
assert "didn't build before this change either, so the change was kept" in text and "Done: Moved" in text, text
latex.engine = lambda: None

# ---- 10. long conversations: old tool results go first, the request and the last turns stay
msgs = [{"role": "system", "content": "S" * 100}, {"role": "user", "content": "request"}]
for i in range(10):
    msgs += [{"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "write_file", "arguments": {"path": "a", "content": "c" * 2000}}}]},
             {"role": "tool", "tool_name": "read_file", "content": f"{i}" * 3000}]
agent.fit(msgs, 25_000)
assert sum(map(agent._size, msgs)) <= 25_000 and msgs[1]["content"] == "request" and msgs[-1]["content"] == "9" * 3000
assert "Removed to save space" in msgs[3]["content"]

# ---- Inkling editor on a 64K context. The compiler root stays open while edits touch two other files.
MODEL = "ollama/hf.co/bartowski/Inkling-2-Mini-GGUF:Q8_0"
config.OLLAMA_NUM_CTX = 65536
root = SIMPLE.replace("Text.", "\\input{sections/intro}\n\\input{sections/results}")
pid, run = project({"main.tex": root, "sections/intro.tex": "Old premise.", "sections/results.tex": "Old result.",
                    "sections/notes.tex": "notes"}, "main.tex")
stalled = Resp(200, lines=[json.dumps({"message": {"thinking": "wait " * 900}}), "unreachable"])
intro = {"path": "sections/intro.tex", "old_text": "Old premise.", "new_text": "New premise."}
result = {"path": "sections/results.tex", "old_text": "Old result.", "new_text": "New result."}
live = []
def with_status(url, **kwargs):
    if url.endswith("/api/chat"):
        live.append(workspace.chat_status(run))
    return fake_post(url, **kwargs)
llm.requests.post = with_status
text, st = ask(pid, "Edit intro.tex and results.tex", stalled, [("search_project", {"query": "old"})],
               [("edit_file", intro)], [("edit_file", result)], "Updated both.", open_path="main.tex", reasoning="low")
assert BODIES[0]["think"] == "low" and BODIES[1]["think"] is False
assert BODIES[0]["options"]["num_ctx"] == 65536 and BODIES[0]["options"]["num_predict"] == 8192
assert BODIES[0]["messages"] == BODIES[1]["messages"]
assert "sections/results.tex:1:" in BODIES[2]["messages"][-1]["content"]
assert live[-2]["edit"]["path"] == intro["path"] and live[-1]["edit"]["path"] == result["path"]
assert read("main.tex") == root and read(intro["path"]) == "New premise." and read(result["path"]) == "New result."
assert st["version"] == 2 and st["main"] == "main.tex"
assert set(st["messages"][-1]["diff"]["files"]) == {intro["path"], result["path"]}
llm.requests.post = fake_post

# When tool generation stalls without edits, switch to text edits once. The explicitly named file wins
# over the open file for a pathless block. A later failure cannot erase an already successful edit.
block = "<<<<<<< SEARCH\nNew premise.\n=======\nRevised premise.\n>>>>>>> REPLACE"
text, st = ask(pid, "Rewrite intro.tex", stalled, block, open_path="main.tex")
assert BODIES[0]["think"] is False and "tools" not in BODIES[1] and BODIES[1]["think"] is False
assert read("main.tex") == root and read(intro["path"]) == "Revised premise."
text, st = ask(pid, "Edit results.tex", [("edit_file", {**result, "old_text": "New result.", "new_text": "Revised."})], stalled)
assert "stopped before finishing" in text and read(result["path"]) == "Revised."
loop = [("read_file", {"path": "main.tex"})]
text, st = ask(pid, "Update sections/results.tex", loop, loop, loop,
               "sections/results.tex\n<<<<<<< SEARCH\nRevised.\n=======\nUpdated.\n>>>>>>> REPLACE")
assert "tools" not in BODIES[-1] and read(result["path"]) == "Updated."
text, st = ask(pid, "Rewrite intro.tex", "Here's how to do that.", [("edit_file", {
    **intro, "old_text": "Revised premise.", "new_text": "Better."})], "Done.")
assert read(intro["path"]) == "Better."
text, st = ask(pid, "How do I edit intro.tex?", "Use the Files pane.")
assert len(BODIES) == 1 and read(intro["path"]) == "Better."
text, st = ask(pid, "Edit intro.tex and results.tex", [("edit_file", {**intro, "old_text": "Better."})],
               "Done.", [("edit_file", {**result, "old_text": "Updated."})], "Done.")
assert "sections/results.tex" in BODIES[2]["messages"][-1]["content"]
assert read(intro["path"]) == "New premise." and read(result["path"]) == "New result."
text, st = ask(pid, "Rewrite intro.tex", "Here is my plan.", "Done.", block)
assert len(BODIES) == 3 and "tools" not in BODIES[-1] and read(intro["path"]) == "Revised premise."

# Even a main file larger than the budget leaves room for named files and an excerpt of each long file.
long_files = {"main.tex": root + "x" * 150000, "sections/intro.tex": "Intro" * 8000,
              "sections/results.tex": "Results" * 6000, "paper.cls": "Class definition"}
context, shown = wchat._context(run, st, long_files, "main.tex", 14000, "Edit intro.tex, results.tex and paper.cls")
assert "paper.cls" in shown and "IntroIntro" in context and "ResultsResults" in context and root in context
assert wchat._mentioned_files("edit intro.tex", {"x/intro.tex": "", "y/intro.tex": ""}) == []
assert wchat._ordered_for_context({"main": "sub/main.tex"}, {"sub/main.tex": r"\input{chapters/a}",
    "sub/chapters/a.tex": r"\input{b}", "sub/chapters/b.tex": "", "aaa.tex": ""}, "sub/main.tex")[1:3] == [
        "sub/chapters/a.tex", "sub/chapters/b.tex"]

# ---- 11. long jobs go on by themselves while they change things; reading without acting or the hard limit ends them
agent.MAX_STEPS, agent.MAX_TOTAL_STEPS, agent.IDLE_STEPS = 3, 7, 2
add = lambda s: [("append_to_file", {"path": "notes.tex", "content": s})]
look = lambda n: [("read_file", {"path": "main.tex", "start_line": n})]
pid, run = project({"main.tex": DOC}, "main.tex")
text, st = ask(pid, "work through notes.tex", add("a"), add("b"), add("c"), look(1), add("d"), "Added the notes.")
assert read("notes.tex") == "a\nb\nc\nd\n" and text.startswith("Added the notes.") and "Stopped" not in text, text
text, st = ask(pid, "work through notes.tex", *(add(s) for s in "efghijk"))
assert read("notes.tex").endswith("j\nk\n") and "Stopped after 7 steps, the most" in text, text   # the hard limit
v = st["version"]
text, st = ask(pid, "rank the citations", look(1), look(2), look(3), look(4), look(5))
assert "without changing any file" in BODIES[3]["messages"][-1]["content"], BODIES[3]["messages"][-1]
assert "kept reading without changing anything" in text and "empty reply" not in text and st["version"] == v, text
text, st = ask(pid, "rank the citations", look(1), look(2), look(3), add("z"), "Ranked them.")
assert read("notes.tex").endswith("k\nz\n") and text.startswith("Ranked them."), text   # acted after being asked
agent.MAX_STEPS, agent.MAX_TOTAL_STEPS, agent.IDLE_STEPS = 30, 120, 10

# ---- 12. cloud models keep the text edits; stopping leaves the project alone
assert llm.supports_tools("openai/gpt-6-luna") is False
pid, run = project({"main.tex": SIMPLE}, "main.tex")
def stop_now(*a, **k):
    workspace.stop(run); return fake_post(*a, **k)
llm.requests.post = lambda url, **k: fake_post(url, **k) if url.endswith("/api/show") else stop_now(url, **k)
SCRIPT[:] = [[("write_file", {"path": "x.tex", "content": "x"})]]
d = c.post(f"/api/projects/{pid}/chat", json={"message": "go", "model": MODEL}).json()
assert d["messages"][-1]["text"].startswith("Stopped") and not has("x.tex"), d["messages"][-1]

print("ALL AGENT TESTS PASSED")
