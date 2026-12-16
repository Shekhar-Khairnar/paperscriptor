"""Audit fix (P1): an edit changes the occurrence the author selected, even when the same text appears elsewhere;
a stale or ambiguous selection is a clear conflict with no unintended edit; the author's own edits made while a
reply was pending are kept. Fake model, no LaTeX. Offline.
Run: python tests/test_selection_edits.py"""
import os
import sys
import tempfile
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
from fastapi.testclient import TestClient  # noqa: E402

from paperscriptor import config, latex, llm, server, workspace  # noqa: E402
wchat = sys.modules["paperscriptor.workspace.chat"]   # the package exports a function named chat

config.RUNS_DIR = tempfile.mkdtemp()
latex.engine = lambda: None

# ---------------------------------------------------------------- 1. the replacement itself
TWICE = "Intro. Results improved. More.\n\nConclusion. Results improved. End.\n"
second = TWICE.rindex("Results improved.")
span = ["main.tex", second, second + len("Results improved.")]
edit = [("main.tex", "Results improved.", "Scores rose.")]
new, n, failed = wchat.apply_edits({"main.tex": TWICE}, edit, {"main.tex"}, span=span)
assert n == 1 and not failed
assert new["main.tex"] == "Intro. Results improved. More.\n\nConclusion. Scores rose. End.\n", new  # the second only
new, n, failed = wchat.apply_edits({"main.tex": TWICE}, edit, {"main.tex"})        # no selection: never the first by luck
assert n == 0 and failed and failed[0][3].startswith("ambiguous"), failed
assert new["main.tex"] == TWICE
new, n, _ = wchat.apply_edits({"main.tex": TWICE}, [("main.tex", "Intro.", "Opening.")], {"main.tex"}, span=span)
assert n == 1 and new["main.tex"].startswith("Opening. Results improved.")          # a unique match elsewhere still works
new, n, _ = wchat.apply_edits({"main.tex": TWICE}, [("main.tex", "Results improved.", "Scores rose.", True)], {"main.tex"})
assert n == 1 and new["main.tex"].count("Scores rose.") == 2                        # one block, every place on purpose
# changed whitespace in the file, math and a citation in the passage, non-ASCII text before it
MATH = "Ünïcode 😀 first: Results  improved $p<0.05$~\\cite{K}.\n\nThen: Results improved\n$p<0.05$~\\cite{K}.\n"
s2 = MATH.rindex("Results improved")
end2 = MATH.rindex("}.") + 2
new, n, failed = wchat.apply_edits({"a.tex": MATH}, [("a.tex", "Results improved $p<0.05$~\\cite{K}.", "Scores rose.")],
                                   {"a.tex"}, span=["a.tex", s2, end2])
assert n == 1 and new["a.tex"] == "Ünïcode 😀 first: Results  improved $p<0.05$~\\cite{K}.\n\nThen: Scores rose.\n", new
# several edits in the same file: the selection's place follows the earlier ones
new, n, failed = wchat.apply_edits({"main.tex": TWICE}, [("main.tex", "Intro.", "A much longer opening sentence."),
                                                         ("main.tex", "Results improved.", "Scores rose.")],
                                   {"main.tex"}, span=list(span))
assert n == 2 and new["main.tex"].endswith("Conclusion. Scores rose. End.\n") and "opening sentence. Results improved." in new["main.tex"]
# the block header: SEARCH ALL is a deliberate change everywhere, SEARCH is one place
edits = wchat.parse_edits("ok\nmain.tex\n<<<<<<< SEARCH ALL\nResults improved.\n=======\nScores rose.\n>>>>>>> REPLACE\n"
                          "main.tex\n<<<<<<< SEARCH\nIntro.\n=======\nHi.\n>>>>>>> REPLACE", "main.tex")
assert [e[3] for e in edits] == [True, False], edits

