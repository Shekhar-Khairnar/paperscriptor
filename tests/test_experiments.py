"""M5: experiment runs exported from W&B become evidence. Checkpoint rules (final, best validation, summary, a chosen
step) stay apart, seeds are never merged, problems are listed before import, overrides need a reason, and a rerun of
one run refreshes only the statements that use it. Uses tests/fixtures/wandb_demo (synthetic). Offline.
Run: python tests/test_experiments.py"""
import io
import json
import os
import shutil
import sys
import tempfile
import uuid
from contextlib import redirect_stderr, redirect_stdout

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from paperscriptor import cli, config, evidence, latex, server, workspace  # noqa: E402
from paperscriptor.evidence import experiments as ex  # noqa: E402
from paperscriptor.verification import numerical  # noqa: E402
from paperscriptor.verification import refresh  # noqa: E402
from paperscriptor.verification import report as vreport  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

config.RUNS_DIR = tempfile.mkdtemp()
latex.engine = lambda: None
FIX = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "wandb_demo")

FOLDERS = ex.collect([os.path.join(FIX, "wandb"), os.path.join(FIX, "history.csv")])
BEST = {"model": "config:model", "dataset": "config:dataset", "seed": "config:seed",
        "checkpoints": [{"rule": "best_validation", "metric": "val/f1", "direction": "max"}]}


def fails(fn, *args, **kw):
    try:
        fn(*args, **kw)
    except (evidence.EvidenceError, ValueError) as e:
        return str(e)
    raise AssertionError(f"{fn.__name__} didn't fail")


def kinds(problems):
    return [p["kind"] for p in problems]


# ---------------------------------------------------------------- 1. reading W&B exports
runs, probs = ex.read_wandb(FOLDERS)
by = {r.id: r for r in runs}
assert sorted(by) == ["bas1ghi", "fus1abc", "fus2def"] and probs == []
assert by["bas1ghi"].config["model"] == "baseline" and by["bas1ghi"].config["seed"] == "1"   # config.json, exact
assert by["fus1abc"].config["model"] == "fusion" and by["fus1abc"].config["seed"] == 1         # config.yaml {desc, value}
assert "_wandb.cli_version" not in by["fus1abc"].config
assert by["fus1abc"].meta["commit"] == "a1b2c3d1f" and by["fus1abc"].meta["hardware"] == "NVIDIA A100-SXM4-40GB"
assert by["fus1abc"].meta["duration_s"] == "812.5" and "commit" not in by["bas1ghi"].meta
assert by["fus1abc"].summary["test/f1"]["value"] == "0.826" and "_runtime" not in by["fus1abc"].summary
assert [h["step"] for h in by["fus1abc"].history] == [100, 200] and by["fus1abc"].history[0]["values"] == {
    "val/f1": "0.861", "test/f1": "0.812", "train/loss": "0.41"}                     # _runtime, _timestamp skipped
assert by["fus1abc"].state == ""                    # a run folder doesn't say how the run ended
# the public API's runs export: dictionaries in cells, NaN dropped, the crashed run's state kept
api, probs = ex.read_wandb(ex.collect([os.path.join(FIX, "project.csv")]))
assert probs == [] and [r.id for r in api] == ["bas1ghi", "fus1abc", "fus2def", "fus3jkl"]
crashed = next(r for r in api if r.id == "fus3jkl")
assert crashed.state == "crashed" and crashed.summary["val/f1"]["value"] == "0.85" and "grad_norm" not in crashed.summary
assert crashed.summary["test/f1"]["row"] == 4 and crashed.config["seed"] == 3
# what isn't a W&B export is reported, not guessed
_, probs = ex.read_wandb([("notes.txt", b"hello"), ("final.csv", b"model,f1\nfusion,0.8\n")])
assert kinds(probs) == ["unreadable", "unreadable"] and "Add results" in probs[0]["message"] + probs[1]["message"]
# without PyYAML, W&B's config.yaml is still read: simple values, nested ones named
cfg, nested = ex._wandb_yaml("wandb_version: 1\n_wandb:\n  desc: null\n  value:\n    cli_version: 0.18.7\n"
                             "model:\n  desc: null\n  value: fusion  # main\nseed:\n  value: 1\nlr:\n  value: 0.0010\n"
                             "name:\n  value: 'run 1'\noptim:\n  desc: null\n  value:\n    beta1: 0.9\n")
