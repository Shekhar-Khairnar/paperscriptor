"""Safety checks for AI edits: number guard, per-change undo, compile check, careful mode. Run: python tests/test_guards.py"""
import io, os, sys, tempfile, zipfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["OPENROUTER_API_KEY"] = "sk-or-test"
from fastapi.testclient import TestClient
from paperscriptor import config, guards, latex, llm, pipeline, server
wchat = sys.modules["paperscriptor.workspace.chat"]  # the module; workspace.chat is the function

config.RUNS_DIR = tempfile.mkdtemp()
c = TestClient(server.app)

# ---- 1. numbers in prose: keys, labels, lengths, years and small counts are not claims ----
nums = [v for v, _ in guards.numbers_in(
    r"We reach 91.6\% on 28{,}800 cases \cite{He2016} (Table~\ref{tab:3}) in 2017 with 3 runs; "
    r"\includegraphics[width=0.48\linewidth]{fig2.png} \vspace{12pt} latency 1.20 ms.")]
assert nums == [91.6, 28800.0, 1.2], nums

# ---- 2. unsupported numbers: copied, derived (difference, percentage change) and invented ----
src = "MarginRoute 81.4, ConfidenceExit 77.4, FullDepth latency 2.00 ms, MarginRoute latency 1.20 ms"
assert guards.unsupported_numbers("MarginRoute reaches 81.4%.", "", src) == []
assert guards.unsupported_numbers("a gain of 4.0 percentage points", "", src) == []          # 81.4 - 77.4
assert guards.unsupported_numbers("latency falls by 40.0%", "", src) == []                   # (2.00-1.20)/2.00
assert guards.unsupported_numbers("accuracy rises to 93.7%", "", src) == ["93.7"]
assert guards.unsupported_numbers("still 93.7%", "it was 93.7% before", src) == []          # already in the text

# ---- 3. change records: undo one change, keep the other, refuse when edited since ----
old = {"main.tex": "A\nB\nC\nD\nE\nF\nG\n", "notes.md": "x\n"}
new = {"main.tex": "A\nB2\nC\nD\nE\nF2\nG\n", "new.tex": "hello\n"}
hs = guards.hunks(old, new)
assert [(h["file"], h["line"], h["old"], h["new"], h["created"]) for h in hs] == [
    ("main.tex", 2, "B", "B2", False), ("main.tex", 6, "F", "F2", False), ("new.tex", 1, "", "hello\n", True)], hs
assert guards.revert(new["main.tex"], hs[1]) == "A\nB2\nC\nD\nE\nF\nG\n"
later = "intro\n" + new["main.tex"]                       # a line added above later: still found
assert guards.revert(later, hs[0]) == "intro\nA\nB\nC\nD\nE\nF2\nG\n"
assert guards.revert("A\nB3\nC\nD\nE\nF2\nG\n", hs[0]) is None   # the changed line itself was edited again
ins = guards.hunks({"a.tex": "1\n2\n3\n"}, {"a.tex": "1\n2\nnew\n3\n"})[0]
assert ins["removed"] == 0 and guards.revert("1\n2\nnew\n3\n", ins) == "1\n2\n3\n"
dele = guards.hunks({"a.tex": "1\n2\ngone\n3\n"}, {"a.tex": "1\n2\n3\n"})[0]
assert dele["added"] == 0 and guards.revert("1\n2\n3\n", dele) == "1\n2\ngone\n3\n"

# ---- 4. pipeline fixes: invented numbers refused, derived ones and careful-mode drops respected ----
part = "MarginRoute is accurate on Flip in our evaluation setting.\n"
issues = [{"text": "MarginRoute is accurate on Flip", "type": "missing_result", "fix": "MarginRoute reaches 93.7\\% on Flip"}]
new_part, n = pipeline._apply_fixes(part, issues, sources=src)
assert n == 0 and new_part == part and "93.7" in issues[0]["blocked"], issues
issues = [{"text": "MarginRoute is accurate on Flip", "type": "missing_result",
           "fix": "MarginRoute reaches 81.4\\% on Flip, 4.0 percentage points above ConfidenceExit"}]
