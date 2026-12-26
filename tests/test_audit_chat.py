"""Audit of 935b6e5, chat edits: a reply is built, repaired and checked in a copy and written at once or not at all;
stopping, a failed repair or the author's own saves never leave the paper half changed; references are verified or
come from the author. Fake model, fake LaTeX, fake paper databases. Offline.
Run: python tests/test_audit_chat.py"""
import gzip
import os
import sys
import tempfile
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
from fastapi.testclient import TestClient  # noqa: E402

from paperscriptor import config, latex, llm, references, server, workspace  # noqa: E402
from paperscriptor.workspace import agent  # noqa: E402
from paperscriptor.workspace import project as wproject  # noqa: E402

config.RUNS_DIR = tempfile.mkdtemp()
llm.supports_tools = lambda model: False
c = TestClient(server.app)
DOC = "\\documentclass{article}\n\\begin{document}\nText.\n\\bibliography{refs}\n\\end{document}\n"
BIB = ("@article{old2017,\n  title={An Old and Trusted Paper},\n  author={Ada Lovelace and Charles Babbage},\n"
       "  year={2017},\n  journal={Notes}\n}\n")
REPLIES, CALLS, BUILT, LOOKED_UP = [], [], [], []


def fake_stream(self, model, system, user, temperature=0.7, history=(), on_text=None):
    CALLS.append(user)
    reply = REPLIES.pop(0)
    return reply() if callable(reply) else reply


def fake_compile(paper_dir, main="main.tex", timeout=600, search_dirs=()):
    """\\bad is an error; \\nopdf (or no \\documentclass) also gives no PDF."""
    BUILT.append(paper_dir.replace("\\", "/"))
    text = ""
    for root, _, files in os.walk(paper_dir):
        for name in sorted(files):
            if name.endswith(".tex"):
                with open(os.path.join(root, name), encoding="utf-8") as f:
                    text += f.read()
    errors = [{"file": main, "line": 3, "message": "Undefined control sequence \\bad"}] if "\\bad" in text else []
    if "\\nopdf" in text:
        errors.append({"file": None, "line": None, "message": "Emergency stop."})
    stem = os.path.join(paper_dir, os.path.splitext(os.path.basename(main))[0])
    pdf = "\\nopdf" not in text and "\\documentclass" in text
    if pdf:
        with open(stem + ".pdf", "wb") as f:
            f.write(b"%PDF " + text.encode())
        with gzip.open(stem + ".synctex.gz", "wt", encoding="utf-8") as f:
            f.write("SyncTeX Version:1\nInput:1:" + os.path.abspath(os.path.join(paper_dir, main)) + "\nUnit:1\nContent:\n{1\n"
                    "h1,3:4736286,9472573:20000000,655360,0\n}1\n")
    return {"ok": pdf and not errors, "pdf": stem + ".pdf" if pdf else None, "engine": "fake", "errors": errors, "seconds": 0,
            "message": "", "status": ("errors" if errors else "ok") if pdf else "no_pdf"}


def fake_verify(title, year, cfg, st, job):
    LOOKED_UP.append(title)
    if title.startswith("A Real Paper"):
        return {"title": "A Real Paper About Sparse Attention", "year": 2020, "authors": [{"name": "Grace Hopper"}],
                "venue": "ICLR", "abstract": "Real.", "journal": None}, "Semantic Scholar"
    return None, None


llm.LLM.stream_chat = fake_stream
latex.compile_project = fake_compile
references.verify_paper = fake_verify


def project(files=None, engine=True):
    latex.engine = (lambda: "fake") if engine else (lambda: None)
    pid = f"20990108-{uuid.uuid4().int % 1000000:06d}-{uuid.uuid4().hex[:8]}"
    run = os.path.join(config.RUNS_DIR, pid)
    for rel, text in {"main.tex": DOC, "z.tex": "Old z.\n", "refs.bib": BIB, **(files or {})}.items():
        full = os.path.join(run, "paper", *rel.split("/"))
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "wb") as f:
            f.write(text if isinstance(text, bytes) else text.encode())
    workspace.load_state(run, "main.tex")
    for seen in (REPLIES, CALLS, BUILT, LOOKED_UP):
        seen.clear()
    return pid, run


def read(run, rel):
    with open(os.path.join(run, "paper", *rel.split("/")), encoding="utf-8") as f:
        return f.read()