assert cfg == {"wandb_version": 1, "model": "fusion", "seed": 1, "lr": "0.0010", "name": "run 1"} and nested == ["optim"]
assert ex.split_metric("val/f1") == ("validation", "f1") and ex.split_metric("test_macro_f1") == ("test", "macro_f1")
assert ex.split_metric("f1/valid") == ("validation", "f1") and ex.split_metric("f1")[0] == "<unknown>"
print("reading ok")

# ---------------------------------------------------------------- 2. the guessed settings and the checks
pv = ex.preview(FOLDERS)
assert pv["profile"]["model"] == "config:model" and pv["profile"]["seed"] == "config:seed"
assert pv["profile"]["checkpoints"] == [{"rule": "final"}]                      # neutral: never "best" by itself
assert any("best_validation" in n and "val/f1" in n for n in pv["notes"])
missing = {p["field"]: p["message"] for p in pv["problems"] if p["kind"] == "missing_metadata"}
assert missing["commit"].startswith("1 of 3 runs have no git commit") and "dataset_version" in missing
assert pv["metrics"] == ["test/f1", "train/loss", "val/f1"] and pv["n_records"] == 9
print("preview ok")

# ---------------------------------------------------------------- 3. checkpoint rules
def records(profile, files=FOLDERS):
    return ex.build(ex.read_wandb(files)[0], ex.Profile.from_json(profile))


def value(doc, run, metric, checkpoint=None):
    hits = [r for r in doc["records"] if r["run_id"] == run and r["original_metric"] == metric and
            (checkpoint is None or r["checkpoint"] == checkpoint)]
    assert len(hits) == 1, hits
    return hits[0]


both = records({**BEST, "checkpoints": BEST["checkpoints"] + [{"rule": "final"}]})
b, f = value(both, "fus1abc", "test/f1", "best validation f1"), value(both, "fus1abc", "test/f1", "final checkpoint")
assert (b["value"], b["step"], f["value"], f["step"]) == ("0.812", 100, "0.826", 200)   # rankings differ by checkpoint
assert "highest val/f1 (2 logged)" in b["selected_by"] and f["selected_by"] == "the last logged value"
assert b["seed"] == "seed 1" and b["commit"] == "a1b2c3d1f" and b["source"] == "history.csv, row 1"
assert value(both, "fus2def", "test/f1", "best validation f1")["value"] == "0.801"      # seed 2: best val at step 200
assert value(both, "bas1ghi", "test/f1", "best validation f1")["value"] == "0.776"
assert "run_id" not in ex.mapping_for(ex.Profile.from_json(BEST)).columns              # provenance, not identity
chosen = records({**BEST, "checkpoints": [{"rule": "step", "step": 100, "reason": "the early-stopping step"}]})
assert value(chosen, "fus1abc", "test/f1")["value"] == "0.812" and "chosen by the author: the early-stopping step" in \
    value(chosen, "fus1abc", "test/f1")["selected_by"]
summ = ex.build(api, ex.Profile.from_json({**BEST, "checkpoints": [{"rule": "summary"}]}))
assert value(summ, "fus1abc", "test/f1")["checkpoint"] == "run summary"
# never chosen by test results; every rule must be valid
assert "never chosen by test" in fails(ex.Profile.from_json, {**BEST, "checkpoints": [
    {"rule": "best_validation", "metric": "test/f1", "direction": "max"}]})
assert "direction" in fails(ex.Profile.from_json, {**BEST, "checkpoints": [{"rule": "best_validation", "metric": "val/f1"}]})
assert "at least one" in fails(ex.Profile.from_json, {**BEST, "checkpoints": []})
assert "never chosen by test" in fails(ex.preview, FOLDERS, {**BEST, "checkpoints": [
    {"rule": "best_validation", "metric": "test/f1", "direction": "max"}]})
# the summary has no steps: other rules need the history
nohist = ex.build(api, ex.Profile.from_json(BEST))
assert "no_history" in kinds(nohist["problems"]) and "empty" in kinds(nohist["problems"])
print("checkpoints ok")

