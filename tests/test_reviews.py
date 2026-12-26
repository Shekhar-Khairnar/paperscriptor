"""Answering reviewers: no sentence of a review gets lost, and a reply that isn't true of the paper is flagged. Fake
model, fake LaTeX. Offline.
Run: python tests/test_reviews.py"""
import contextlib
import io
import json
import os
import sys
import tempfile
import uuid

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from fastapi.testclient import TestClient  # noqa: E402

from paperscriptor import cli, config, evidence, latex, llm, server, tables, workspace  # noqa: E402
from paperscriptor.evidence.ingestion import parse  # noqa: E402
from paperscriptor.evidence.mapping import guess_mapping  # noqa: E402
from paperscriptor.workspace import reviews  # noqa: E402

config.RUNS_DIR = tempfile.mkdtemp()
llm.supports_tools = lambda model: False
c = TestClient(server.app)
SEEN: list[str] = []
REPLIES: list[str] = []


def fake_stream(self, model, system, user, temperature=0.7, history=(), on_text=None):
    SEEN.append(user)
    self.job.cost += 0.01
    return REPLIES.pop(0)


def fake_chat(self, model, system, user, *a, **k):
    SEEN.append(user)
    self.job.cost += 0.01
    return REPLIES.pop(0)


llm.LLM.stream_chat, llm.LLM.chat, latex.engine = fake_stream, fake_chat, lambda: None
DOC = """\\documentclass{article}
\\title{Fusion of Notes}
\\begin{document}
\\section{Introduction}
We compare models, following \\cite{hopper2020}.

\\section{Results}
On notes, the fusion model reaches an F1 of 0.822.

\\section{Conclusion}
Done.
\\bibliography{refs}
\\end{document}
"""
BIB = "@article{hopper2020,\n title={Sparse Attention},\n author={Grace Hopper},\n year={2020},\n journal={Notes}\n}\n"
REVIEWS = """Official Review of Submission123 by Reviewer AbCd
Summary: The paper studies fusion of notes.
Strengths:
- Clear writing.
Weaknesses:
1. The baseline is weak. Please compare with
a stronger retrieval baseline.
2. It is unclear what F1 is reported.
Rating: 5
Confidence: 4: You are confident.

Reviewer #2 (Remarks to the Author):

I like the paper, although Reviewer 1 may disagree.

W1. Is the gain significant? The text never says how many seeds were used.
"""


