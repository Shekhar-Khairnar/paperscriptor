"""M1 evidence store: parsing, mappings, immutable snapshots, logical keys, diffs, excerpts, migrations, and the
three ways results reach a project (web app, CLI file, CLI folder). Offline: no model or network calls.
Run: python tests/test_evidence.py"""
import hashlib
import io
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import time
import zipfile
from contextlib import redirect_stderr, redirect_stdout

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.pop("PAPERSCRIPTOR_NETWORK", None)
from fastapi.testclient import TestClient  # noqa: E402
from paperscriptor import cli, config, evidence, latex, pipeline, server, workspace  # noqa: E402
from paperscriptor.evidence import capture, schema  # noqa: E402
from paperscriptor.evidence.ingestion import parse, parse_number  # noqa: E402
from paperscriptor.evidence.mapping import INAPPLICABLE, UNKNOWN, Mapping, guess_mapping, logical_key  # noqa: E402

config.RUNS_DIR = tempfile.mkdtemp()
latex.engine = lambda: None
FIX = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "evidence_demo")


def fixture(name, mode="rb"):
    with open(os.path.join(FIX, name), mode) as f:
        return f.read()


CSV = fixture("results.csv")
MAPPING = json.loads(fixture("mapping.json", "r"))
LONG = Mapping.from_json(MAPPING)


def values(obs):
    """{logical key without the source: (value, unit)}: what must match between import paths."""
    return {o["logical_key"].split("|", 1)[1]: (o["decimal_value"], o["unit"]) for o in obs}


# ---------------------------------------------------------------- 1. numbers keep their exact form
assert parse_number("0.820") == ("0.820", "", None)
assert parse_number("82.0%") == ("82.0", "percent", None)
assert parse_number("−0.420")[0] == "-0.420"          # Unicode minus
assert parse_number("+1.5")[0] == "1.5"
assert parse_number("1.2e-3")[0] == "0.0012"
assert parse_number("3E+2")[0] == "300"
assert parse_number("12,345.6")[0] == "12345.6"
assert parse_number("") == (None, "", None)           # empty = unknown, never zero
for bad in ("NaN", "inf", "-Infinity"):
    assert "finite" in parse_number(bad)[2], bad
assert "not a number" in parse_number("n/a")[2]

# ---------------------------------------------------------------- 2. CSV and TSV parsing
r = parse(CSV, "csv", LONG)
assert not r.errors and r.n_records == 7 and len(r.observations) == 7, r.errors
f1 = [o for o in r.observations if o["metric"] == "f1" and o["dims"]["model"] == "fusion" and o["dims"]["split"] == "test"]
assert len(f1) == 1 and f1[0]["decimal_value"] == "0.820" and f1[0]["raw_value"] == "0.820"
assert f1[0]["record"] == 2 and f1[0]["column"] == "value" and f1[0]["line_start"] == 3, f1[0]
assert f1[0]["dims"] == {"study": "demo", "dataset": "toy", "split": "test", "aggregation": "pooled",
                         "model": "fusion", "metric": "f1"}
rho = [o for o in r.observations if o["metric"] == "rho"][0]
assert rho["decimal_value"] == "-0.420" and rho["unit"] == "coefficient"

# BOM, quoted comma, multiline field, scientific notation, percentages
tricky = ('\ufeffdataset,model,note,F1,recall\n'
          'toy,"fusion, large","line one\nline two",8.2e-1,91%\n'
          'toy,baseline,plain,0.780,\n').encode("utf-8")