def texts(run):
    return wproject._snapshot(run)


def version_matches_disk(run):
    st = workspace.load_state(run)
    return wproject._read_version(run, st["version"])[0] == texts(run)


def edit(path, search, replace):
    return f"{path}\n<<<<<<< SEARCH\n{search}\n=======\n{replace}\n>>>>>>> REPLACE\n"


def ask(pid, *replies, message="do it"):
    REPLIES[:] = replies
    d = c.post(f"/api/projects/{pid}/chat", json={"message": message, "api_key": "k", "model": "openai/gpt-6-luna"})
    assert d.status_code == 200, d.text
    return d.json()["messages"][-1]


# ---------------------------------------------------------------- 4. stop and roll-back
def test_stop_during_the_repair():
    pid, run = project()
    before = texts(run)

    def stop_now():
        workspace.stop(run)
        raise llm.Cancelled()
    m = ask(pid, edit("main.tex", "Text.", "\\bad"), stop_now)
    assert m["text"].startswith("Stopped. No changes were made.") and "changes" not in m, m
    assert texts(run) == before and version_matches_disk(run)
    assert len(workspace.load_state(run)["versions"]) == 1


def test_stop_while_compiling():
    pid, run = project()
    before = texts(run)
    real = latex.compile_project

    def slow(*a, **k):
        workspace.stop(run)
        return real(*a, **k)
    latex.compile_project = slow
    try:
        m = ask(pid, edit("main.tex", "Text.", "Fine."))
    finally:
        latex.compile_project = real
    assert m["text"].startswith("Stopped") and texts(run) == before and version_matches_disk(run)


def test_save_during_a_failed_repair_is_kept():
    pid, run = project()

    def author_saves():
        assert read(run, "main.tex") == DOC, "the draft must not be in the project yet"
        workspace.save_file(run, "main.tex", DOC.replace("Text.", "The author's newer text."))
        return "I can't fix it."
    m = ask(pid, edit("main.tex", "Text.", "\\bad"), author_saves)
    assert "was undone" in m["text"] and "The author's newer text." in read(run, "main.tex"), m["text"]
    assert version_matches_disk(run)


def test_save_during_a_good_repair_is_kept():
    pid, run = project()

    def author_saves():
        workspace.save_file(run, "main.tex", DOC.replace("Text.", "The author's newer text."))
        return edit("main.tex", "\\bad", "Fixed.")
    m = ask(pid, edit("main.tex", "Text.", "\\bad"), author_saves)
    assert "while the reply was being written" in m["text"] and "version" not in m and "changes" not in m, m
    assert "The author's newer text." in read(run, "main.tex") and version_matches_disk(run)


def test_error_while_writing_rolls_back():
    pid, run = project({"fig.png": b"\x89PNG", "a.tex": "A\n"})
    before, count, real = texts(run), [0], wproject._write

    def write(path, text):
        if path.endswith(".tex"):
            count[0] += 1
            if count[0] == 2:
                raise OSError("disk full")
        real(path, text)
    REPLIES[:] = ["Done.\nMOVE fig.png -> figures/fig.png\n" + edit("a.tex", "A", "B") + edit("z.tex", "Old z.", "New z.")]
    wproject._write = write
    try:
        workspace.chat(run, "do it", "", "", "openai/gpt-6-luna", "k")
        raise AssertionError("no error")
    except OSError:
        pass
    finally:
        wproject._write = real
    assert texts(run) == before and os.path.isfile(os.path.join(run, "paper", "fig.png"))
    assert not os.path.exists(os.path.join(run, "paper", "figures")) and version_matches_disk(run)


def test_the_checked_pdf_is_shown():
    pid, run = project({"fig.tex": "% drawn with TikZ\n", "fig.pdf": b"%PDF figure"})
    m = ask(pid, edit("main.tex", "Text.", "New text."))
    st = workspace.load_state(run)
    assert m["version"] == 2 and st["compile"]["version"] == st["pdf_version"] == 2 and len(BUILT) == 1, (m, BUILT)
    assert "/build/" in BUILT[0], BUILT
    with open(workspace.pdf_path(run), "rb") as f:
        assert b"New text." in f.read()
    assert os.path.isfile(os.path.join(run, "build", f"draft-{os.getpid()}", "paper", "fig.pdf")), "a figure beside its .tex is needed"
    hit = c.get(f"/api/projects/{pid}/synctex/inverse", params={"page": 1, "x": 80, "y": 143})
    assert hit.status_code == 200 and hit.json() == {"path": "main.tex", "line": 3}, hit.text


