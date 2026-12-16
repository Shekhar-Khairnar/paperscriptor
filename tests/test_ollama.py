"""Local models through Ollama, with a fake Ollama server (no network). Run: python tests/test_ollama.py"""
import io, json, os, sys, tempfile, time, zipfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.pop("OPENROUTER_API_KEY", None)
os.environ["OPENROUTER_API_KEY"] = ""          # prove that local models need no OpenRouter key
from fastapi.testclient import TestClient
from paperscriptor import config, latex, llm, pipeline, server, workspace

config.RUNS_DIR = tempfile.mkdtemp()
config.OLLAMA_URL = "http://ollama.test:11434"
latex.engine = lambda: None
c = TestClient(server.app)
calls = []


class Resp:
    def __init__(self, status, data=None, lines=None):
        self.status_code, self._data, self._lines, self.encoding = status, data, lines or [], None
        self.text = json.dumps(data) if data is not None else ""
    def json(self): return self._data
    def iter_lines(self, decode_unicode=True): yield from self._lines
    def close(self): pass


def fake_post(url, json=None, stream=False, timeout=None, headers=None):
    calls.append({"url": url, "body": json, "stream": stream, "headers": headers})
    if json["model"] == "missing:7b":
        return Resp(404, {"error": 'model "missing:7b" not found, try pulling it first'})
    reply = SCRIPT.pop(0) if SCRIPT else "<think>let me think</think>Plain answer."
    if stream:
        parts = [reply[i:i + 7] for i in range(0, len(reply), 7)]
        lines = [json_dumps({"message": {"content": p}, "done": False}) for p in parts]
        return Resp(200, lines=lines + [json_dumps({"message": {"content": ""}, "done": True, "done_reason": "stop"})])
    return Resp(200, {"message": {"role": "assistant", "content": reply}, "done": True, "done_reason": "stop"})


json_dumps = json.dumps
SCRIPT = []
llm.requests.post = fake_post

# ---- 1. client: non-streaming call, think stripped, no auth header, context window raised ----
job = llm.Job("t", tempfile.mkdtemp())
cl = llm.LLM("", job)
SCRIPT.append("<think>private reasoning</think>\nHello from qwen.")
assert cl.chat("ollama/qwen3:14b", "be brief", "hi " * 40000) == "Hello from qwen."
call = calls[-1]
assert call["url"] == "http://ollama.test:11434/api/chat" and call["headers"] is None
assert call["body"]["model"] == "qwen3:14b" and call["body"]["stream"] is False
assert call["body"]["options"]["num_ctx"] == config.OLLAMA_NUM_CTX  # big prompt -> capped at the max
assert any("more than the" in l for l in job.logs), job.logs           # and the user is told
assert job.cost == 0.0
SCRIPT.append("short")
cl.chat("ollama/qwen3:14b", "", "tiny prompt")
n = calls[-1]["body"]["options"]["num_ctx"]; assert n <= 12288 and n % 4096 == 0, n  # small prompt -> small window

# ---- 2. streaming: live text never shows the <think> part ----
seen = []
SCRIPT.append("<think>step 1, step 2</think>The final reply.")
out = cl.stream_chat("ollama/llama3.1:8b", "sys", "hi", on_text=seen.append)
assert out == "The final reply." and calls[-1]["stream"] is True
assert seen and all("think" not in s and "step 1" not in s for s in seen), seen
assert seen[-1] == "The final reply."

# ---- 3. images go to vision models as base64; web search is skipped with a note ----
png = os.path.join(tempfile.mkdtemp(), "f.png"); open(png, "wb").write(b"\x89PNG fake")
SCRIPT.append("Saw the figure.")
cl.chat("ollama/llava:7b", "sys", "describe", images=[png], web=True)
msg = calls[-1]["body"]["messages"][-1]
assert msg["images"] and msg["content"] == "describe" and "plugins" not in calls[-1]["body"]
assert any("Web search isn't available" in l for l in job.logs)

# ---- 4. helpful errors ----
try:
    cl.chat("ollama/missing:7b", "", "hi"); raise SystemExit("expected error")
except llm.LLMError as e:
    assert "ollama pull missing:7b" in str(e), e
def refuse(*a, **k):
    raise llm.requests.ConnectionError("refused")