# ---------------------------------------------------------------- 2. through the chat and the API
CALLS = []
REPLY = {"text": ""}


def fake_stream(self, model, system, user, temperature=0.7, history=(), on_text=None):
    CALLS.append(user)
    if REPLY.get("during"):
        REPLY.pop("during")()
    return REPLY["text"]


llm.LLM.stream_chat = fake_stream
DOC = ("\\documentclass{article}\n\\begin{document}\n\\input{intro}\n\\input{conclusion}\n\\end{document}\n")
INTRO = "\\section{Introduction}\nCafé naïve 😀. Results improved.\nWe study X.\n"
CONC = "\\section{Conclusion}\nResults improved.\n\nResults improved. Overall, X works.\n"


def project(crlf=False):
    pid = f"20990104-{uuid.uuid4().int % 1000000:06d}-{uuid.uuid4().hex[:8]}"
    run = os.path.join(config.RUNS_DIR, pid)
    os.makedirs(os.path.join(run, "paper"))
    for name, text in (("main.tex", DOC), ("intro.tex", INTRO), ("conclusion.tex", CONC)):
        with open(os.path.join(run, "paper", name), "w", encoding="utf-8", newline="\r\n" if crlf else "\n") as f:
            f.write(text)
    workspace.load_state(run, "main.tex")
    return pid, run


def read(run, rel):
    return open(os.path.join(run, "paper", rel), encoding="utf-8").read()


def edit_reply(path, search, replace):
    return f"Changed it.\n{path}\n<<<<<<< SEARCH\n{search}\n=======\n{replace}\n>>>>>>> REPLACE\n"


c = TestClient(server.app)
for crlf in (False, True):
    pid, run = project(crlf)
    # the second "Results improved." of conclusion.tex (the same sentence is also in intro.tex and once more above)
    text = read(run, "conclusion.tex")
    start = text.rindex("Results improved.")
    sel = {"path": "conclusion.tex", "start": start, "end": start + len("Results improved."), "text": "Results improved."}
    REPLY["text"] = edit_reply("conclusion.tex", "Results improved.", "Scores rose.")
    d = c.post(f"/api/projects/{pid}/chat", json={"message": "Rephrase this", "selection": "Results improved.",
                                                    "selection_span": sel, "open_path": "conclusion.tex",
                                                    "api_key": "k", "model": "openai/gpt-6-luna"}).json()
    assert read(run, "conclusion.tex") == "\\section{Conclusion}\nResults improved.\n\nScores rose. Overall, X works.\n"
    assert read(run, "intro.tex").replace("\r\n", "\n") == INTRO                      # the other file is untouched
    assert "line 4" in CALLS[-1].lower() and "conclusion.tex" in CALLS[-1]                   # the model is told where it is
    # Undo restores only that edit
    change = d["messages"][-1]["changes"][0]
    workspace.undo_change(run, d["messages"][-1]["version"], change["id"])
    assert read(run, "conclusion.tex") == CONC

# a stale selection that no longer identifies one place: a clear conflict, no model call, no edit
pid, run = project()
n_calls = len(CALLS)
stale = {"path": "conclusion.tex", "start": 0, "end": 17, "text": "Results improved."}
d = c.post(f"/api/projects/{pid}/chat", json={"message": "Rephrase this", "selection": "Results improved.",
                                                "selection_span": stale, "api_key": "k",
                                                "model": "openai/gpt-6-luna"}).json()
assert len(CALLS) == n_calls and read(run, "conclusion.tex") == CONC
assert d["messages"][-1].get("error") and "select it again" in d["messages"][-1]["text"].lower(), d["messages"][-1]
# stale but unique: found again and used
pid, run = project()
moved = {"path": "intro.tex", "start": 5, "end": 22, "text": "We study X."}
REPLY["text"] = edit_reply("intro.tex", "We study X.", "We study Y.")
c.post(f"/api/projects/{pid}/chat", json={"message": "Change it", "selection": "We study X.", "selection_span": moved,
                                          "api_key": "k", "model": "openai/gpt-6-luna"})