# ---------------------------------------------------------------- 5. moves and deletions against newer saves
def test_move_and_delete_respect_a_newer_save():
    for line in ("MOVE z.tex -> sec/z.tex", "DELETE z.tex"):
        for engine in (True, False):
            pid, run = project(engine=engine)

            def reply(line=line, run=run):
                workspace.save_file(run, "z.tex", "The author's newer z.\n")
                return f"Done.\n{line}\n" + edit("main.tex", "Text.", "New text.")
            m = ask(pid, reply)
            assert read(run, "z.tex") == "The author's newer z.\n", line
            assert not os.path.exists(os.path.join(run, "paper", "sec")) and read(run, "main.tex") == DOC
            assert "z.tex changed while the reply was being written" in m["text"] and "version" not in m, m["text"]
            assert version_matches_disk(run)


def test_destination_taken_meanwhile():
    pid, run = project({"fig.png": b"one"})

    def reply():
        workspace.upload(run, [("figures/fig.png", b"the author's")])
        workspace.new_file(run, "moved.tex")
        return "Done.\nMOVE fig.png -> figures/fig.png\nMOVE z.tex -> moved.tex\n"
    m = ask(pid, reply)
    with open(os.path.join(run, "paper", "figures", "fig.png"), "rb") as f:
        assert f.read() == b"the author's"
    assert os.path.isfile(os.path.join(run, "paper", "fig.png")) and read(run, "z.tex") == "Old z.\n"
    assert "moved.tex" in m["text"] and "figures/fig.png" in m["text"], m["text"]


def test_case_only_move():
    pid, run = project()
    m = ask(pid, "Renamed.\nMOVE z.tex -> Z.tex\n")
    assert sorted(texts(run)) == ["Z.tex", "main.tex", "refs.bib"] and read(run, "Z.tex") == "Old z.\n", m["text"]
    assert c.post(f"/api/projects/{pid}/undo-change", json={"version": m["version"], "change": 1}).status_code == 200
    assert "z.tex" in texts(run) and "Z.tex" not in texts(run)


# ---------------------------------------------------------------- 7. the repair goes through the same checks
def test_repair_keeps_the_document():
    pid, run = project({"main.tex": DOC.replace("Text.", "Text. \\nopdf")})
    m = ask(pid, edit("main.tex", "Text. \\nopdf", "Better \\bad \\nopdf"),
            "main.tex\n<<<<<<< SEARCH\n=======\nJust plain text.\n>>>>>>> REPLACE\n")
    text = read(run, "main.tex")
    assert "\\documentclass" in text and "\\end{document}" in text and "Better" in text, text
    assert "would have removed" in m["text"] and version_matches_disk(run), m["text"]


def test_repair_citations_are_checked():
    pid, run = project()
    ask(pid, edit("main.tex", "Text.", "\\bad"),
        edit("main.tex", "\\bad", "Shown before \\cite{old2017,fake2021}.")
        + edit("refs.bib", "@article{old2017,", "@article{fake2021,\n  title={Invented Again},\n  author={No One},\n  year={2021}\n}\n"
                                                "@article{old2017,"))
    assert "\\cite{old2017}." in read(run, "main.tex") and "fake2021" not in read(run, "refs.bib"), read(run, "main.tex")


# ---------------------------------------------------------------- 6. references the model writes itself
FAKE = "@article{ghost2023,\n  title={A Fictional Study of Nothing},\n  author={Jane Nobody},\n  year={2023}\n}\n"


def test_invented_entry_is_removed():
    for entry in (edit("refs.bib", "@article{old2017,", FAKE + "@article{old2017,"),
                  f"references.bib\n<<<<<<< SEARCH\n=======\n{FAKE}>>>>>>> REPLACE\n"):
        pid, run = project(engine=False)
        m = ask(pid, "Cited it.\n" + entry + edit("main.tex", "Text.", "Text \\cite{old2017,ghost2023}."), message="cite it in refs.bib")
        everything = "".join(texts(run).values())
        assert "ghost2023" not in everything and "Fictional" not in everything, everything
        assert "\\cite{old2017}" in read(run, "main.tex") and read(run, "refs.bib") == BIB
        assert LOOKED_UP == ["A Fictional Study of Nothing"]          # looked up once, before it is thrown away
        assert "Removed 1 reference" in m["text"] and "ghost2023" in m["text"], m["text"]