llm.requests.post = refuse
try:
    cl.stream_chat("ollama/qwen3:14b", "", "hi", on_text=print); raise SystemExit("expected error")
except llm.LLMError as e:
    assert "isn't running" in str(e) and "ollama serve" in str(e), e
llm.requests.post = fake_post

# ---- 5. a whole paper run with local models and no OpenRouter key ----
r = c.post("/api/jobs", data={"api_key": "", "writer_model": "ollama/qwen3:14b", "search_model": "ollama/qwen3:14b",
                              "use_literature": "false", "refine_rounds": "0"},
           files=[("materials", ("m.json", json.dumps({"idea": "idea", "experimental_log": "acc 91", "documents": []}), "application/json"))])
assert r.status_code == 200, r.text
job_id = r.json()["id"]
for _ in range(300):  # let the job finish first: it shares SCRIPT with the chat test below
    if c.get(f"/api/jobs/{job_id}").json()["status"] in ("done", "error", "cancelled"):
        break
    time.sleep(0.1)
r = c.post("/api/jobs", data={"api_key": "", "writer_model": "ollama/qwen3:14b", "search_model": "google/gemini-3-flash-preview"},
           files=[("materials", ("m.json", json.dumps({"idea": "idea"}), "application/json"))])
assert r.status_code == 400 and "local models" in r.json()["detail"]   # cloud search model still needs a key

# ---- 6. chat editing with a local model and no key ----
buf = io.BytesIO()
with zipfile.ZipFile(buf, "w") as z:
    z.writestr("main.tex", "\\documentclass{article}\\begin{document}\nOld.\n\\end{document}\n")
pid = c.post("/api/projects/import", files=[("files", ("p.zip", buf.getvalue(), "application/zip"))]).json()["id"]
SCRIPT.append("<think>hmm</think>Updated.\n\nmain.tex\n<<<<<<< SEARCH\nOld.\n=======\nNew.\n>>>>>>> REPLACE")
d = c.post(f"/api/projects/{pid}/chat", json={"message": "change it", "model": "ollama/qwen3:14b"}).json()
assert d["messages"][-1]["text"].startswith("Updated.") and d["version"] == 2, d["messages"][-1]
assert "New." in c.get(f"/api/projects/{pid}/file", params={"path": "main.tex"}).json()["text"]
d = c.post(f"/api/projects/{pid}/chat", json={"message": "x", "model": "google/gemini-3-flash-preview"})
assert d.status_code == 400 and "local model" in d.json()["detail"]

# ---- 7. model picker: Local (the four recommendations) and Online (empty until the user adds ids) ----
# A fresh install lists only the recommendations, never the other models this computer's Ollama has.
TAGS = [{"name": "qwen3:14b", "size": 9_300_000_000}, {"name": "llama3.1:8b", "size": 4_900_000_000}]
class Tags:
    def json(self): return {"models": TAGS}
orig_get = server.requests.get
server.requests.get = lambda url, timeout=None: Tags() if "/api/tags" in url else (_ for _ in ()).throw(Exception("offline"))
m = c.get("/api/models").json()
assert m["ollama"] is True and m["online"] == [], m                                          # no cloud models listed
assert [x["label"] for x in m["local"]] == ["Inkling 2 Mini", "Qwen 4", "Muse Glimmer", "Gemma 4"], m
assert not any(x["installed"] for x in m["local"]), m                                          # none downloaded yet
assert [x["id"] for x in m["local"]] == ["ollama/hf.co/bartowski/Inkling-2-Mini-GGUF", "ollama/qwen4:35b-a3b",
                                         "ollama/muse-glimmer:30b", "ollama/gemma4:12b"], m
assert [x["download"] for x in m["local"]] == ["hf.co/bartowski/Inkling-2-Mini-GGUF", "qwen4:35b-a3b",
                                               "muse-glimmer:30b", "gemma4:12b"], m