new_part, n = pipeline._apply_fixes(part, issues, sources=src)
assert n == 1 and "4.0 percentage points" in new_part, new_part
issues = [{"text": "MarginRoute is accurate on Flip", "type": "overreach", "fix": "MarginRoute is accurate", "dropped": "no"}]
assert pipeline._apply_fixes(part, issues, sources=src) == (part, 0)
# style fixes reword only: every number stays and the sentence keeps most of its length
sty = "Notably, MarginRoute reaches 81.4% on Flip, which does not establish general robustness.\n"
ok_fix = "MarginRoute reaches 81.4% on Flip, the shifted test condition we evaluated."
for fix_, applied_ in [("MarginRoute reaches 81.4% on Flip.", 0), ("MarginRoute does well on the shifted Flip test condition overall.", 0),
                       (ok_fix, 1)]:
    out_, n_ = pipeline._apply_fixes(sty, [{"text": sty.strip(), "type": "style", "fix": fix_}], sources=src)
    assert n_ == applied_, (fix_, n_)
assert ok_fix in out_


class FakeLLM:
    def __init__(self, reply): self.reply, self.calls = reply, []
    def chat(self, model, system, user, **k):
        self.calls.append((model, system, user)); return self.reply


job = llm.Job("t", tempfile.mkdtemp())
props = [{"text": "aaaaaaaaaaaaaa", "type": "overreach", "fix": "b"}, {"text": "cccccccccccccc", "type": "repetition", "fix": ""}]
fake = FakeLLM('```json\n{"verdicts": [{"id": 1, "keep": true}, {"id": 2, "keep": false, "why": "removes a correct result"}]}\n```')
assert pipeline.second_opinion(fake, job, "openai/gpt-oss-120b", props, src) == 1
assert "dropped" not in props[0] and props[1]["dropped"] == "removes a correct result"
assert fake.calls[0][0] == "openai/gpt-oss-120b" and "77.4" in fake.calls[0][2]

# careful mode goes through edit_paper: the second model is asked, and its drop is honoured
class TwoModels(FakeLLM):
    def chat(self, model, system, user, **k):
        self.calls.append(model)
        if system == pipeline.SECOND_OPINION_SYSTEM:
            return '{"verdicts": [{"id": 1, "keep": false, "why": "unsupported"}]}'
        return '{"issues": [{"text": "MarginRoute is accurate on Flip", "type": "broken", "fix": "MarginRoute is good"}]}'
two = TwoModels("")
tex = r"\documentclass{article}\begin{document}" + part + r"\end{document}"
out, iss = pipeline.edit_paper(two, job, "openai/gpt-6-luna", tex, src, [], "", careful_model="openai/gpt-oss-120b")
assert out == tex and iss[0]["dropped"] == "unsupported" and two.calls == ["openai/gpt-6-luna", "openai/gpt-oss-120b"], two.calls
out, iss = pipeline.edit_paper(TwoModels(""), job, "m", tex, src, [], "")              # careful off: applied
assert "MarginRoute is good" in out

# careful mode reaches the run settings (web form and CLI share prepare_run)
mat = {"idea": "idea", "experimental_log": "acc 91", "documents": []}
_, cfg = server.prepare_run(api_key="sk-or-x", materials=mat, careful=True)
assert cfg["careful"] and cfg["careful_model"] == config.CAREFUL_MODEL
os.environ["OPENROUTER_API_KEY"] = ""
_, cfg = server.prepare_run(api_key="", writer_model="ollama/qwen3:14b", use_literature=False, materials=mat, careful=True)
assert cfg["careful_model"] == "ollama/qwen3:14b"   # no key: the local writer double-checks itself
os.environ["OPENROUTER_API_KEY"] = "sk-or-test"

# ---- 5. which LaTeX errors an edit caused ----
chg = [{"file": "main.tex", "line": 10, "added": 1}]
base = {"errors": [{"message": "Undefined control sequence \\foo", "file": "main.tex", "line": 40}], "pdf": True}
rec = {"errors": [{"message": "Undefined control sequence \\foo", "file": "main.tex", "line": 41},
                  {"message": "Missing $ inserted", "file": "main.tex", "line": 11}], "pdf": True}
assert [e["line"] for e in wchat.caused_errors(rec, base, chg)] == [11]          # old error that moved is not ours
assert wchat.caused_errors({"errors": [], "pdf": False, "message": "boom"}, base, chg)[0]["message"] == "boom"
assert wchat.caused_errors({"errors": rec["errors"][:1], "pdf": True}, None, chg) == []   # unknown baseline: only nearby