head = parse(tricky, "csv", None)
m, notes = guess_mapping(head.headers, head.sample_rows)
assert m.layout == "wide" and m.metrics == {"f1": "F1", "recall": "recall"}, m
assert m.columns == {"dataset": "dataset", "model": "model"} and m.extra_dimensions == {"note": "note"}, m
assert any("split" in n for n in notes) and m.missing_core() == ["split", "aggregation"]
r = parse(tricky, "csv", m)
assert not r.errors, r.errors
fusion = {o["metric"]: o for o in r.observations if o["dims"]["model"] == "fusion, large"}
assert fusion["f1"]["decimal_value"] == "0.82" and fusion["f1"]["raw_value"] == "8.2e-1"
assert fusion["recall"]["decimal_value"] == "91" and fusion["recall"]["unit"] == "percent"
assert fusion["f1"]["line_start"] == 2 and fusion["f1"]["line_end"] == 3     # the multiline record spans two lines
assert fusion["f1"]["dims"]["note"] == "line one\nline two"
empty = [o for o in r.observations if o["dims"]["model"] == "baseline" and o["metric"] == "recall"][0]
assert empty["decimal_value"] is None and empty["record"] == 2                # unknown, not 0

# duplicate headers stop the import; malformed and non-finite rows are reported with their place
r = parse(b"model,F1,f1\na,0.1,0.2\n", "csv", None)
assert r.errors and "Duplicate column" in r.errors[0]["message"] and not r.observations
bad = b"model,F1\na,0.5\nb,NaN\nc,0.7,extra\nd,abc\ne,0.9\n"
wide = Mapping(layout="wide", columns={"model": "model"}, metrics={"f1": "F1"})
r = parse(bad, "csv", wide)
assert [o["dims"]["model"] for o in r.observations] == ["a", "e"], r.observations
lines = sorted(e.get("line") for e in r.errors)
assert lines == [3, 4, 5], r.errors
assert any("finite" in e["message"] for e in r.errors) and any("cells" in e["message"] for e in r.errors)
# TSV, and a .csv that is really tab-separated
tsv = b"model\tF1\na\t0.5\n"
assert parse(tsv, "tsv", wide).observations[0]["decimal_value"] == "0.5"
r = parse(tsv, "csv", wide)
assert r.format == "tsv" and len(r.observations) == 1
# a cut-off file never counts as complete: its last row is dropped and reported
r = parse(CSV[:-12], "csv", LONG, complete=False)
assert not r.complete and len(r.observations) == 6 and "cut off" in r.errors[-1]["message"], r.errors

# ---------------------------------------------------------------- 3. JSON records with explicit field paths
doc = b'{"runs": [{"cfg": {"model": "fusion", "split": "test"}, "metrics": {"f1": 0.820, "mae": 2.7330}},' \
      b' {"cfg": {"model": "baseline", "split": "test"}, "metrics": {"f1": 0.780}}]}'
jm = Mapping(layout="wide", records="/runs", columns={"model": "cfg/model", "split": "cfg/split"},
             metrics={"f1": "metrics/f1", "mae": "metrics/mae"}, constants={"dataset": "toy", "aggregation": "pooled"})
r = parse(doc, "json", jm)
assert len(r.observations) == 4 and not r.errors, r.errors
o = [x for x in r.observations if x["metric"] == "mae"][0]
assert o["decimal_value"] == "2.7330" and o["pointer"] == "/runs/0/metrics/mae", o   # precision kept
assert o["dims"]["dataset"] == "toy" and o["dims"]["aggregation"] == "pooled"
missing = [x for x in r.observations if x["metric"] == "mae" and x["dims"]["model"] == "baseline"]
assert missing[0]["decimal_value"] is None and missing[0]["pointer"] == "/runs/1/metrics/mae"   # missing = unknown
assert "finite" in parse(b'[{"model": "a", "F1": NaN}]', "json", wide).errors[0]["message"]
assert "Duplicate field" in parse(b'[{"model": "a", "F1": 1, "F1": 2}]', "json", wide).errors[0]["message"]
assert "array of records" in parse(b'{"x": 1}', "json", wide).errors[0]["message"]

# ---------------------------------------------------------------- 4. mappings and logical keys
g, _ = guess_mapping(parse(CSV, "csv", None).headers)
assert g.to_json() == Mapping.from_json(MAPPING).to_json(), g.to_json()        # the fixture's headers are recognised
assert g.version() == LONG.version()
m2 = Mapping(layout="wide", columns={"model": "model"}, metrics={"f1": "F1"}, constants={"dataset": "toy"},
             inapplicable=["seed"])