assert "We study Y." in read(run, "intro.tex")
# no selection and an ambiguous SEARCH: retried once, then skipped; nothing changes by luck
pid, run = project()
REPLY["text"] = edit_reply("conclusion.tex", "Results improved.", "Scores rose.")
d = c.post(f"/api/projects/{pid}/chat", json={"message": "Rephrase", "api_key": "k", "model": "openai/gpt-6-luna"}).json()
assert read(run, "conclusion.tex") == CONC and "couldn't be placed" in d["messages"][-1]["text"]
assert "appears 2 times" in CALLS[-1] or "more than once" in CALLS[-1]               # the retry says why
# the author edits the same file while the reply is pending: their text is kept, the edit is not forced over it
pid, run = project()
REPLY["text"] = edit_reply("intro.tex", "We study X.", "We study Y.")
REPLY["during"] = lambda: workspace.save_file(run, "intro.tex", INTRO + "An author's line.\n")
d = c.post(f"/api/projects/{pid}/chat", json={"message": "Change it", "api_key": "k", "model": "openai/gpt-6-luna"}).json()
assert read(run, "intro.tex") == INTRO + "An author's line.\n"
assert "while the reply was being written" in d["messages"][-1]["text"], d["messages"][-1]["text"]
notes = [v["note"] for v in workspace.load_state(run)["versions"]]
assert "Edited intro.tex" in notes                                                   # the author's version is kept
# an edit to another file still goes through, and the history keeps both
pid, run = project()
REPLY["text"] = edit_reply("conclusion.tex", "Overall, X works.", "Overall, it works.")
REPLY["during"] = lambda: workspace.save_file(run, "intro.tex", INTRO + "Mine.\n")
c.post(f"/api/projects/{pid}/chat", json={"message": "Change it", "api_key": "k", "model": "openai/gpt-6-luna"})
assert "Overall, it works." in read(run, "conclusion.tex") and read(run, "intro.tex").endswith("Mine.\n")
notes = [v["note"] for v in workspace.load_state(run)["versions"]]
assert "Edited intro.tex" in notes and notes[-1] == "Change it", notes

# ---------------------------------------------------------------- 3. which file a block goes to; MOVE and DELETE
BLK = "<<<<<<< SEARCH\n\n=======\nX\n>>>>>>> REPLACE\n"
for line, want in (("main.tex", "main.tex"),                                  # a bare path, as asked
                   ("**main.tex** (root):", "main.tex"),                    # decorated
                   ("Create the root-level main.tex:", "main.tex"),         # inside a sentence: never a path with spaces
                   ("sections/intro.tex", "sections/intro.tex")):
    assert wchat.parse_edits(f"ok\n{line}\n{BLK}", "to/main.tex")[0][0] == want, (line, want)
# no path line: the file the reply last named, not silently the main file
got = wchat.parse_edits(f"I'll put the whole document in notes.tex for you.\n\n{BLK}", "to/main.tex")
assert got[0][0] == "notes.tex", got
assert wchat.parse_edits(f"Done.\n\n{BLK}", "to/main.tex")[0][0] == "to/main.tex"   # nothing named: as before
ops = wchat.parse_file_ops("Moving it.\nMOVE to/main.tex -> main.tex\n`DELETE to/old.tex`\nRENAME a.tex to b.tex\n"
                           "main.tex\n<<<<<<< SEARCH\nDELETE inside a block\n=======\n\n>>>>>>> REPLACE\n")
assert ops == [("move", "to/main.tex", "main.tex"), ("delete", "to/old.tex", ""), ("move", "a.tex", "b.tex")], ops
files = {"to/main.tex": "M", "notes.txt": "N"}
f2, moves, removed, notes = wchat.plan_file_ops(
    [("move", "to/main.tex", "main.tex"), ("delete", "nope.tex", ""), ("move", "notes.txt", "main.tex"),
     ("delete", "main.tex", ""), ("move", "fig.png", "figures/fig.png")],
    files, {"to/main.tex", "notes.txt", "fig.png"}, "to/main.tex")