# ---- 6. chat: compile check fixes a broken edit, undoes one it can't fix; per-change undo; number flags ----
MAIN = "\\documentclass{article}\n\\begin{document}\nIntro text.\n\nOur method reaches 91.6\\%.\n\nEnd text.\n\\end{document}\n"
buf = io.BytesIO()
with zipfile.ZipFile(buf, "w") as z:
    z.writestr("main.tex", MAIN)
pid = c.post("/api/projects/import", files=[("files", ("p.zip", buf.getvalue(), "application/zip"))]).json()["id"]
read = lambda: c.get(f"/api/projects/{pid}/file", params={"path": "main.tex"}).json()["text"]

replies, compiles = [], []
llm.LLM.stream_chat = lambda self, model, system, user, temperature=0.7, history=(), on_text=None: replies.pop(0)
latex.engine = lambda: "tectonic"


def fake_compile(paper_dir, main="main.tex", timeout=600, search_dirs=()):
    text = open(os.path.join(paper_dir, main), encoding="utf-8").read()
    lines = text.split("\n")
    errs = [{"message": "Undefined control sequence \\badmacro", "file": main, "line": i + 1}
            for i, line in enumerate(lines) if "\\badmacro" in line]
    compiles.append(len(errs))
    return {"ok": not errs, "pdf": None, "engine": "tectonic", "errors": errs, "seconds": 0.1, "message": ""}
latex.compile_project = fake_compile

edit = lambda s, r: f"Done.\n\nmain.tex\n<<<<<<< SEARCH\n{s}\n=======\n{r}\n>>>>>>> REPLACE"
# a) broken, then fixed on the one retry
replies += [edit("Intro text.", "Intro \\badmacro text."), edit("Intro \\badmacro text.", "Intro text, revised.")]
d = c.post(f"/api/projects/{pid}/chat", json={"message": "revise the intro"}).json()
m = d["messages"][-1]
assert "fixed automatically" in m["text"] and "Intro text, revised." in read() and compiles == [1, 0], (m["text"], compiles)
assert d["compile"]["version"] == d["version"]          # the page won't compile the same version again
# b) broken twice: the whole edit is undone
before = read()
replies += [edit("End text.", "End \\badmacro."), "I can't fix it."]
d = c.post(f"/api/projects/{pid}/chat", json={"message": "change the end"}).json()
m = d["messages"][-1]
assert "was undone" in m["text"] and read() == before and not m.get("version"), m
assert d["compile"]["version"] == d["version"]          # tried in a copy: the PDF and its record are still right
# c) two changes, one with an invented number; undo just one of them
replies += [edit("Intro text, revised.", "Intro text, sharper.") + "\n\nmain.tex\n<<<<<<< SEARCH\nOur method reaches 91.6\\%.\n"
            "=======\nOur method reaches 91.6\\%, and 97.2\\% with tuning.\n>>>>>>> REPLACE"]
d = c.post(f"/api/projects/{pid}/chat", json={"message": "two edits"}).json()
m = d["messages"][-1]
assert len(m["changes"]) == 2 and m["changes"][1]["numbers"] == ["97.2"] and "97.2" in m["text"], m
r = c.post(f"/api/projects/{pid}/undo-change", json={"version": m["version"], "change": m["changes"][1]["id"]})
assert r.status_code == 200, r.text
text = read()
assert "Intro text, sharper." in text and "97.2" not in text and "reaches 91.6\\%." in text, text
again = c.post(f"/api/projects/{pid}/undo-change", json={"version": m["version"], "change": m["changes"][1]["id"]})
assert again.status_code == 409
d = r.json()
assert d["messages"][-1]["role"] == "event" and "Undid one change" in d["messages"][-1]["text"]
assert [x for x in d["messages"] if x.get("version") == m["version"]][0]["changes"][1]["undone"] is True

# ---- 7. live view: the edit block being written right now ----
le = wchat.live_edit
assert le("Sure.\n") is None
assert le("Sure.\n\nmain.tex\n<<<<<<< SEARCH\nOld li") == {"index": 0, "path": "main.tex", "search": "Old li", "replace": None, "complete": False}
part_ = le("Sure.\n\nsec/a.tex\n<<<<<<< SEARCH\nOld line.\n=======\nNew li")
assert part_ == {"index": 0, "path": "sec/a.tex", "search": "Old line.", "replace": "New li", "complete": False}, part_
done = le("x\nmain.tex\n<<<<<<< SEARCH\nA\n=======\nB\n>>>>>>> REPLACE\n\nmain.tex\n<<<<<<< SEARCH\nC\n=======\nD\n>>>>>>> REPLACE")
assert done == {"index": 1, "path": "main.tex", "search": "C", "replace": "D", "complete": True}, done
# a change whose neighbouring line was edited since can still be undone on its own
ctx = guards.hunks({"a.tex": "x\nold\ny\n"}, {"a.tex": "x\nnew\ny\n"})[0]
assert guards.revert("x2\nnew\ny\n", ctx) == "x2\nold\ny\n"