o = parse(b"model,F1\na,0.5\n,0.6\n", "csv", m2).observations
assert o[0]["dims"]["seed"] == INAPPLICABLE and o[0]["dims"]["dataset"] == "toy"
assert o[1]["dims"]["model"] == UNKNOWN                                       # mapped but empty
assert "split" not in o[0]["dims"]                                            # absent: not mapped at all
assert logical_key("s", {"a": UNKNOWN}) != logical_key("s", {"a": INAPPLICABLE}) != logical_key("s", {})
for bad_map, words in (({"layout": "long", "columns": {"metric": "m"}}, "value column"),
                       ({"layout": "wide", "columns": {}}, "metric column"),
                       ({"layout": "long", "columns": {"value": "v", "metric": "m", "seed": "s"},
                         "inapplicable": ["seed"]}, "both mapped"),
                       ({"layout": "long", "columns": {"value": "v", "metric": "m", "colour": "c"}}, "Unknown role")):
    try:
        Mapping.from_json(bad_map)
        raise AssertionError(f"accepted {bad_map}")
    except ValueError as e:
        assert words in str(e), e

# ---------------------------------------------------------------- 5. the store: snapshots, reorder, refresh, duplicates
proj_a, proj_b = tempfile.mkdtemp(), tempfile.mkdtemp()
st = evidence.open_store(proj_a)
s1 = st.import_table("results.csv", CSV, MAPPING, origin="test", confirm=True)
assert not s1["reused"] and s1["hash_basis"] == "raw_bytes" and s1["n_records"] == 7 and s1["complete"] == 1
assert s1["source"]["mapping_confirmed"] == 1
assert st.import_table("results.csv", CSV, MAPPING)["id"] == s1["id"]          # idempotent
assert st.import_table("results.csv", CSV, MAPPING)["reused"]
with sqlite3.connect(st.path) as con:
    assert con.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0] == 1
    assert con.execute("SELECT COUNT(*) FROM observations").fetchone()[0] == 7
s_text = st.import_table("results.csv", CSV.decode("utf-8"), MAPPING)          # the web app sends decoded text
assert s_text["id"] != s1["id"] and s_text["hash_basis"] == "decoded_utf8_text"
assert values(st.observations(snapshot_id=s_text["id"])) == values(st.observations(snapshot_id=s1["id"]))
# reordered rows: a new snapshot (other bytes), the same results
s2 = st.import_table("results.csv", fixture("results_reordered.csv"), MAPPING)
d = st.diff(s1["id"], s2["id"])
assert len(d["unchanged"]) == 7 and not any(d[k] for k in d if k != "unchanged"), {k: len(v) for k, v in d.items()}
# refreshed results: exactly one change, found by identity
s3 = st.import_table("results.csv", fixture("results_refreshed.csv"), MAPPING)
d = st.diff(s1["id"], s3["id"])
assert len(d["changed"]) == 1 and len(d["unchanged"]) == 6, {k: len(v) for k, v in d.items()}
ch = d["changed"][0]
assert ch["dims"]["model"] == "fusion" and ch["dims"]["split"] == "test" and ch["dims"]["metric"] == "f1"
assert (ch["old"][0]["decimal_value"], ch["new"][0]["decimal_value"]) == ("0.820", "0.760")
assert st.get_source("results.csv")["active_snapshot_id"] == s3["id"]          # the newest import is active
assert len(st.observations()) == 7                                             # only the active snapshot by default
assert len(st.observations(active_only=False)) == 7 * 4
# the source file is kept as received and never changed
kept = os.path.join(st.dir, st.snapshot(s1["id"])["content_path"])
assert open(kept, "rb").read() == CSV and "evidence" in kept and os.sep + "paper" + os.sep not in kept
# unit change, added and removed results
moved = CSV.replace(b"2.733,points", b"2.733,percent").replace(b"demo,toy,train,protocol,fusion,folds,5,count\n", b"")
moved += b"demo,toy,test,pooled,fusion,precision,0.700,fraction\n"
s4 = st.import_table("results.csv", moved, MAPPING)
d = st.diff(s1["id"], s4["id"])
assert [len(d[k]) for k in ("changed", "unit_changed", "added", "removed", "duplicate")] == [0, 1, 1, 1, 0], d
# two rows with the same identity: both kept, nothing picked
dup = CSV + b"demo,toy,test,pooled,fusion,f1,0.830,fraction\n"
s5 = st.import_table("results.csv", dup, MAPPING)
key = [o["logical_key"] for o in st.observations() if o["metric"] == "f1" and o["dims"]["model"] == "fusion"
       and o["dims"]["split"] == "test"][0]