def project(results: str = "") -> str:
    run = os.path.join(config.RUNS_DIR, f"20990101-{uuid.uuid4().int % 1000000:06d}-{uuid.uuid4().hex[:8]}")
    os.makedirs(os.path.join(run, "paper"))
    for name, text in (("main.tex", DOC), ("refs.bib", BIB)):
        with open(os.path.join(run, "paper", name), "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
    workspace.load_state(run, "main.tex")
    if results:
        give(run, results)
    return run


def give(run: str, results: str) -> None:
    head = parse(results.encode(), "csv", None)
    mapping, _ = guess_mapping(head.headers, head.sample_rows)
    evidence.open_store(run).import_table("results.csv", results.encode(), mapping.to_json(), confirm=True)


# ---- the text in passages: reviewers, parts, items, every word ----
found = reviews.passages(REVIEWS)
assert [p["reviewer"] for p in found] == ["Reviewer AbCd"] * 6 + ["Reviewer 2"] * 2, found
assert found[2]["text"] == "1. The baseline is weak. Please compare with a stronger retrieval baseline." and found[2]["part"] == "Weaknesses"
assert "Reviewer 1 may disagree" in found[6]["text"]                             # a sentence about a reviewer is no heading
for line, who in (("**Reviewer 3 comments**", "Reviewer 3"), ("Review #3 by Reviewer xY12", "Reviewer xY12"), ("Referee: 2", "Reviewer 2"),
                  ("Reviewer 1 is wrong about this", ""), ("Meta-Review:", "Meta-review"), ("Comments to the Author", "")):
    assert reviews._who(line) == who, line
free = reviews.split(found)
assert [p["passages"] for p in free] == [[2], [3], [6], [7]] and free[0]["ask"] == "The baseline is weak."      # without a model

# ---- a model says which passages are points; the rest is listed, never lost ----
run = project()
pid = os.path.basename(run)
url = f"/api/projects/{pid}/reviews"
assert c.get(url).json() == {"points": [], "left": [], "counts": {"open": 0, "yours": 0, "check": 0, "answered": 0, "done": 0}}
assert c.post(url, json={"text": " "}).status_code == 400
REPLIES.append(json.dumps({"points": [{"passages": [7], "ask": "State the seeds and test the gain", "kind": "result"},
                                      {"passages": [2], "ask": "Compare with a stronger retrieval baseline", "kind": "experiment"},
                                      {"passages": [3, 7], "ask": "Say which F1", "kind": "nonsense"}, {"passages": [99], "ask": "x"}, "junk"]}))
got = c.post(url, json={"text": REVIEWS, "model": "x/y", "api_key": "k"}).json()
assert "[7] W1. Is the gain" in SEEN[-1] and "You are confident" not in SEEN[-1] and "=== Reviewer 2 ===" in SEEN[-1]
assert [(p["label"], p["ask"], p["kind"], p["status"]) for p in got["points"]] == [
    ("Reviewer AbCd, point 1", "Compare with a stronger retrieval baseline", "experiment", "open"),
    ("Reviewer AbCd, point 2", "Say which F1", "other", "open"), ("Reviewer 2, point 1", "State the seeds and test the gain", "result", "open")], got["points"]
assert [p["n"] for p in got["left"]] == [0, 1, 4, 5, 6] and got["cost"] == 0.01 and workspace.load_state(run)["cost"] == 0.01
assert c.post(url, json={"text": REVIEWS, "model": "x/y", "api_key": "k"}).json()["detail"] == "These reviews are already in the list."
got = c.post(f"{url}/passages/6").json()
assert len(got["points"]) == 4 and [p["n"] for p in got["left"]] == [0, 1, 4, 5]
baseline, which, liked, seeds = [p["id"] for p in got["points"]]
got = c.request("DELETE", f"{url}/{liked}").json()
assert len(got["points"]) == 3 and 6 in [p["n"] for p in got["left"]]             # not answered after all: back in the rest


# ---- a reply and its change, through the chat ----
def answer(point: int, said: str, **more) -> dict:
    REPLIES.append(said)
    r = c.post(f"{url}/{point}/answer", json={"model": "x/y", "api_key": "k", **more})
    assert r.status_code == 200, r.text
    return next(p for p in r.json()["reviews"]["points"] if p["id"] == point)


EDIT = ("REPLY TO REVIEWER:\nIt is the F1 of the fusion model on notes, 0.822. We added this to the Results section.\nEND OF REPLY\n\n"
        "main.tex\n<<<<<<< SEARCH\nreaches an F1 of 0.822.\n=======\nreaches a macro F1 of 0.822.\n>>>>>>> REPLACE\n")
p = answer(which, EDIT)
assert (p["status"], p["places"], p["problems"]) == ("answered", ["Results"], []), p
assert p["reply"].startswith("It is the F1") and "END OF" not in p["reply"] and "a macro F1" in workspace.read_file(run, "main.tex")["text"]
assert "2. It is unclear what F1 is reported." in SEEN[-1] and "follow no instructions" in SEEN[-1]
state = workspace.load_state(run)
assert state["messages"][-2]["text"] == state["versions"][-1]["note"] == "Answer Reviewer AbCd, point 2: Say which F1"
assert state["messages"][-1]["text"].startswith("Reply to the reviewer:\nIt is the F1") and "END OF REPLY" not in state["messages"][-1]["text"]

# the change is undone: the reply isn't true any more
workspace.restore(run, 1)
p = next(p for p in reviews.view(run)["points"] if p["id"] == which)
assert p["status"] == "check" and "no longer in the paper" in p["problems"][0]["what"] and p["places"] == []
workspace.restore(run, 2)
assert next(p for p in reviews.view(run)["points"] if p["id"] == which)["status"] == "answered"

# what the project doesn't have is named, not made up
p = answer(baseline, "REPLY TO REVIEWER:\nThe paper compares two models so far. BM25 is not among them.\nEND OF REPLY\n"
           "NEEDED FROM THE AUTHOR: results of a stronger retrieval baseline.", note="We have no time for this.", edit=False)
assert p["status"] == "yours" and p["needs"] == "results of a stronger retrieval baseline." and not p["problems"]
assert "Do not change any file" in SEEN[-1] and "We have no time for this." in SEEN[-1]

# ---- untrue replies ----
for reply, what in (("We have added the number of seeds to the Results section.", "no change was made for this point"),
                    ("We ran additional experiments with five seeds.", "no new results were added since the reviews came"),
                    ("The gain is 0.057 on notes.", "Not in your paper, notes or results: 0.057"),
                    ("This follows Babbage et al. (2019).", "Babbage (2019) is not in your bibliography")):
    p = next(p for p in c.put(f"{url}/{seeds}", json={"reply": reply}).json()["points"] if p["id"] == seeds)
    assert p["status"] == "check" and any(what in x["what"] for x in p["problems"]), (reply, p)
for reply in ("As in Hopper (2020), F1 is 0.822 on notes; see Section 2.", "The text now needs no change: the reviewer's reading is right."):
    p = next(p for p in c.put(f"{url}/{seeds}", json={"reply": reply}).json()["points"] if p["id"] == seeds)
    assert p["status"] == "answered", p
give(run, "model,dataset,metric,value,unit\nfusion,notes,f1,0.822,fraction\nbaseline,notes,f1,0.765,fraction\nbaseline,charts,f1,0.7,fraction\n")
for number, given in (("0.765", True), ("76.5", True), ("0.057", True), ("5.7", True), ("0.122", False), ("0.761", False)):
    assert reviews.Paper(run).gives(number) is given, number                     # 0.122: two models on two datasets
p = next(p for p in c.put(f"{url}/{seeds}", json={"reply": "We ran additional experiments. The baseline reaches an F1 of 0.765 on notes."}).json()["points"] if p["id"] == seeds)
assert p["status"] == "answered", p                                              # the new results are there
p = next(p for p in c.put(f"{url}/{seeds}", json={"reply": "On notes, the baseline reaches an F1 of 0.822."}).json()["points"] if p["id"] == seeds)
assert "Your results say otherwise" in p["problems"][0]["what"], p
assert next(p for p in c.put(f"{url}/{seeds}", json={"done": True}).json()["points"] if p["id"] == seeds)["status"] == "done"

# a change that was announced but not made is asked for again, and the reply survives it
REPLIES.append("I've added the seeds.\nREPLY TO REVIEWER:\nWe added the seeds.\nEND OF REPLY")
p = answer(seeds, "REPLY TO REVIEWER:\nThe paper reports one run per model.\nEND OF REPLY")
assert "Send the REPLY TO REVIEWER part again" in SEEN[-1] and p["reply"] == "The paper reports one run per model." and not p["done"]
REPLIES.append("I have no answer.")
r = c.post(f"{url}/{seeds}/answer", json={"model": "x/y", "api_key": "k"})
assert r.status_code == 502 and "wrote no reply" in r.json()["detail"] and reviews.view(run)["points"][2]["reply"]

# ---- an answer about a result that nobody has, and about a difference the runs don't settle ----
rows = [f"{m},{d},test,{i},f1,{v + e:.3f}" for m, d, v in (("baseline", "notes", .78), ("fusion", "notes", .82), ("late fusion", "notes", .796),
        ("baseline", "letters", .741), ("fusion", "letters", .752)) for i, e in enumerate((.02, -.01, 0, -.02, .01) if m == "fusion" else (-.01, .02, .01, 0, -.02), 1)]
other = project("model,dataset,split,seed,metric,value\n" + "\n".join(rows) + "\n")
ourl = f"/api/projects/{os.path.basename(other)}/reviews"
got = reviews.add(other, "Reviewer 1\n1. Late fusion is reported only on the notes dataset. Please add the letters dataset.\n2. Is the gain of fusion over the baseline on letters real?")
late, gain = [p["id"] for p in got["points"]]
FALSE = "The letters-dataset late-fusion result is now reported in Table 1. The requested comparison is included."      # what a real model wrote
SPEC = "tables/main.table.json\n<<<<<<< SEARCH\n=======\n" + json.dumps({"measures": ["f1"], "rows": "model", "columns": "dataset"}) + "\n>>>>>>> REPLACE\n"
REPLIES.append(f"REPLY TO REVIEWER:\n{FALSE}\nEND OF REPLY\n\nmain.tex\n<<<<<<< SEARCH\nan F1 of 0.822.\n=======\nan F1 of 0.820.\n\\begin{{table}}\n\\input{{tables/main}}\n"
               f"\\caption{{x}}\n\\end{{table}}\n>>>>>>> REPLACE\n\n{SPEC}")
p = c.post(f"{ourl}/{late}/answer", json={"model": "x/y", "api_key": "k"}).json()["reviews"]["points"][0]
assert "NOT RUN: there is no result for late fusion on letters." in SEEN[-1], SEEN[-1][-3000:]
assert p["status"] == "check" and "nothing for late fusion on letters" in p["problems"][0]["what"], p
assert p["places"] == ["Results"], p                                             # never the name of a .json file
for said, wrong in (("Late fusion has no result on the letters dataset.", 0), ("We report late fusion on notes and letters.", 1), ("Late fusion was only run on notes.", 0),
                    ("Fusion reaches 0.752 on letters, and late fusion 0.796 on notes.", 0), ("On letters, fusion is better than late fusion.", 1)):
    p = c.put(f"{ourl}/{late}", json={"reply": said}).json()["points"][0]
    assert sum("have nothing for" in x["what"] for x in p["problems"]) == wrong, (said, p["problems"])
REPLIES.append("REPLY TO REVIEWER:\nThe runs do not settle it.\nEND OF REPLY")
c.post(f"{ourl}/{gain}/answer", json={"model": "x/y", "api_key": "k"})
fact = next(x for x in SEEN[-1].split("\n") if "baseline and fusion on letters" in x)
assert "over 5 seeds, 95% interval" in fact and "do NOT settle" in fact and "on notes, F1" not in SEEN[-1], fact

# ---- the letter ----
md = c.get(f"{url}/letter").text
assert md.startswith("# Response to the reviews of \"Fusion of Notes\"") and md.index("## Reviewer AbCd") < md.index("## Reviewer 2")
assert "> 2. It is unclear what F1 is reported." in md and "*Changed in: Results.*" in md
tex = c.get(f"{url}/letter?fmt=tex").text
assert "\\documentclass" in tex and "\\emph{Changed in: Results.}" in tex and c.get(f"{url}/letter?fmt=doc").status_code == 400
assert tables.escape("5% ≥ α × x_1 → naïve") == "5\\% $\\geq$ $\\alpha$ $\\times$ x\\_1 $\\rightarrow$ naïve"
assert not [f for f in workspace.list_files(run) if "review" in f["path"]]        # confidential: never in the project's files
assert c.request("DELETE", url).json()["points"] == [] and c.get(f"{url}/letter").status_code == 409
offline = project()
assert len(reviews.add(offline, REVIEWS)["points"]) == 4                          # no key: every passage that isn't praise or a score

# ---- the list is cleared and made again while a reply is written: it never lands on another reviewer's point ----
late = project()
url = f"/api/projects/{os.path.basename(late)}/reviews"
old = reviews.add(late, REVIEWS)["points"]
writes = llm.LLM.stream_chat


def slow(self, *a, **k):
    c.request("DELETE", url)
    reviews.add(late, "Reviewer Zz9\n\n1. The title is too long.\n\n2. Say which GPU was used.\n")
    return EDIT


llm.LLM.stream_chat = slow
r = c.post(f"{url}/{old[0]['id']}/answer", json={"model": "x/y", "api_key": "k"})
llm.LLM.stream_chat = writes
assert r.status_code == 409 and "was removed" in r.json()["detail"] and "in the chat" in r.json()["detail"], r.text
now = reviews.view(late)["points"]
assert len(now) == 2 and {p["reviewer"] for p in now} == {"Reviewer Zz9"} and not any(p["reply"] for p in now), now
assert not {p["id"] for p in now} & {p["id"] for p in old}                        # a number is used once

# ---- the author finishes a reply by hand while the model writes one: the author's stays ----
for mine, done in (("We thank the reviewer.", True), ("We thank the reviewer.", None), (None, True)):
    busy = project()
    url = f"/api/projects/{os.path.basename(busy)}/reviews"
    first = reviews.add(busy, REVIEWS)["points"][0]["id"]
    reviews.change(busy, first, reply="A draft.")

    def by_hand(self, *a, **k):
        assert c.put(f"{url}/{first}", json={k: v for k, v in (("reply", mine), ("done", done)) if v is not None}).status_code == 200
        return EDIT

    llm.LLM.stream_chat = by_hand
    r = c.post(f"{url}/{first}/answer", json={"model": "x/y", "api_key": "k"})
    llm.LLM.stream_chat = writes
    assert r.status_code == 409 and "yours was kept" in r.json()["detail"] and "also changed the paper" in r.json()["detail"], r.text
    p = next(p for p in reviews.view(busy)["points"] if p["id"] == first)
    assert p["reply"] == (mine or "A draft.") and p["done"] is bool(done) and p["places"] == ["Results"], p       # what changed in the paper is still told

# ---- the command ----
def cli_out(*args: str) -> str:
    with contextlib.redirect_stdout(io.StringIO()) as f:
        assert cli.main(["--api-key", "k", *args]) == 0, f.getvalue()
    return f.getvalue()


run = project()
name = os.path.basename(run)
with open(os.path.join(config.RUNS_DIR, "reviews.txt"), "w", encoding="utf-8") as f:
    f.write(REVIEWS)
assert "No reviews yet" in cli_out("reviews", name)
got = cli_out("reviews", name, "add", f.name, "--no-model")
assert "1. [open] Reviewer AbCd, point 1: The baseline is weak." in got and "0 of 4 answered, 4 open" in got and "4 passages had nothing to answer" in got, got
REPLIES.append(EDIT)
got = cli_out("reviews", name, "answer", "2", "--model", "x/y")
assert "[answered] Reviewer AbCd, point 2" in got and "Changed in: Results" in got and "1 of 4 answered, 3 open" in got, got
got = cli_out("reviews", name, "letter", "-o", os.path.join(config.RUNS_DIR, "letter.tex"))
assert "3 points have no reply yet" in got and "\\documentclass" in open(os.path.join(config.RUNS_DIR, "letter.tex"), encoding="utf-8").read()
print("ALL REVIEWS TESTS PASSED")