assert m["local"][0]["repo"] == "bartowski/Inkling-2-Mini-GGUF" and not m["local"][1]["repo"], m
assert all(x["download_gb"] > 0 for x in m["local"]), m
assert not any(x["id"] in ("ollama/qwen3:14b", "ollama/llama3.1:8b") for x in m["local"]), m              # this computer's other models
assert [x["id"] for x in m["installed"]] == ["ollama/llama3.1:8b", "ollama/qwen3:14b"], m      # ...known, not listed
assert m["installed"][1]["size_gb"] == 9.3, m
assert server.local_models() == ["ollama/llama3.1:8b", "ollama/qwen3:14b"]
# installed copies are recognised: the copy wrapped with Ollama's renderer wins over the raw Inkling download, the
# recommended tag wins over another size, and a Qwen 3 model is not taken for Qwen 4
TAGS += [{"name": "hf.co/bartowski/Inkling-2-Mini-GGUF:Q4_K_M", "size": 1}, {"name": "inkling-2-mini:q4_k_m", "size": 13_600_000_000},
         {"name": "gemma4:e4b", "size": 6_600_000_000}, {"name": "gemma4:12b", "size": 7_700_000_000},
         {"name": "qwen3.4:8b", "size": 5_000_000_000}, {"name": "muse-glimmer:latest", "size": 18_000_000_000}]
m = c.get("/api/models").json()
by = {x["label"]: x for x in m["local"]}
assert by["Inkling 2 Mini"]["id"] == "ollama/inkling-2-mini:q4_k_m" and by["Inkling 2 Mini"]["installed"], by
assert by["Inkling 2 Mini"]["size_gb"] == 13.6 and by["Inkling 2 Mini"]["download"] == "", by
assert by["Gemma 4"]["id"] == "ollama/gemma4:12b" and by["Gemma 4"]["size_gb"] == 7.7, by
assert by["Muse Glimmer"]["id"] == "ollama/muse-glimmer:latest" and by["Muse Glimmer"]["installed"], by
assert not by["Qwen 4"]["installed"] and by["Qwen 4"]["download"] == "qwen4:35b-a3b", by
assert len(m["local"]) == 4, m                                                                 # each listed once
# Ollama not running: only the recommendations, marked as not installed
server.requests.get = lambda url, timeout=None: (_ for _ in ()).throw(Exception("offline"))
m = c.get("/api/models").json()
assert m["ollama"] is False and [x["installed"] for x in m["local"]] == [False] * 4 and m["installed"] == [], m
server.requests.get = orig_get

# ---- 8. local models from Hugging Face: repo names, best build for the GPU, download through Ollama ----
assert llm.hf_repo("unsloth/Inkling-2-Mini-GGUF") == ("unsloth/Inkling-2-Mini-GGUF", "")
assert llm.hf_repo("https://huggingface.co/unsloth/Inkling-2-Mini-GGUF/tree/main") == ("unsloth/Inkling-2-Mini-GGUF", "")
assert llm.hf_repo("ollama/hf.co/unsloth/Inkling-2-Mini-GGUF:UD-Q3_K_XL") == ("unsloth/Inkling-2-Mini-GGUF", "UD-Q3_K_XL")
try:
    llm.hf_repo("not a model"); raise SystemExit("expected error")
except llm.LLMError:
    pass


class Tree:
    status_code = 200
    def json(self):
        return [{"path": p, "size": int(s * 1e9)} for p, s in [
            ("Inkling-2-Mini-UD-IQ1_M.gguf", 8.0), ("Inkling-2-Mini-UD-Q3_K_XL.gguf", 13.6), ("Inkling-2-Mini-UD-IQ4_XS.gguf", 15.7),
            ("Inkling-2-Mini-UD-Q4_K_M.gguf", 16.6), ("mmproj-F16.gguf", 0.6), ("dspark-Inkling-2-Mini-Q8_0.gguf", 0.5), ("README.md", 0.001),
            ("Inkling-2-Mini-NVFP4.gguf", 9.0)]]
orig_llm_get = llm.requests.get
llm.requests.get = lambda url, timeout=None: Tree()
llm.gpu_info = lambda: (16.0, 8.9)   # an RTX 4080: 16 GiB, Ada generation
info = llm.hf_gguf_files("unsloth/Inkling-2-Mini-GGUF")
assert [f["quant"] for f in info["files"]] == ["UD-IQ1_M", "Inkling-2-Mini-NVFP4", "UD-Q3_K_XL", "UD-IQ4_XS", "UD-Q4_K_M"], info  # no mmproj/draft
assert info["best"] == "UD-Q3_K_XL" and info["ollama_name"] == "hf.co/unsloth/Inkling-2-Mini-GGUF:UD-Q3_K_XL", info
assert [f["fits"] for f in info["files"]] == [True, False, True, False, False]
assert [f["unsupported"] for f in info["files"]] == [False, True, False, False, False]   # NVFP4 needs an RTX 50
llm.gpu_info = lambda: (32.0, 12.0)  # an RTX 5090 runs NVFP4
assert all(not f["unsupported"] for f in llm.hf_gguf_files("x/y")["files"])
llm.gpu_info = lambda: (16.0, 8.9)
r = c.get("/api/hf/files", params={"repo": "https://huggingface.co/unsloth/Inkling-2-Mini-GGUF"}).json()
assert r["best"] == "UD-Q3_K_XL", r
llm.requests.get = orig_llm_get