res = st.resolve(key)
assert res["status"] == "ambiguous" and sorted(o["decimal_value"] for o in res["observations"]) == ["0.820", "0.830"]
assert len(st.diff(s1["id"], s5["id"])["duplicate"]) == 1
st.import_table("results.csv", CSV, MAPPING)                                    # back to the first content
assert st.get_source("results.csv")["active_snapshot_id"] == s1["id"]
assert st.resolve(key)["status"] == "unique"
assert st.resolve("nothing|here")["status"] == "missing"
# a different mapping of the same bytes is a different snapshot
other = dict(MAPPING, extra_dimensions={})
s6 = st.import_table("results.csv", CSV, other)
assert s6["id"] != s1["id"] and s6["mapping_version"] != s1["mapping_version"]
st.import_table("results.csv", CSV, MAPPING)

# project isolation: the same file in another project has its own ids and sees nothing of the first
other_store = evidence.open_store(proj_b)
b1 = other_store.import_table("results.csv", CSV, MAPPING)
assert b1["source_id"] != s1["source_id"] and b1["id"] != s1["id"]
assert all(o["project_id"] == os.path.basename(proj_b) for o in other_store.observations(active_only=False))
assert len(other_store.list_sources()) == 1 and len(other_store.observations(active_only=False)) == 7
for call in (lambda: other_store.snapshot(s1["id"]), lambda: other_store.get_source(s1["source_id"])):
    try:
        call()
        raise AssertionError("another project's record was visible")
    except evidence.EvidenceError as e:
        assert e.code == 404

# restart: a fresh store object on the same folder sees the same data; rebuild gives the same values
before = values(st.observations())
st2 = evidence.open_store(proj_a)
assert values(st2.observations()) == before
n = st2.rebuild()
assert n == len(st2.observations(active_only=False)) and values(st2.observations()) == before

# a guessed mapping is saved per source and reused; set_mapping re-parses the kept content
g1 = st.import_table("guess.csv", b"model,F1\na,0.5\n")
assert g1["source"]["mapping_confirmed"] == 0
again = st.preview("guess.csv", b"model,F1\na,0.6\n")
assert again["mapping"]["metrics"] == {"f1": "F1"} and again["observations"][0]["decimal_value"] == "0.6"
g2 = st.set_mapping("guess.csv", {"layout": "wide", "columns": {"model": "model"}, "metrics": {"f1": "F1"},
                                  "constants": {"dataset": "toy", "split": "test", "aggregation": "pooled"}})
assert g2["source"]["mapping_confirmed"] == 1 and st.preview("guess.csv", b"model,F1\na,0.5\n")["mapping_confirmed"]
assert st.observations(source="guess.csv")[0]["dims"]["split"] == "test"
try:
    st.preview("notes.pdf", b"%PDF")
    raise AssertionError("pdf accepted as a table")
except evidence.EvidenceError:
    pass

# ---------------------------------------------------------------- 6. notes: textual evidence and exact excerpts
t = st.import_text("notes.md", "Setup\r\nWe used five folds and the toy dataset.\r\n")
assert t["format"] == "text" and t["n_records"] == 0
text = st.content(t["id"]).replace("\r\n", "\n")
start = text.index("five folds")
ex = st.add_excerpt("notes.md", start, start + 10, "five folds", "protocol")
assert ex["status"] == "review" and ex["text"] == "five folds"                  # always needs the author's review
assert st.add_excerpt("notes.md", start, start + 10, "five folds")["id"] == ex["id"]
for s_, e_, tx in ((start, start + 10, "ten folds"), (start + 1, start + 11, "five folds"), (-1, 3, "x"), (5, 999, "y")):
    try:
        st.add_excerpt("notes.md", s_, e_, tx)
        raise AssertionError("inexact excerpt accepted")
    except evidence.EvidenceError as e:
        assert "doesn't match" in str(e)