assert f2 == {"main.tex": "M", "notes.txt": "N"} and moves == {"to/main.tex": "main.tex", "fig.png": "figures/fig.png"}
assert removed == ["to/main.tex", "fig.png"], removed
assert any("no such file" in n for n in notes) and any("already exists" in n for n in notes), notes
# moved main file: deleting it under its new name is refused only because it is the main file (checked by path)
_, _, removed2, notes2 = wchat.plan_file_ops([("delete", "to/main.tex", "")], files, {"to/main.tex"}, "to/main.tex")
assert removed2 == [] and "main file" in notes2[0], notes2

# through the chat: "move main.tex to the root" really moves it, the main file follows, and it can be undone
pid = f"20990105-{uuid.uuid4().int % 1000000:06d}-{uuid.uuid4().hex[:8]}"
run = os.path.join(config.RUNS_DIR, pid)
os.makedirs(os.path.join(run, "paper", "to"))
with open(os.path.join(run, "paper", "to", "main.tex"), "w", encoding="utf-8") as f:
    f.write(DOC)
with open(os.path.join(run, "paper", "intro.tex"), "w", encoding="utf-8") as f:
    f.write(INTRO)
with open(os.path.join(run, "paper", "fig.png"), "wb") as f:
    f.write(b"\x89PNG fake")
workspace.load_state(run, "to/main.tex")
v0 = workspace.load_state(run)["version"]
REPLY["text"] = "I moved the main file to the root.\nMOVE to/main.tex -> main.tex\nMOVE fig.png -> figures/fig.png\n"
d = c.post(f"/api/projects/{pid}/chat", json={"message": "move main tex to root folder then", "model": "ollama/fake:1b"}).json()
st = workspace.load_state(run)
assert os.path.isfile(os.path.join(run, "paper", "main.tex")) and not os.path.exists(os.path.join(run, "paper", "to", "main.tex"))
assert read(run, "main.tex") == DOC and st["main"] == "main.tex", st["main"]
assert os.path.isfile(os.path.join(run, "paper", "figures", "fig.png")), "a figure moves as it is"
text = d["messages"][-1]["text"]
assert "Moved to/main.tex to main.tex." in text and "MOVE " not in text, text
assert st["version"] == v0 + 1
# a reply that only claims a change sends nothing; a whole document without a block goes where the reply says
REPLY["text"] = ("Here is the root-level main.tex:\n```latex\n\\documentclass{article}\n\\begin{document}\nNew.\n"
                 "\\end{document}\n```\n")
c.post(f"/api/projects/{pid}/chat", json={"message": "rewrite it", "model": "ollama/fake:1b"})
assert "New." in read(run, "main.tex") and not os.path.exists(os.path.join(run, "paper", "to", "main.tex"))
# undo: the earlier version brings to/main.tex back
d = c.post(f"/api/projects/{pid}/restore", json={"version": v0}).json()
assert os.path.isfile(os.path.join(run, "paper", "to", "main.tex")), "restoring brings the moved file back"
# DELETE through the chat; the main file is refused
REPLY["text"] = "Removing the old intro.\nDELETE intro.tex\nDELETE to/main.tex\n"
d = c.post(f"/api/projects/{pid}/chat", json={"message": "delete intro", "model": "ollama/fake:1b"}).json()
text = d["messages"][-1]["text"]
assert not os.path.exists(os.path.join(run, "paper", "intro.tex")) and "Deleted intro.tex." in text, text
assert os.path.isfile(os.path.join(run, "paper", "to", "main.tex")) and "main file" in text, text

print("ALL SELECTION EDIT TESTS PASSED")