# ---- 8. review: keep one change, keep all ----
replies += [edit("Intro text, sharper.", "Intro text, final.") + "\n\nmain.tex\n<<<<<<< SEARCH\nEnd text.\n=======\nEnd text, final.\n>>>>>>> REPLACE"]
m = c.post(f"/api/projects/{pid}/chat", json={"message": "two more"}).json()["messages"][-1]
d = c.post(f"/api/projects/{pid}/accept-changes", json={"version": m["version"], "change": 1}).json()
mm = [x for x in d["messages"] if x.get("version") == m["version"]][0]
assert mm["changes"][0]["accepted"] and not mm["changes"][1].get("accepted")
d = c.post(f"/api/projects/{pid}/accept-changes", json={}).json()
pending = [ch for x in d["messages"] if x.get("role") == "assistant" for ch in x.get("changes") or []
           if not ch.get("accepted") and not ch.get("undone")]
assert pending == [], pending

# ---- 9. a generated paper: what the editor pass and fact check changed is listed for review ----
gen = os.path.join(config.RUNS_DIR, "20990101-000000-abcdef12")
os.makedirs(os.path.join(gen, "paper"))
BEFORE = "\\documentclass{article}\n\\begin{document}\nWe always win.\n\nSame line.\n\\end{document}\n"
AFTER = "\\documentclass{article}\n\\begin{document}\nWe win on both tested datasets.\n\nSame line.\n\\end{document}\n"
open(os.path.join(gen, "paper", "main.tex"), "w").write(AFTER)
open(os.path.join(gen, "paper", "main.aux"), "w").write("\\newlabel{fig:acc}{{2}{3}}\n\\newlabel{tab:main}{{1}{2}}\n")
open(os.path.join(gen, "paper", "refs.bib"), "w").write(
    "@inproceedings{He2016Deep,\n  title = {Deep Residual Learning},\n  author = {He, Kaiming and Zhang, Xiangyu},\n"
    "  year = {2016},\n  booktitle = {CVPR}\n}\n")
import json as _json
open(os.path.join(gen, "auto_edits.json"), "w").write(_json.dumps({"before": BEFORE, "issues": [
    {"text": "We always win.", "fix": "We win on both tested datasets.", "type": "absolute", "why": "not strictly true", "applied": True}]}))
d = c.get(f"/api/projects/{os.path.basename(gen)}").json()
auto = d["messages"][0]
assert auto["auto"] and auto["version"] == 1 and len(auto["changes"]) == 1, auto
assert auto["changes"][0]["why"] == "absolute: not strictly true" and "We always win." == auto["changes"][0]["old"]
r = c.post(f"/api/projects/{os.path.basename(gen)}/undo-change", json={"version": 1, "change": 1})
assert r.status_code == 200 and "We always win." in open(os.path.join(gen, "paper", "main.tex")).read()

# ---- 10. readable view data: label numbers (counted when there is no .aux) and bibliography entries ----
from paperscriptor.workspace import project as wproject
src_ = (r"\section{Intro}\label{sec:intro} \begin{figure}\label{fig:a}\end{figure} \begin{equation*}x\end{equation*}"
        r"\section{Method} \subsection{Model}\label{sec:model} \begin{table}\caption{t}\label{tab:a}\end{table}"
        r"\begin{equation}y\label{eq:y}\end{equation} \begin{figure*}\label{fig:b}\end{figure*} \appendix \section{Proofs}\label{app:p}")
assert wproject.count_labels(src_) == {"sec:intro": "1", "fig:a": "1", "sec:model": "2.1", "tab:a": "1", "eq:y": "1",
                                        "fig:b": "2", "app:p": "A"}, wproject.count_labels(src_)
info = c.get(f"/api/projects/{os.path.basename(gen)}/docinfo").json()
assert info["labels"] == {"fig:acc": "2", "tab:main": "1"}, info
assert info["bib"]["He2016Deep"] == {"title": "Deep Residual Learning", "authors": "He, Kaiming and Zhang, Xiangyu",
                                     "year": "2016", "venue": "CVPR"}, info