try:
    st.import_table("notes.md", b"a,b\n")
    raise AssertionError("format mix accepted")
except evidence.EvidenceError:
    pass
assert len(st.excerpts()) == 1

# ---------------------------------------------------------------- 7. schema version, migration backup, newer database
dbdir = tempfile.mkdtemp()
path = os.path.join(dbdir, "e.sqlite")
schema.migrate(path).close()
with sqlite3.connect(path) as con:
    assert con.execute("PRAGMA user_version").fetchone()[0] == schema.SCHEMA_VERSION
    con.execute("INSERT INTO sources (id, project_id, display_name, kind, created) VALUES ('x','p','n','table',0)")
v2 = dict(schema.MIGRATIONS)
v2[2] = "ALTER TABLE sources ADD COLUMN note TEXT DEFAULT ''; -- a comment; with a semicolon\nCREATE TABLE t2 (a TEXT);"
schema.migrate(path, v2).close()
backups = [f for f in os.listdir(dbdir) if ".bak-v1-" in f]
assert len(backups) == 1, os.listdir(dbdir)
with sqlite3.connect(os.path.join(dbdir, backups[0])) as con:
    assert con.execute("SELECT COUNT(*) FROM sources").fetchone()[0] == 1          # the backup holds the data
with sqlite3.connect(path) as con:
    assert con.execute("PRAGMA user_version").fetchone()[0] == 2
    assert con.execute("SELECT note FROM sources").fetchone()[0] == ""
try:
    schema.migrate(path).close()                                                    # this version only knows v1
    raise AssertionError("newer database opened")
except schema.SchemaError as e:
    assert "newer" in str(e)
# statements on one line are split; a ';' in a string or a comment doesn't end one
assert schema._statements("CREATE TABLE a (x TEXT); INSERT INTO a VALUES ('p;q'); -- c; d\nSELECT 1;") == [
    "CREATE TABLE a (x TEXT);", "INSERT INTO a VALUES ('p;q');", "-- c; d\nSELECT 1;"]
# a failing migration leaves the database as it was
bad = dict(v2)
bad[3] = "CREATE TABLE t3 (a TEXT); THIS IS NOT SQL;"
try:
    schema.migrate(path, bad).close()
    raise AssertionError("bad migration accepted")
except sqlite3.Error:
    pass
with sqlite3.connect(path) as con:
    assert con.execute("PRAGMA user_version").fetchone()[0] == 2
    assert not con.execute("SELECT name FROM sqlite_master WHERE name='t3'").fetchone()

# ---------------------------------------------------------------- 8. three import paths give the same results
c = TestClient(server.app)


def tiny_run(job, cfg):  # the pipeline's logic has its own tests; here only the run folder matters
    paper = os.path.join(job.run_dir, "paper")
    with open(os.path.join(paper, "main.tex"), "w", encoding="utf-8") as f:
        f.write("\\documentclass{article}\n\\begin{document}\nTest F1 was 0.820.\n\\end{document}\n")
    with open(os.path.join(paper, "references.bib"), "w", encoding="utf-8") as f:
        f.write("")
    job.status = "done"


real_run = pipeline.run_pipeline
pipeline.run_pipeline = tiny_run
LOCAL = {"writer_model": "ollama/qwen3:8b", "use_literature": "false", "api_key": ""}

ext = c.post("/api/extract", files={"file": ("results.csv", CSV, "text/csv")}).json()
assert ext["truncated"] is False and len(ext["sha256"]) == 64 and ext["text"].startswith("study,"), ext
notes_md = "We used five folds.\n"
MAT = {"idea": "A fusion model.", "experimental_log": "",
       "documents": [{"name": "results.csv", "role": "results", "text": ext["text"], "truncated": ext["truncated"]},
                     {"name": "notes.md", "role": "idea", "text": notes_md}]}