# ---------------------------------------------------------------- 4. problems before import, overrides with reasons
assert "unfinished" in kinds(summ["problems"]) and not any(r["run_id"] == "fus3jkl" for r in summ["records"])
inc = ex.build(api, ex.Profile.from_json({**BEST, "checkpoints": [{"rule": "summary"}], "overrides": [
    {"run": "fus3jkl", "action": "include", "reason": "stopped after the last evaluation"}]}))
assert value(inc, "fus3jkl", "test/f1")["overrides"] == ["include: stopped after the last evaluation"]
assert "needs a reason" in fails(ex.Profile.from_json, {**BEST, "overrides": [{"run": "fus3jkl", "action": "include"}]})
exc = records({**BEST, "overrides": [{"run": "bas1ghi", "action": "exclude", "reason": "wrong data split"}]})
assert not any(r["run_id"] == "bas1ghi" for r in exc["records"])
assert next(r for r in exc["runs"] if r["id"] == "bas1ghi")["overrides"] == ["exclude: wrong data split"]
setc = records({**BEST, "overrides": [{"run": "bas1ghi", "action": "set", "field": "commit", "value": "ffff000",
                                       "reason": "from the lab notebook"}]})
assert value(setc, "bas1ghi", "test/f1")["commit"] == "ffff000"
assert "isn't in these files" in records({**BEST, "overrides": [
    {"run": "nope", "action": "exclude", "reason": "x"}]})["problems"][0]["message"]
# duplicate steps (a resumed run), metric names that collide or only some runs log, same identity, other settings
hist = open(os.path.join(FIX, "history.csv"), encoding="utf-8").read()
dup = hist + "fus1abc,100,401.0,1764590101,0.861,0.818,0.40\n"
d = records(BEST, [f for f in FOLDERS if f[0] != "history.csv"] + [("history.csv", dup.encode())])
assert "duplicate_steps" in kinds(d["problems"])
assert not any(r["run_id"] == "fus1abc" and r["original_metric"] == "test/f1" for r in d["records"])   # left unknown
assert value(d, "fus1abc", "val/f1")["value"] == "0.861"                         # the same at both rows: kept
odd = hist.replace("run_id,_step,_runtime,_timestamp,val/f1,test/f1,train/loss",
                   "run_id,_step,_runtime,_timestamp,val/f1,test/f1,train/loss,val_f1")
odd = "\n".join(line + (",0.5" if line.startswith("fus2def") else "") for line in odd.splitlines()) + "\n"
o = records(BEST, [f for f in FOLDERS if f[0] != "history.csv"] + [("history.csv", odd.encode())])
msgs = " ".join(p["message"] for p in o["problems"] if p["kind"] == "metric_names")
assert "val/f1, val_f1 all read as validation f1" in msgs and "Logged by some runs only: val_f1" in msgs
noseed = records({**BEST, "seed": ""})
conflict = [p["message"] for p in noseed["problems"] if p["kind"] == "conflict"]
assert any("fus1abc, fus2def have the same model" in m for m in conflict)
two = records({**BEST, "seed": ""}, ex.collect([os.path.join(FIX, "project.csv")]) + [("history.csv", hist.encode())])
assert any(p["kind"] == "conflict" for p in two["problems"])
cfg_runs, _ = ex.read_wandb(FOLDERS)
next(r for r in cfg_runs if r.id == "fus2def").config["lr"] = 0.01
diff_cfg = ex.build(cfg_runs, ex.Profile.from_json(BEST))
assert any("Runs of fusion differ in lr" in p["message"] for p in diff_cfg["problems"])
print("checks and overrides ok")

# ---------------------------------------------------------------- 5. import: a snapshot like any results file
_n = [0]
PAPER = r"""\documentclass{article}
\begin{document}
\section{Results}
Fusion reaches a test F1 of 0.812 with seed 1.
With seed 2, fusion reaches a test F1 of 0.801.
The baseline reaches a test F1 of 0.776 with seed 1.
Table 1 lists the settings.
\end{document}
"""


def project(text=PAPER):
    _n[0] += 1
    pid = f"20990101-{_n[0]:06d}-{uuid.uuid4().hex[:8]}"
    run = os.path.join(config.RUNS_DIR, pid)
    os.makedirs(os.path.join(run, "paper"))
    open(os.path.join(run, "paper", "main.tex"), "w", encoding="utf-8", newline="").write(text)
    os.makedirs(os.path.join(run, "workspace"))
    workspace.load_state(run, "main.tex")
    return pid, run