def test_real_paper_written_by_hand_gets_its_record():
    pid, run = project(engine=False)
    wrong = "@article{hop,\n  title={A Real Paper About Sparse Attention},\n  author={Wrong Name},\n  year={1999}\n}\n"
    m = ask(pid, edit("refs.bib", "@article{old2017,", wrong + "@article{old2017,") +
            edit("main.tex", "Text.", "Text \\citep[see][p. 2]{hop}."), message="cite it in refs.bib")
    bib = read(run, "refs.bib")
    assert "Grace Hopper" in bib and "Wrong Name" not in bib and "1999" not in bib, bib
    key = next(k for k, _ in sys.modules["paperscriptor.workspace.chat"]._bib_entries({"refs.bib": bib}) if k.startswith("Hopper"))
    assert f"\\citep[see][p. 2]{{{key}}}" in read(run, "main.tex"), read(run, "main.tex")
    assert "Added 1 verified reference" in m["text"], m["text"]


def test_pasted_reference_is_kept():
    pid, run = project(engine=False)
    ask(pid, edit("refs.bib", "@article{old2017,", FAKE + "@article{old2017,") + edit("main.tex", "Text.", "\\cite{ghost2023}"),
        message="Add this to refs.bib: Nobody, J. (2023). A fictional study of nothing. Journal of Voids.")
    assert "ghost2023" in read(run, "refs.bib") and "\\cite{ghost2023}" in read(run, "main.tex")
    assert not LOOKED_UP
    pid, run = project(engine=False)     # only the title: the authors and the year would be the model's own
    ask(pid, edit("refs.bib", "@article{old2017,", FAKE + "@article{old2017,"), message="Add A Fictional Study of Nothing to refs.bib")
    assert "ghost2023" not in read(run, "refs.bib") and LOOKED_UP


def test_changed_details_need_a_source():
    pid, run = project(engine=False)
    m = ask(pid, edit("refs.bib", "  year={2017},", "  year={2019},\n  pages={11--22},"), message="complete refs.bib")
    assert read(run, "refs.bib") == BIB and "old2017" in m["text"], read(run, "refs.bib")
    ask(pid, edit("refs.bib", "  year={2017},", "  year={2019},"), message="in refs.bib the year should be 2019")
    assert "2019" in read(run, "refs.bib")                                # the author said so
    ask(pid, edit("refs.bib", "author={Ada Lovelace and Charles Babbage}", "author={Lovelace, A. and {\\'B}abbage, Charles}"),
        message="use last names first in refs.bib")
    assert "Lovelace, A." in read(run, "refs.bib")                        # the same people, written differently


def test_inline_bibitems():
    items = ("\\begin{thebibliography}{9}\n\\bibitem{mine} J. Doe. A paper the author listed. 2015.\n\\end{thebibliography}\n")
    pid, run = project({"main.tex": DOC.replace("\\bibliography{refs}\n", items)}, engine=False)
    fake = "\\bibitem{ghost} J. Nobody. A fictional study of nothing. Void Press, 2023.\n"
    copied = "\\bibitem{old2017} A. Lovelace and C. Babbage. An old and trusted paper. Notes, 2017.\n"
    m = ask(pid, edit("main.tex", "\\end{thebibliography}", fake + copied + "\\end{thebibliography}") +
            edit("main.tex", "Text.", "\\cite{mine,ghost,old2017}"), message="extend the reference list")
    text = read(run, "main.tex")
    assert "\\cite{mine,old2017}" in text and "fictional" not in text and "trusted paper" in text, text
    assert "\\bibitem{mine}" in text and "\\end{thebibliography}" in text and "ghost" in m["text"], m["text"]