def web_run(mat):
    r = c.post("/api/jobs", data=LOCAL, files=[("materials", ("m.json", json.dumps(mat), "application/json"))])
    assert r.status_code == 200, r.text
    jid = r.json()["id"]
    for _ in range(200):
        st_ = c.get(f"/api/jobs/{jid}").json()
        if st_["status"] != "running":
            break
        time.sleep(0.02)
    assert st_["status"] == "done", st_
    return st_


web = web_run(MAT)
web_dir = web["run_dir"]
assert any("Evidence kept: 1 results table(s) (results.csv: 7 rows); 1 document(s)" in x for x in web["logs"]), \
    web["logs"]
web_store = evidence.open_store(web_dir)
web_src = {s["display_name"]: s for s in web_store.list_sources()}
assert set(web_src) == {"results.csv", "notes.md"}
assert web_src["results.csv"]["active"]["hash_basis"] == "decoded_utf8_text" and web_src["results.csv"]["active"]["complete"]
assert web_src["results.csv"]["mapping_confirmed"] == 0 and web_src["notes.md"]["kind"] == "text"
assert web_src["results.csv"]["active"]["origin"] == "web"
web_values = values(web_store.observations(source="results.csv"))
assert len(web_values) == 7 and web_values == values(st.observations(source="results.csv"))

# CLI: --log FILE and a folder
tmp = tempfile.mkdtemp()
csv_path = os.path.join(tmp, "results.csv")
open(csv_path, "wb").write(CSV)
folder = os.path.join(tmp, "study")
os.makedirs(folder)
shutil.copy(csv_path, folder)
open(os.path.join(folder, "notes.md"), "w", encoding="utf-8").write(notes_md)
cli_dirs = []
for argv in (["write", "--idea", os.path.join(folder, "notes.md"), "--log", csv_path, "--no-literature",
              "--writer", "ollama/qwen3:8b"],
             ["write", folder, "--no-literature", "--writer", "ollama/qwen3:8b"]):
    out = io.StringIO()
    with redirect_stdout(out):
        code = cli.main(argv)
    assert code == 0, out.getvalue()
    assert "Evidence kept: 1 results table(s)" in out.getvalue(), out.getvalue()
    cli_dirs.append(out.getvalue().split("Folder:")[1].split("\n")[0].strip())
for run_dir, origin in zip(cli_dirs, ("cli-file", "cli-folder")):
    s = evidence.open_store(run_dir)
    src = {x["display_name"]: x for x in s.list_sources()}
    assert set(src) == {"results.csv", "notes.md"}, src
    a = src["results.csv"]["active"]
    assert a["hash_basis"] == "raw_bytes" and a["origin"] == origin and a["complete"], a
    assert a["sha256"] == hashlib.sha256(CSV).hexdigest() == ext["sha256"]
    assert values(s.observations(source="results.csv")) == web_values
    obs = s.observations(source="results.csv")
    assert all(o["record"] and o["column_name"] == "value" and o["line_start"] for o in obs)   # inspectable places

# a cut-off web document is never complete
cut = dict(MAT, documents=[{"name": "results.csv", "role": "results", "text": ext["text"][:-12], "truncated": True}])
cut_run = web_run(cut)
cs = evidence.open_store(cut_run["run_dir"])
a = cs.list_sources()[0]["active"]
assert a["complete"] == 0 and any("cut off" in e["message"] for e in a["errors"]), a
assert any("not marked complete" in x for x in cut_run["logs"])
# runs without results files work as before (only text evidence)
plain = web_run({"idea": "x", "experimental_log": "y", "documents": []})
assert not any("Evidence kept" in x for x in plain["logs"])

# capture never stops a run, and reports what it could not keep
res = capture.capture_inputs(tempfile.mkdtemp(), {"documents": [{"name": "r.csv", "text": "model,F1\nf1\n"}],
                                                  "source_files": [{"name": "scan.pdf", "data": b"%PDF-1.4"}]})
assert len(res["tables"]) == 1 and not res["texts"] and not res["errors"], res