pulled = []
def fake_pull(url, json=None, stream=False, timeout=None, headers=None):
    pulled.append((url, json))
    lines = [json_dumps({"status": "pulling manifest"}), json_dumps({"status": "pulling abc", "completed": 5, "total": 10}),
             json_dumps({"status": "success"})]
    return Resp(200, lines=lines)
llm.requests.post = fake_pull
seen = []
llm.pull_model("hf.co/unsloth/Inkling-2-Mini-GGUF:UD-Q3_K_XL", lambda s, d, t: seen.append((s, d, t)))
assert pulled[-1] == ("http://ollama.test:11434/api/pull", {"model": "hf.co/unsloth/Inkling-2-Mini-GGUF:UD-Q3_K_XL", "stream": True})
assert ("pulling abc", 5, 10) in seen and seen[-1][0] == "success"

# after a download the model must write text; if the GGUF's own template gives nothing, Ollama's renderer is tried
answers = {"hf.co/x/Inkling-2-Mini-GGUF:Q3_K_M": "", "inkling-2-mini:q3_k_m": "ready"}
created = []
def fake_ollama(url, json=None, stream=False, timeout=None, headers=None):
    if url.endswith("/api/pull"):
        return Resp(200, lines=[json_dumps({"status": "success"})])
    if url.endswith("/api/chat"):
        return Resp(200, {"message": {"role": "assistant", "content": answers.get(json["model"], "")}})
    if url.endswith("/api/show"):
        return Resp(200, {"model_info": {"general.architecture": "inkling2_loop"}})
    if url.endswith("/api/create"):
        created.append(json); return Resp(200, {"status": "success"})
    raise AssertionError(url)
llm.requests.post = fake_ollama
assert llm.check_model("hf.co/x/Inkling-2-Mini-GGUF:Q3_K_M") == "inkling-2-mini:q3_k_m"
assert created[-1]["renderer"] == "inkling2" and created[-1]["from"] == "hf.co/x/Inkling-2-Mini-GGUF:Q3_K_M", created
answers["inkling-2-mini:q3_k_m"] = ""
try:
    llm.check_model("hf.co/x/Inkling-2-Mini-GGUF:Q3_K_M"); raise SystemExit("expected error")
except llm.LLMError as e:
    assert "writes no text" in str(e)
answers.update({"hf.co/x/Inkling-2-Mini-GGUF:Q3_K_M": "", "inkling-2-mini:q3_k_m": "ready"})
r = c.post("/api/ollama/pull", json={"name": "https://huggingface.co/x/Inkling-2-Mini-GGUF:Q3_K_M"}).json()
for _ in range(50):
    s = c.get("/api/ollama/pull").json()
    if not s["running"]:
        break
    time.sleep(0.05)
assert s["status"] == "success" and not s["error"] and s["model"] == "ollama/inkling-2-mini:q3_k_m", s
llm.requests.post = fake_post

# careful mode with a local writer double-checks with the same local model, even when a key is set
_, cfg = server.prepare_run(api_key="sk-or-x", writer_model="ollama/hf.co/unsloth/Inkling-2-Mini-GGUF:UD-Q3_K_XL",
                            search_model="ollama/hf.co/unsloth/Inkling-2-Mini-GGUF:UD-Q3_K_XL", careful=True,
                            materials={"idea": "idea", "experimental_log": "acc 91", "documents": []})
assert cfg["careful_model"] == "ollama/hf.co/unsloth/Inkling-2-Mini-GGUF:UD-Q3_K_XL", cfg["careful_model"]

print("ALL OLLAMA TESTS PASSED")