def test_bib_entry_for_an_inline_reference():
    """An entry for a key the paper lists as a \\bibitem has to be that reference."""
    items = ("\\begin{thebibliography}{9}\n\\bibitem{smith} J. Smith. Growing decision trees slowly. Machine Notes, 2019.\n"
             "\\bibitem{doe} J. Doe. A paper the author listed. 2015.\n\\end{thebibliography}\n")
    start = {"main.tex": DOC.replace("\\bibliography{refs}\n", items)}
    good = "@article{smith,\n  title={Growing Decision Trees Slowly},\n  author={Smith, J.},\n  year={2019}\n}\n"
    pid, run = project(start, engine=False)
    ask(pid, edit("new.bib", "", good), message="move the reference list to new.bib")
    assert read(run, "new.bib") == good
    for title, author, year in (("Invented Quantum Results", "Nobody, Q.", 2024), ("A Paper the Author Listed", "Doe, J.", 2015),
                                ("Growing Decision Trees Slowly", "Nobody, Q.", 2019),
                                ("A Real Paper About Sparse Attention", "Hopper, Grace", 2020)):
        pid, run = project(start, engine=False)
        wrong = f"@article{{smith,\n  title={{{title}}},\n  author={{{author}}},\n  year={{{year}}}\n}}\n"
        m = ask(pid, edit("new.bib", "", wrong) + edit("main.tex", "Text.", "Text \\cite{smith}."),
                message="move the reference list to new.bib")
        assert title not in "".join(t for p, t in texts(run).items() if p != "main.tex") and "smith" in m["text"], (title, m)
        assert "\\cite{smith}" in read(run, "main.tex") and not LOOKED_UP, title   # never another paper under this key
    pid, run = project(start, engine=False)
    fixed = good.replace("2019", "2020")
    ask(pid, edit("new.bib", "", fixed), message="move the reference list to new.bib; Smith's year is 2020")
    assert read(run, "new.bib") == fixed                                  # the author said so


# ---------------------------------------------------------------- a file another program holds for a moment
def test_a_short_lock_on_a_file_is_waited_for():
    real_replace, real_remove = os.replace, os.remove
    for blocked in ("state.json", "z.tex", "journal.json", "removing journal.json"):
        pid, run = project(engine=False)
        hits = []

        def busy(path, what):
            if what == blocked and len(hits) < 2:
                hits.append(path)
                raise PermissionError(13, "Access is denied", path)

        def replace(a, b, *rest, **kw):
            busy(b, os.path.basename(b))
            return real_replace(a, b, *rest, **kw)

        def remove(p, *rest, **kw):
            busy(p, "removing " + os.path.basename(p))
            return real_remove(p, *rest, **kw)
        os.replace, os.remove = replace, remove
        try:
            m = ask(pid, "Done.\n\n" + edit("z.tex", "Old z.", "New z."))
        finally:
            os.replace, os.remove = real_replace, real_remove
        assert len(hits) == 2, (blocked, hits)
        assert m["text"].startswith("Done.") and read(run, "z.tex") == "New z.\n" and version_matches_disk(run), (blocked, m)


def test_tools_check_references_too():
    pid, run = project(engine=False)
    st = workspace.load_state(run)
    ws = agent.Workspace(run, st, texts(run), None, llm.Job("t", run))
    said = ws.call("append_to_file", {"path": "refs.bib", "content": FAKE})
    assert "find_papers" in said and "ghost2023" in said and "ghost2023" not in ws.files["refs.bib"], said
    said = ws.call("find_papers", {"titles": "A Real Paper About Sparse Attention (2020)"})
    assert "Hopper2020" in said and "Grace Hopper" in ws.files["refs.bib"]
    said = ws.call("edit_file", {"path": "refs.bib", "old_text": "Grace Hopper", "new_text": "Jane Nobody"})
    assert "put back" in said and "Grace Hopper" in ws.files["refs.bib"], said
    # through the chat, whatever the tools let pass
    real_supports, real_run = llm.supports_tools, agent.run

    def fake_run(client, model, history, prompt, ws):
        ws.files["refs.bib"] += FAKE
        ws.files["main.tex"] = DOC.replace("Text.", "\\cite{ghost2023}")
        return "Cited."
    llm.supports_tools, agent.run = (lambda model: True), fake_run
    try:
        ask(pid)
    finally:
        llm.supports_tools, agent.run = real_supports, real_run
    assert "ghost2023" not in "".join(texts(run).values())


failed = []
for name, test in list(globals().items()):
    if name.startswith("test_"):
        try:
            test()
        except Exception as e:   # noqa: BLE001 (every test runs, so one failure doesn't hide the next)
            failed.append(name)
            print(f"FAIL {name}: {type(e).__name__}: {str(e)[:400]}")
assert not failed, failed
print("ALL AUDIT CHAT TESTS PASSED")
