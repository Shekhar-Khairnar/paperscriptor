"""Network policy: offline, hybrid and cloud modes for the web app and the CLI. Every HTTP call is replaced by a test
double that fails on any host other than this computer, so a remote call in offline mode fails the test.
Run: python tests/test_network.py"""
import importlib
import io
import json
import os
import sys
import tempfile
import time
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from urllib.parse import urlsplit

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SECRET = "test-openrouter-key-SECRETSECRET"
os.environ["OPENROUTER_API_KEY"] = SECRET
os.environ["SEMANTIC_SCHOLAR_API_KEY"] = "s2-SECRETSECRET"
os.environ["OPENALEX_API_KEY"] = "oa-SECRETSECRET"
os.environ.pop("PAPERSCRIPTOR_NETWORK", None)
from fastapi.testclient import TestClient  # noqa: E402
from paperscriptor import cli, config, latex, llm, net, pipeline, references, server, voice  # noqa: E402

wchat = importlib.import_module("paperscriptor.workspace.chat")
config.RUNS_DIR = tempfile.mkdtemp()
latex.engine = lambda: None

# ---------------------------------------------------------------- test doubles for every HTTP call
CALLS = []


class Resp:
    def __init__(self, code, data):
        self.status_code, self._d, self.text = code, data, json.dumps(data)

    def json(self):
        return self._d

    def close(self):
        pass

    def iter_lines(self, decode_unicode=True):
        yield json.dumps(self._d)


def _record(method, url):
    CALLS.append((method, url))
    host = urlsplit(url).hostname
    if not net.is_loopback(url):
        raise AssertionError(f"remote call to {host} ({method} {url})")


OLLAMA_MODELS = {"qwen3:8b"}


def fake_post(url, json=None, **kw):
    _record("POST", url)
    if url.endswith("/api/chat"):
        if json["model"] not in OLLAMA_MODELS:
            return Resp(404, {"error": f"model '{json['model']}' not found"})
        user = json["messages"][-1]["content"]
        first = not any(m["role"] == "assistant" for m in json["messages"])
        if first and "citation for residual" in user:
            text = "Let me look these up.\n<<<<<<< FIND PAPERS\nDeep Residual Learning for Image Recognition (2016)\n>>>>>>> END"
        else:
            text = "Fine."
        return Resp(200, {"message": {"content": text}, "done": True, "done_reason": "stop",
                          "prompt_eval_count": 10, "eval_count": 5})
    return Resp(200, {})


def fake_get(url, **kw):
    _record("GET", url)
    return Resp(200, {"models": [{"name": m} for m in OLLAMA_MODELS]})


for mod in (llm, references, server, latex):
    mod.requests.post = fake_post
    mod.requests.get = fake_get


def remote_calls():
    return [c for c in CALLS if not net.is_loopback(c[1])]


c = TestClient(server.app)
MAT = {"idea": "My idea", "experimental_log": "acc 91.2", "documents": []}

# ---------------------------------------------------------------- 1. old configurations: no setting means cloud
net.load_from_env()
s = c.get("/api/network").json()
assert s["mode"] == "cloud" and s["source"] == "default" and all(x["allowed"] for x in s["services"]), s
assert c.get("/api/config").json()["network"]["mode"] == "cloud"
os.environ["PAPERSCRIPTOR_NETWORK"] = "hybrid"
os.environ["PAPERSCRIPTOR_ALLOW"] = "literature, prices"
net.load_from_env()
assert net.mode() == "hybrid" and net.allows("literature") and net.allows("prices") and not net.allows("remote_models")
os.environ["PAPERSCRIPTOR_ALLOW"] = "literature,telemetry"
try:
    net.load_from_env()
    raise AssertionError("unknown service accepted")
except ValueError as e:
    assert "telemetry" in str(e)
del os.environ["PAPERSCRIPTOR_NETWORK"], os.environ["PAPERSCRIPTOR_ALLOW"]
net.load_from_env()
assert net.mode() == "cloud"
assert c.post("/api/network", json={"mode": "sometimes"}).status_code == 400

# loopback detection
assert net.is_loopback("http://127.0.0.1:11434") and net.is_loopback("http://localhost:11434")
assert net.is_loopback("http://[::1]:11434") and net.is_loopback("127.0.0.2")
assert not net.is_loopback("http://192.168.1.20:11434") and not net.is_loopback("https://openrouter.ai/api")
assert not net.is_loopback("http://localhost.evil.com:11434")