pid, run = project()
snap = ex.import_runs(run, "wandb_runs.json", FOLDERS, BEST)
assert not snap["reused"] and snap["experiments"]["n_records"] == 9 and snap["source"]["mapping_confirmed"]
again = ex.import_runs(run, "wandb_runs.json", FOLDERS, BEST)
assert again["reused"] and again["id"] == snap["id"]                               # idempotent
kept = os.path.join(run, "evidence", "experiments", snap["id"], "history.csv")
assert open(kept, "rb").read() == open(os.path.join(FIX, "history.csv"), "rb").read()   # originals kept as received
store = evidence.EvidenceStore(run)                                                # reopened
doc = ex.source_document(store, "wandb_runs.json")
assert doc["originals"][0]["path"] == "history.csv" and len(doc["originals"][0]["sha256"]) == 64
obs = [o for o in store.observations() if o["dims"]["split"] == "test" and o["dims"]["model"] == "fusion"]
assert sorted((o["dims"]["seed"], o["raw_value"]) for o in obs) == [("seed 1", "0.812"), ("seed 2", "0.801")]
assert obs[0]["dims"]["time_point"] == "best validation f1" and obs[0]["dims"]["aggregation"] == "<inapplicable>"
rec = doc["records"][int(obs[0]["pointer"].split("/")[2])]
assert rec["run_id"] in ("fus1abc", "fus2def") and rec["step"] in (100, 200)          # the pointer leads to the run
assert ".json name" in fails(ex.import_runs, run, "wandb_runs.csv", FOLDERS, BEST)
assert "nothing to import" in fails(ex.import_runs, run, "x.json", ex.collect([os.path.join(FIX, "project.csv")]),
                                    BEST).lower()
# the paper's numbers are checked against the runs; seeds are told apart only by name ("seed 1", never "Table 1")
rep = vreport.verify_project(run)
by_text = {c["anchor"]["text"]: c for c in rep["claims"] if c["type"] == "value"}
assert {t: by_text[t]["status"] for t in ("0.812", "0.801", "0.776")} == {"0.812": "direct", "0.801": "direct",
                                                                        "0.776": "direct"}, by_text
assert [c["anchor"]["text"] for c in rep["claims"] if c["type"] == "value"] == ["0.812", "0.801", "0.776"]
# "seed 1" names a run and "Table 1" a table: neither is a result
wrong_pid, wrong = project(PAPER.replace("0.812", "0.826"))                         # the final value, not best val
ex.import_runs(wrong, "wandb_runs.json", FOLDERS, BEST)
w = {c["anchor"]["text"]: c for c in vreport.verify_project(wrong)["claims"] if c["type"] == "value"}
assert w["0.826"]["status"] == "contradicted"
# a numeric seed column in an ordinary results file: "Table 1" doesn't select seed 1
ev = numerical.Evidence([{"metric": "f1", "dims": {"seed": "1", "metric": "f1"}},
                         {"metric": "f1", "dims": {"seed": "2", "metric": "f1"}}])
assert ev.dim_mentions("Table 1 and Figure 2.") == {} and ev.dim_mentions("with seed 2")["seed"][0][1] == "2"
print("import ok")

# ---------------------------------------------------------------- 6. a rerun of one run: only its statements change
rerun_hist = hist.replace("fus2def,200,800.0,1764590200,0.857,0.801,0.25", "fus2def,200,800.0,1764590200,0.859,0.795,0.24")
assert rerun_hist != hist
rerun = [f for f in FOLDERS if f[0] != "history.csv"] + [("history.csv", rerun_hist.encode())]
data, mapping, newdoc = ex.refresh_data(evidence.open_store(run), "wandb_runs.json", rerun)
prop = refresh.stage(run, "wandb_runs.json", data, mapping, origin="test")
changed = {(e["dims"]["model"], e["dims"]["seed"], e["dims"]["split"], e["dims"]["metric"])
           for e in prop["diff"]["entries"]}