open(os.path.join(gen, "paper", "refs.bib"), "w").write(      # BibTeX also allows @type(...) instead of @type{...}
    "@article{Vaswani2017,\n  title = {Attention Is All You Need},\n  author = {Vaswani, Ashish},\n  year = 2017,\n"
    "  journal = {NeurIPS}\n}\n\n@inproceedings(Devlin2019,\n  title = {{BERT}: Pre-training},\n"
    "  author = \"Devlin, Jacob\",\n  year = {2019},\n  booktitle = {NAACL}\n)\n")
info = c.get(f"/api/projects/{os.path.basename(gen)}/docinfo").json()
assert info["bib"] == {"Vaswani2017": {"title": "Attention Is All You Need", "authors": "Vaswani, Ashish", "year": "2017",
                                       "venue": "NeurIPS"},
                       "Devlin2019": {"title": "BERT: Pre-training", "authors": "Devlin, Jacob", "year": "2019",
                                      "venue": "NAACL"}}, info

# ---- 11. outline (follows \input), compare versions, bring back one part, comments ----
buf = io.BytesIO()
with zipfile.ZipFile(buf, "w") as z:
    z.writestr("main.tex", "\\documentclass{article}\n\\begin{document}\n\\section{Intro}\nOne two three four.\n"
               "\\input{sec/results}\n\\section*{Thanks}\nFive.\n\\bibliography{refs}\n\\end{document}\n")
    z.writestr("sec/results.tex", "\\section{Results}\nSix seven eight.\n\\subsection{Main}\nNine ten.\n"
               "\\begin{table}\n\\caption{Accuracy by model}\n\\label{tab:acc}\n1 & 2\n\\end{table}\n")
p2 = c.post("/api/projects/import", files=[("files", ("q.zip", buf.getvalue(), "application/zip"))]).json()["id"]
o = c.get(f"/api/projects/{p2}/outline").json()
assert [(i["kind"], i["title"], i["file"], i["line"]) for i in o["items"]] == [
    ("section", "Intro", "main.tex", 3), ("section", "Results", "sec/results.tex", 1), ("subsection", "Main", "sec/results.tex", 3),
    ("table", "Accuracy by model", "sec/results.tex", 5), ("section", "Thanks", "main.tex", 6)], o["items"]
assert [i.get("words") for i in o["items"] if i["level"]] == [4, 3, 2, 1] and o["words"] == 10, o
assert o["limit"] is None  # imported project: no template, no page limit

f = lambda: c.get(f"/api/projects/{p2}/file", params={"path": "sec/results.tex"}).json()["text"]
v1 = c.get(f"/api/projects/{p2}").json()["version"]
text = f().replace("Six seven eight.", "Six seven eight nine.").replace("Nine ten.", "Ten.")
c.post(f"/api/projects/{p2}/file", json={"path": "sec/results.tex", "text": text})
cmp = c.get(f"/api/projects/{p2}/compare", params={"a": v1}).json()["changes"]
assert [(x["file"], x["old"], x["new"]) for x in cmp] == [("sec/results.tex", "Six seven eight.", "Six seven eight nine."),
                                                          ("sec/results.tex", "Nine ten.", "Ten.")], cmp
d = c.post(f"/api/projects/{p2}/restore-part", json={"version": v1, "key": cmp[1]["key"], "line": cmp[1]["line"]}).json()
assert "Nine ten." in f() and "Six seven eight nine." in f() and "Brought back one part" in d["messages"][-1]["text"]

d = c.post(f"/api/projects/{p2}/comments", json={"path": "main.tex", "line": 4, "anchor": "One two", "text": "Too short?"}).json()
assert d["comments"] == [{**d["comments"][0], "id": 1, "file": "main.tex", "line": 4, "anchor": "One two", "text": "Too short?", "resolved": False}]
assert not os.path.exists(os.path.join(config.RUNS_DIR, p2, "paper", "comments.json"))   # never inside the paper
d = c.post(f"/api/projects/{p2}/comments/update", json={"id": 1, "resolved": True}).json()
assert d["comments"][0]["resolved"] is True
assert c.post(f"/api/projects/{p2}/comments/update", json={"id": 1, "delete": True}).json()["comments"] == []
assert c.post(f"/api/projects/{p2}/comments", json={"path": "main.tex", "text": " "}).status_code == 400

print("ALL GUARD TESTS PASSED")