# ---------------------------------------------------------------- 2. offline: incompatible settings are refused
assert c.post("/api/network", json={"mode": "offline"}).json()["mode"] == "offline"
for kw, expect in [
    (dict(writer_model="openai/gpt-6-luna", use_literature=False), "runs on OpenRouter"),
    (dict(writer_model="ollama/qwen3:8b", use_literature=True), "Finding and checking references is off in offline mode"),
    (dict(writer_model="ollama/qwen3:8b", search_model="ollama/qwen3:8b", use_literature=True, use_web=True),
     "Web search for papers is off"),
]:
    try:
        server.prepare_run(api_key="", materials=MAT, **kw)
        raise AssertionError(f"accepted {kw}")
    except server.RunError as e:
        assert expect in str(e), (kw, str(e))
# a remote Ollama server is not "local" in offline mode
config.OLLAMA_URL = "http://192.168.1.20:11434"
try:
    server.prepare_run(api_key="", writer_model="ollama/qwen3:8b", use_literature=False, materials=MAT)
    raise AssertionError("remote Ollama accepted")
except server.RunError as e:
    assert "192.168.1.20" in str(e) and "OLLAMA_URL" in str(e), e
assert server.local_models() == []                                  # not even listed
assert any("another computer" in w for w in net.status()["warnings"])
config.OLLAMA_URL = "http://127.0.0.1:11434"
# the web form gives the same answer
r = c.post("/api/jobs", data={"api_key": "", "writer_model": "openai/gpt-6-luna", "use_literature": "false"},
           files=[("materials", ("m.json", json.dumps(MAT), "application/json"))])
assert r.status_code == 400 and "offline mode" in r.json()["detail"], r.text

# ---------------------------------------------------------------- 3. offline: a whole run with a local model
# Fake pipeline steps (their logic has its own tests); the model calls go through the real Ollama client.
CALLS.clear()


def tiny_run(job, cfg):
    client = llm.LLM(cfg["api_key"], job, cfg["reasoning"])
    text = client.chat(cfg["writer_model"], "system", "write")
    paper = os.path.join(job.run_dir, "paper")
    with open(os.path.join(paper, "main.tex"), "w", encoding="utf-8") as f:
        f.write("\\documentclass{article}\n\\begin{document}\n" + text + "\n\\end{document}\n")
    with open(os.path.join(paper, "references.bib"), "w", encoding="utf-8") as f:
        f.write("")
    job.log(f"Writer said: {text}")
    job.status = "done"


real_run = pipeline.run_pipeline
pipeline.run_pipeline = tiny_run
r = c.post("/api/jobs", data={"api_key": "", "writer_model": "ollama/qwen3:8b", "use_literature": "false",
                              "use_web": "true", "careful": "true"},
           files=[("materials", ("m.json", json.dumps(MAT), "application/json"))])
assert r.status_code == 200, r.text
jid = r.json()["id"]
for _ in range(100):
    st = c.get(f"/api/jobs/{jid}").json()
    if st["status"] != "running":
        break
    time.sleep(0.05)
assert st["status"] == "done", st
pipeline.run_pipeline = real_run
assert CALLS and not remote_calls(), CALLS
run_dir = st["run_dir"]
settings = json.load(open(os.path.join(run_dir, "inputs", "settings.json"), encoding="utf-8"))
assert settings["network"] == {"mode": "offline", "allow": []}, settings
assert settings["careful_model"] == "ollama/qwen3:8b"     # careful mode stays local

# ---------------------------------------------------------------- 4. offline: no remote call anywhere else
CALLS.clear()
job = llm.Job("x", tempfile.mkdtemp())
client = llm.LLM(SECRET, job)
for call in (lambda: client.chat("openai/gpt-6-luna", "s", "u"),
             lambda: client.stream_chat("openai/gpt-6-luna", "s", "u"),
             lambda: llm.hf_gguf_files("bartowski/x-GGUF"),
             lambda: llm.pull_model("qwen3:8b")):
    try:
        call()
        raise AssertionError("not blocked")
    except llm.LLMError as e:
        assert "offline mode" in str(e), e
# an unavailable local model is an error, never a fallback to the cloud
try:
    client.chat("ollama/not-installed:1b", "s", "u")
    raise AssertionError("missing model accepted")
except llm.LLMError as e:
    assert "isn't installed" in str(e), e
assert llm.openrouter_prices() == {}
assert c.get("/api/prices").json() == {"prices": {}}
assert c.post("/api/ollama/pull", json={"name": "qwen3:8b"}).status_code == 400
assert c.get("/api/hf/files", params={"repo": "bartowski/x-GGUF"}).status_code == 400
assert c.post("/api/latex/setup").status_code == 400
try:
    latex.download_tectonic()
    raise AssertionError("download allowed")
except net.NetworkBlocked:
    pass
vs = c.post("/api/voice/setup").json()
assert vs["installed"] or "offline mode" in vs["error"], vs
voice._state["error"] = ""
state = {"s2_down": False, "s2_streak": 0, "oa_down": False}
assert references.verify_paper("Deep Residual Learning", 2016, {"cutoff": "2025-01"}, state, job) == (None, None)
assert any("off in offline mode" in line for line in job.logs)
for lookup in (references.s2_lookup, references.openalex_lookup):
    try:
        lookup("x", None, "2025-01", "", job)
        raise AssertionError("lookup allowed")
    except net.NetworkBlocked:
        pass