assert changed == {("fusion", "seed 2", "test", "f1"), ("fusion", "seed 2", "validation", "f1"),
                   ("fusion", "seed 2", "train", "loss")} and prop["diff"]["unchanged"] == 6, changed
assert [(i["anchor"]["text"], i["patch"]["new"]) for i in prop["items"]] == [("0.801", "0.795")]   # one statement
refresh.apply(run, prop["id"])
assert "test F1 of 0.795" in open(os.path.join(run, "paper", "main.tex"), encoding="utf-8").read()
assert ex.source_document(evidence.open_store(run), "wandb_runs.json")["records"] == newdoc["records"]
# the rerun got a new run id: same identities, so the same statements
renamed = [(p.replace("fus2def", "fus2zzz"), d) for p, d in FOLDERS if p != "history.csv"] + \
          [("history.csv", rerun_hist.replace("fus2def", "fus2zzz").encode())]
_, _, d2 = ex.refresh_data(evidence.open_store(run), "wandb_runs.json", renamed)
assert [r["value"] for r in d2["records"]] == [r["value"] for r in newdoc["records"]]
assert any(r["run_id"] == "fus2zzz" for r in d2["records"])
assert "No evidence source" in fails(ex.refresh_data, evidence.open_store(run), "other.json", rerun)
evidence.open_store(run).import_table("plain.csv", b"model,f1\nfusion,0.8\n", None)
assert "wasn't imported from experiment runs" in fails(ex.refresh_data, evidence.open_store(run), "plain.csv", rerun)
print("refresh ok")