# ---------------------------------------------------------------- 9. evidence never reaches the LaTeX zip
pid = os.path.basename(web_dir)
z = zipfile.ZipFile(io.BytesIO(open(workspace.build_zip(web_dir), "rb").read()))
names = z.namelist()
assert "main.tex" in names and not any("evidence" in n or n.endswith((".sqlite", ".csv")) for n in names), names
assert not any(n.startswith(("inputs", "workspace")) for n in names), names

# ---------------------------------------------------------------- 10. the web API
base = f"/api/projects/{pid}/evidence"
lst = c.get(base).json()
assert {s["display_name"] for s in lst["sources"]} == {"results.csv", "notes.md"}
pv = c.post(f"{base}/preview", files={"file": ("results.csv", fixture("results_refreshed.csv"))}).json()
assert pv["mapping"] == LONG.to_json() and pv["n_observations"] == 7 and not pv["missing_dimensions"], pv
r = c.post(f"{base}/import", files={"file": ("results.csv", fixture("results_refreshed.csv"))},
           data={"mapping": json.dumps(MAPPING), "confirm": "true"}).json()
assert r["snapshot"]["origin"] == "web" and r["snapshot"]["source"]["mapping_confirmed"] == 1
assert len(r["diff"]["changed"]) == 1 and len(r["diff"]["unchanged"]) == 6
again = c.post(f"{base}/import", files={"file": ("results.csv", fixture("results_refreshed.csv"))},
               data={"mapping": json.dumps(MAPPING)}).json()
assert again["snapshot"]["reused"] and again["diff"] is None
obs = c.get(f"{base}/observations", params={"source": "results.csv"}).json()["observations"]
assert {o["decimal_value"] for o in obs if o["metric"] == "f1" and o["dims"]["split"] == "test"
        and o["dims"]["model"] == "fusion"} == {"0.760"}
old_id = r["diff"]["changed"][0]["old"][0]["snapshot_id"]
dd = c.get(f"{base}/diff", params={"old": old_id, "new": r["snapshot"]["id"]}).json()
assert len(dd["changed"]) == 1
assert c.get(f"{base}/diff", params={"old": "snap_nope", "new": r["snapshot"]["id"]}).status_code == 404
assert c.get(f"{base}/observations", params={"source": "nope.csv"}).status_code == 404
assert c.post(f"{base}/import", files={"file": ("results.csv", CSV)}, data={"mapping": "{"}).status_code == 400
assert c.post(f"{base}/import", files={"file": ("results.csv", CSV)},
              data={"mapping": json.dumps({"layout": "long", "columns": {}})}).status_code == 400
assert c.post(f"{base}/import", files={"file": ("paper.pdf", b"%PDF")}).status_code == 400
k = notes_md.index("five")
ok = c.post(f"{base}/excerpts", json={"source": "notes.md", "start": k, "end": k + 10, "text": "five folds"})
assert ok.status_code == 200 and ok.json()["status"] == "review", ok.text
assert c.post(f"{base}/excerpts", json={"source": "notes.md", "start": k, "end": k + 10, "text": "ten folds"}
              ).status_code == 400