assert not remote_calls(), remote_calls()

# ---------------------------------------------------------------- 5. offline: the editor chat, with a citation request
# Tectonic would use only cached packages
captured = {}
real_which, real_run_proc = latex.shutil.which, latex.subprocess.run
latex.engine = lambda: "tectonic"
latex.shutil.which = lambda name: "tectonic" if name == "tectonic" else None


class P:
    stdout, stderr, returncode = "", "", 0


latex.subprocess.run = lambda cmd, **kw: captured.setdefault("cmd", cmd) and P()
latex.compile_project(tempfile.mkdtemp())
assert "--only-cached" in captured["cmd"], captured
latex.shutil.which, latex.subprocess.run = real_which, real_run_proc
latex.engine = lambda: None

buf = io.BytesIO()
with zipfile.ZipFile(buf, "w") as z:
    z.writestr("main.tex", "\\documentclass{article}\n\\begin{document}\nIntro.\n\\bibliography{references}\n\\end{document}\n")
    z.writestr("references.bib", "")
pid = c.post("/api/projects/import", files=[("files", ("p.zip", buf.getvalue(), "application/zip"))]).json()["id"]
CALLS.clear()
r = c.post(f"/api/projects/{pid}/chat", json={"message": "Add a citation for residual networks", "model": "openai/gpt-6-luna"})
assert r.status_code == 400 and "offline mode" in r.json()["detail"], r.text
d = c.post(f"/api/projects/{pid}/chat", json={"message": "Add a citation for residual networks",
                                               "model": "ollama/qwen3:8b"}).json()
m = d["messages"][-1]
assert "Looking up papers is off in offline mode" in m["text"] and "No papers were added" in m["text"], m["text"]
bib = c.get(f"/api/projects/{pid}/file", params={"path": "references.bib"}).json()["text"]
assert bib == "", bib
assert CALLS and not remote_calls(), CALLS

# ---------------------------------------------------------------- 6. no credentials in logs, settings or exports
def every_file_text(folder):
    for root, _, files in os.walk(folder):
        for n in files:
            with open(os.path.join(root, n), "rb") as f:
                yield os.path.join(root, n), f.read()


net.set_mode("cloud")  # a cloud run with every key set: none of them is written to disk
server.prepare_run(api_key=SECRET, writer_model="openai/gpt-6-luna", search_model="openai/gpt-oss-20b",
                   use_literature=True, materials=MAT, careful=True,
                   s2_api_key="s2-SECRETSECRET", openalex_api_key="oa-SECRETSECRET")
zip_bytes = c.get(f"/api/projects/{pid}/zip").content
for folder in (config.RUNS_DIR,):
    for path, data in every_file_text(folder):
        for secret in (SECRET, "s2-SECRETSECRET", "oa-SECRETSECRET"):
            assert secret.encode() not in data, (path, secret)
assert SECRET.encode() not in zip_bytes

# ---------------------------------------------------------------- 7. hybrid: only the services named
net.set_mode("hybrid", ["literature"])
assert not server.network_problems(writer_model="ollama/qwen3:8b", search_model="ollama/qwen3:8b", use_literature=True)
assert server.network_problems(writer_model="openai/gpt-6-luna", use_literature=False)
net.set_mode("hybrid", "remote_models")
assert not server.network_problems(writer_model="openai/gpt-6-luna", use_literature=False)
config.OLLAMA_URL = "http://192.168.1.20:11434"
assert net.check_model("ollama/x", True) is None                      # remote_models allowed: a remote Ollama is fine
config.OLLAMA_URL = "http://127.0.0.1:11434"

# ---------------------------------------------------------------- 8. CLI: the same policy
net.set_mode("cloud")
out, err = io.StringIO(), io.StringIO()
with redirect_stdout(out), redirect_stderr(err):
    csv_ = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "evidence_demo", "results.csv")
    code = cli.main(["--offline", "write", "--idea", csv_, "--writer", "openai/gpt-6-luna", "--no-literature"])
assert code == 2 and "runs on OpenRouter" in err.getvalue(), (code, err.getvalue())
with redirect_stdout(out), redirect_stderr(err):
    code = cli.main(["--network", "hybrid", "--allow", "bogus", "network"])
assert code == 2 and "bogus" in err.getvalue()
out = io.StringIO()
with redirect_stdout(out):
    assert cli.main(["--network", "hybrid", "--allow", "literature", "network"]) == 0
assert "Hybrid" in out.getvalue() and "[on ] literature" in out.getvalue() and "[off] remote_models" in out.getvalue()
net.set_mode("cloud")

print("ALL NETWORK TESTS PASSED")