# ---------------------------------------------------------------- 7. the CLI
def run_cli(*argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = cli.main(list(argv))
    return code, out.getvalue() + err.getvalue()


pid, run = project()
prof = os.path.join(config.RUNS_DIR, "profile.json")
json.dump(BEST, open(prof, "w", encoding="utf-8"))
code, out = run_cli("evidence", pid, "runs", os.path.join(FIX, "wandb"), os.path.join(FIX, "history.csv"), "--preview")
assert code == 0 and "Runs: 3 (3 imported)" in out and "guessed" in out and "Nothing was saved" in out, out
assert not evidence.has_store(run)
code, out = run_cli("evidence", pid, "runs", os.path.join(FIX, "wandb"), os.path.join(FIX, "history.csv"),
                    "--profile", prof)
assert code == 0 and "Kept 9 value(s) as wandb_runs.json" in out and "commit a1b2c3d1f" in out, out
assert "check: 1 of 3 runs have no git commit" in out
rerun_dir = os.path.join(config.RUNS_DIR, "rerun")
shutil.copytree(os.path.join(FIX, "wandb"), os.path.join(rerun_dir, "wandb"))
open(os.path.join(rerun_dir, "history.csv"), "w", encoding="utf-8", newline="").write(rerun_hist)
code, out = run_cli("evidence", pid, "refresh", os.path.join(rerun_dir, "wandb"), os.path.join(rerun_dir, "history.csv"),
                    "--name", "wandb_runs.json")
assert code == 0 and "0.801 -> 0.795" in out and "Replacements (1)" in out, out
bad = os.path.join(config.RUNS_DIR, "bad.json")
json.dump({**BEST, "checkpoints": [{"rule": "best_validation", "metric": "test/f1", "direction": "max"}]},
          open(bad, "w", encoding="utf-8"))
code, out = run_cli("evidence", pid, "runs", os.path.join(FIX, "wandb"), "--profile", bad)
assert code == 2 and "never chosen by test" in out, out
print("cli ok")

# ---------------------------------------------------------------- 8. the API
c = TestClient(server.app)
pid, run = project()


def upload(files):
    return [("files", (os.path.basename(p), d)) for p, d in files], {"paths": [p for p, _ in files]}


fl, data_ = upload(FOLDERS)
r = c.post(f"/api/projects/{pid}/evidence/runs/preview", files=fl, data=data_)
assert r.status_code == 200 and len(r.json()["runs"]) == 3 and r.json()["n_records"] == 9, r.text
assert r.json()["config_keys"] == ["dataset", "epochs", "lr", "model", "seed"]          # the editor's choices
assert r.json()["validation_metrics"] == ["val/f1"]
assert not evidence.has_store(run)
r = c.post(f"/api/projects/{pid}/evidence/runs/preview", files=fl, data={**data_, "profile": json.dumps(
    {**BEST, "checkpoints": [{"rule": "best_validation", "metric": "test/f1", "direction": "max"}]})})
assert r.status_code == 400 and "never chosen by test" in r.json()["detail"]
r = c.post(f"/api/projects/{pid}/evidence/runs/import", files=fl, data={**data_, "profile": json.dumps(BEST)})
assert r.status_code == 200 and r.json()["experiments"]["n_records"] == 9, r.text
assert evidence.open_store(run).get_source("wandb_runs.json")["mapping_confirmed"]
evidence.open_store(run).import_table("plain.csv", b"model,f1\nfusion,0.8\n", None)
kinds_of = {s["display_name"]: s["experiments"] for s in c.get(f"/api/projects/{pid}/evidence").json()["sources"]}
assert kinds_of == {"wandb_runs.json": True, "plain.csv": False}      # the editor's Refresh takes run folders
r = c.post(f"/api/projects/{pid}/evidence/runs/import", files=fl, data={**data_, "profile": "{bad"})
assert r.status_code == 400
fl2, data2 = upload(rerun)
r = c.post(f"/api/projects/{pid}/evidence/runs/refresh", files=fl2, data={**data2, "source": "wandb_runs.json"})
assert r.status_code == 200 and [i["patch"]["new"] for i in r.json()["items"]] == ["0.795"], r.text
r = c.post(f"/api/projects/{pid}/evidence/runs/refresh", files=fl2, data={**data2, "source": "nope.json"})
assert r.status_code == 404
print("api ok")


# ---------------------------------------------------------------- 9. reading runs from W&B with its client (mocked)
class FakeSummary(dict):
    @property
    def _json_dict(self):
        return dict(self)


class FakeRun:
    def __init__(self, rid, state, config, summary, meta, hist):
        self.id, self.name, self.state, self.config = rid, rid, state, config
        self.summary, self.metadata, self._hist = FakeSummary(summary), meta, hist

    def scan_history(self, page_size=1000):
        return iter(self._hist)


class FakeApi:
    def __init__(self, runs, fail=None):
        self._runs, self.calls, self.fail = runs, [], fail

    def runs(self, path):
        self.calls.append(("runs", path))
        if self.fail:
            raise self.fail
        return iter(self._runs)

    def run(self, path):
        self.calls.append(("run", path))
        return next(r for r in self._runs if path.endswith("/" + r.id))


def fake_runs():
    meta = {"git": {"commit": "a1b2c3d1f", "remote": "https://example.org/lab/toy.git"}, "gpu": "NVIDIA A100",
            "gpu_count": 1}
    return [
        FakeRun("fus1abc", "finished", {"model": "fusion", "dataset": "toy", "seed": 1, "lr": 0.001},
                {"test/f1": 0.826, "_step": 200, "_wandb": {"runtime": 812}}, meta,
                [{"_step": 100, "_runtime": 400.0, "val/f1": 0.861, "test/f1": 0.812, "img": {"_type": "image-file"}},
                 {"_step": 200, "_runtime": 800.0, "val/f1": 0.853, "test/f1": 0.826, "grad": float("nan")}]),
        FakeRun("fus2def", "finished", {"model": "fusion", "dataset": "toy", "seed": 2, "lr": 0.001},
                {"test/f1": 0.801}, meta,
                [{"_step": 100, "val/f1": 0.848, "test/f1": 0.809}, {"_step": 200, "val/f1": 0.857, "test/f1": 0.801}]),
        FakeRun("fus3jkl", "crashed", {"model": "fusion", "dataset": "toy", "seed": 3}, {"test/f1": 0.79}, {},
                [{"_step": 100, "val/f1": 0.85, "test/f1": 0.79}]),
    ]


from paperscriptor import net  # noqa: E402

net.set_mode("cloud")
api = FakeApi(fake_runs())
got = ex.fetch_wandb("lab/toy", api=api)
assert [p for p, _ in got] == ["wandb_api/runs.csv", "wandb_api/history.jsonl", "wandb_api/fus1abc/files/wandb-metadata.json",
                               "wandb_api/fus2def/files/wandb-metadata.json"] and api.calls == [("runs", "lab/toy")]
wr, probs = ex.read_wandb(got)
wby = {r.id: r for r in wr}
assert probs == [] and sorted(wby) == ["fus1abc", "fus2def", "fus3jkl"] and wby["fus3jkl"].state == "crashed"
assert wby["fus1abc"].meta["commit"] == "a1b2c3d1f" and wby["fus1abc"].config["lr"] == "0.001"
assert [h["values"] for h in wby["fus1abc"].history] == [{"val/f1": "0.861", "test/f1": "0.812"},
                                                         {"val/f1": "0.853", "test/f1": "0.826"}]   # no media, no NaN
wdoc = ex.build(wr, ex.Profile.from_json(BEST))
assert value(wdoc, "fus1abc", "test/f1")["value"] == "0.812" and value(wdoc, "fus1abc", "test/f1")["step"] == 100
assert "unfinished" in kinds(wdoc["problems"])                                 # the crashed run is left out
one = FakeApi(fake_runs())
assert len(ex.read_wandb(ex.fetch_wandb("lab/toy", ["fus2def"], api=one))[0]) == 1 and one.calls == [("run", "lab/toy/fus2def")]
assert "entity/project" in fails(ex.fetch_wandb, "toy", api=FakeApi([]))
assert "Run ids" in fails(ex.fetch_wandb, "lab/toy", ["../x"], api=FakeApi([]))
assert "W&B didn't answer" in fails(ex.fetch_wandb, "lab/toy", api=FakeApi([], ValueError("Could not find project")))
assert "has no runs" in fails(ex.fetch_wandb, "lab/toy", api=FakeApi([]))
many = FakeApi([FakeRun(f"r{i}", "finished", {}, {}, {}, []) for i in range(ex.FETCH_MAX_RUNS + 1)])
assert "Name the runs" in fails(ex.fetch_wandb, "lab/toy", api=many)
# the network mode decides; a blocked read sends nothing and never falls back
for mode, allow in (("offline", None), ("hybrid", ["literature"])):
    net.set_mode(mode, allow)
    blocked = FakeApi(fake_runs())
    msg = fails(ex.fetch_wandb, "lab/toy", api=blocked)
    assert "nothing was sent" in msg and "trackers" in msg and blocked.calls == [], msg
net.set_mode("hybrid", ["trackers"])
assert ex.fetch_wandb("lab/toy", api=FakeApi(fake_runs()))
net.set_mode("cloud")
saved = sys.modules.get("wandb")
sys.modules["wandb"] = None                                                     # the optional client isn't installed
assert "pip install wandb" in fails(ex.fetch_wandb, "lab/toy")
if saved is None:
    del sys.modules["wandb"]
else:
    sys.modules["wandb"] = saved
# the CLI and the API, with the client mocked
real_fetch = ex.fetch_wandb
ex.fetch_wandb = lambda project, run_ids=None, api=None: real_fetch(project, run_ids, api=FakeApi(fake_runs()))
pid, run = project()
code, out = run_cli("evidence", pid, "runs", "--wandb", "lab/toy", "--preview")
assert code == 0 and "Runs: 3 (2 imported)" in out and "Nothing was saved" in out, out
code, out = run_cli("evidence", pid, "runs", "--wandb", "lab/toy", "--profile", prof)
assert code == 0 and "Kept 4 value(s) as wandb_runs.json" in out, out
code, out = run_cli("evidence", pid, "refresh", "--wandb", "lab/toy")
assert "gives the same results" in out, out                       # fetched again, nothing changed
code, out = run_cli("evidence", pid, "refresh", "--wandb", "lab/toy", "--name", "nope.json")
assert code != 0
r = c.post(f"/api/projects/{pid}/evidence/runs/fetch", json={"project": "lab/toy", "runs": []})
assert r.status_code == 200 and r.json()["files"][0]["path"] == "wandb_api/runs.csv", r.text
net.set_mode("offline")
r = c.post(f"/api/projects/{pid}/evidence/runs/fetch", json={"project": "lab/toy"})
assert r.status_code == 403 and "nothing was sent" in r.json()["detail"]
net.set_mode("cloud")
ex.fetch_wandb = real_fetch
print("wandb client ok")

print("ALL EXPERIMENT TESTS PASSED")