# the column editor: preview a file already in the project with other columns (nothing saved), then save them
spv = c.post(f"{base}/sources/results.csv/preview", json={}).json()       # the saved mapping
assert spv["mapping"] == Mapping.from_json(MAPPING).to_json() and spv["n_observations"] == 7 and spv["headers"]
narrow = dict(MAPPING, columns={k: v for k, v in MAPPING["columns"].items() if k != "split"}, constants={"split": "test"})
spv = c.post(f"{base}/sources/results.csv/preview", json={"mapping": narrow}).json()
assert spv["n_observations"] == 7 and not spv["missing_dimensions"] and spv["mapping_confirmed"] is False
assert {o["dims"]["split"] for o in spv["observations"]} == {"test"}
gap = dict(MAPPING, columns={k: v for k, v in MAPPING["columns"].items() if k != "split"})
assert c.post(f"{base}/sources/results.csv/preview", json={"mapping": gap}).json()["missing_dimensions"] == ["split"]
bad = c.post(f"{base}/sources/results.csv/preview", json={"mapping": {"layout": "long", "columns": {}}})
assert bad.status_code == 400 and "value column" in bad.json()["detail"]
assert c.post(f"{base}/sources/nope.csv/preview", json={}).status_code == 404
assert c.post(f"{base}/sources/notes.md/preview", json={}).status_code == 400              # notes aren't a table
assert len(c.get(f"{base}/observations", params={"source": "results.csv"}).json()["observations"]) == 7
mp = c.post(f"{base}/mapping", json={"source": "results.csv", "mapping": dict(MAPPING, extra_dimensions={})}).json()
assert mp["snapshot"]["source"]["mapping_confirmed"] == 1 and mp["snapshot"]["mapping_version"] != LONG.version()
assert mp["diff"] and len(mp["diff"]["added"]) == 7 and len(mp["diff"]["removed"]) == 7   # "study" left the identity
assert c.post(f"{base}/mapping", json={"source": "nope.csv", "mapping": MAPPING}).status_code == 404
assert c.post(f"{base}/mapping", json={"source": "results.csv", "mapping": {"layout": "wide"}}).status_code == 400
assert c.get("/api/projects/..%2Fx/evidence").status_code == 404
# an older project without evidence opens without creating a store
imp = c.post("/api/projects/import", files=[("files", ("main.tex", b"\\documentclass{article}\\begin{document}x"
                                                                   b"\\end{document}"))]).json()
old_run = os.path.join(config.RUNS_DIR, imp["id"])
assert c.get(f"/api/projects/{imp['id']}/evidence").json() == {"sources": [], "excerpts": []}
assert c.post(f"/api/projects/{imp['id']}/evidence/sources/results.csv/preview", json={}).status_code == 404
assert not os.path.exists(os.path.join(old_run, "evidence"))
assert c.get(f"/api/projects/{imp['id']}").status_code == 200

# ---------------------------------------------------------------- 11. the CLI evidence command
def run_cli(*argv):
    out = io.StringIO()
    with redirect_stdout(out), redirect_stderr(io.StringIO()):
        code = cli.main(list(argv))
    return code, out.getvalue()


code, out = run_cli("evidence", imp["id"])
assert code == 0 and "No evidence yet" in out, out
map_path = os.path.join(FIX, "mapping.json")
code, out = run_cli("evidence", imp["id"], "preview", csv_path)
assert code == 0 and "7 rows" in out and "guessed" in out and "7 value(s) would be kept" in out, out
code, out = run_cli("evidence", imp["id"], "import", csv_path, "--mapping", map_path, "--confirm")
assert code == 0 and "Kept results.csv" in out and "guessed" not in out, out
code, out = run_cli("evidence", imp["id"], "import", os.path.join(FIX, "results_refreshed.csv"), "--mapping", map_path,
                    "--name", "results.csv")
assert code == 0 and "1 changed, 6 unchanged" in out and "0.820 fraction -> 0.760 fraction" in out, out
code, out = run_cli("evidence", imp["id"], "show", "results.csv")
assert code == 0 and "f1 = 0.760" in out and "record 2, column value (line 3)" in out and "7 value(s)" in out, out
code, out = run_cli("evidence", imp["id"], "list", "--json")
srcs = json.loads(out)["sources"]
assert code == 0 and [s["display_name"] for s in srcs] == ["results.csv"] and len(srcs[0]["snapshots"]) == 2
assert srcs[0]["mapping_confirmed"] == 0          # the refresh was imported without --confirm
code, out = run_cli("evidence", imp["id"], "rebuild")
assert code == 0 and "Rebuilt 14 value(s)" in out, out
s_ids = [x["id"] for x in srcs[0]["snapshots"]]
code, out = run_cli("evidence", imp["id"], "diff", *s_ids, "--json")
assert code == 0 and "unchanged" in json.loads(out)
code, out = run_cli("evidence", imp["id"], "diff", "snap_x", "snap_y")
assert code == 2
code, out = run_cli("evidence", imp["id"], "import")
assert code == 2

pipeline.run_pipeline = real_run
print("evidence: all checks passed")
