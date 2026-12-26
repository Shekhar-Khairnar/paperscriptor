"""LLM client: OpenRouter (normal and streaming calls) or a local Ollama server, plus the Job object that tracks a task."""

import base64
import json
import mimetypes
import os
import re
import threading
import time

import requests

from . import config, net


OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
LOCAL_PREFIX = "ollama/"   # "ollama/qwen3:14b" runs on the local Ollama server instead of OpenRouter
THINK_RE = re.compile(r"<think>.*?</think>\s*", re.S)
MODELS_URL = "https://openrouter.ai/api/v1/models"

# How long a model thinks before answering (OpenRouter's reasoning.effort). "" lets the model decide.
EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh")


def normalize_effort(value) -> str:
    v = str(value or "").strip().lower()
    v = {"off": "none", "default": "", "auto": ""}.get(v, v)
    return v if v in EFFORTS else ""


def token_summary(tokens: dict) -> str:
    """'12,345 input and 6,789 output tokens (2,000 of them reasoning)'."""
    t = tokens or {}
    text = f"{int(t.get('input') or 0):,} input and {int(t.get('output') or 0):,} output tokens"
    return text + (f" ({int(t['reasoning']):,} of them reasoning)" if t.get("reasoning") else "")


_prices = {"at": 0.0, "data": {}}
_prices_lock = threading.Lock()


def openrouter_prices(max_age: float = 6 * 3600) -> dict:
    """{model id: {"input": $ per 1M tokens, "output": $ per 1M tokens}} from OpenRouter's public model list.
    Cached for a few hours; empty if OpenRouter can't be reached."""
    with _prices_lock:
        if _prices["data"] and time.time() - _prices["at"] < max_age:
            return _prices["data"]
    if not net.allows("prices"):
        return _prices["data"]
    try:
        rows = requests.get(MODELS_URL, timeout=8).json().get("data") or []
    except Exception:
        return _prices["data"]
    data = {}
    for m in rows:
        try:
            p = m.get("pricing") or {}
            data[m["id"]] = {"input": round(float(p.get("prompt") or 0) * 1e6, 4),
                             "output": round(float(p.get("completion") or 0) * 1e6, 4)}
        except (KeyError, TypeError, ValueError):
            continue
    with _prices_lock:
        _prices.update(at=time.time(), data=data)
    return data


def is_local(model: str) -> bool:
    return (model or "").strip().lower().startswith(LOCAL_PREFIX)


def local_name(model: str) -> str:
    return (model or "").strip()[len(LOCAL_PREFIX):]


# --------------------------------------------------------------------------- #
# Local models from Hugging Face (GGUF files, downloaded and run by Ollama)
# --------------------------------------------------------------------------- #
HF_API = "https://huggingface.co/api/models"
_HF_REPO_RE = re.compile(r"^(?:https?://)?(?:www\.)?(?:huggingface\.co/|hf\.co/)?([\w.-]+/[\w.-]+?)(?:/tree/[^:]*)?(?::([\w.-]+))?/?$")


def hf_repo(text: str) -> tuple[str, str]:
    """('user/repo', 'quant') from a repo id, a huggingface.co link or an Ollama 'hf.co/user/repo:quant' name."""
    text = (text or "").strip()
    if text.lower().startswith(LOCAL_PREFIX):
        text = text[len(LOCAL_PREFIX):]
    m = _HF_REPO_RE.match(text)
    if not m:
        raise LLMError(f"'{text}' doesn't look like a Hugging Face model, e.g. unsloth/Inkling-2-Mini-GGUF.")
    return m.group(1), m.group(2) or ""


def gpu_info() -> tuple[float | None, float]:
    """(memory in GiB, compute capability) of the first NVIDIA GPU, e.g. (16.0, 8.9) for an RTX 4080;
    (None, 0) without one (or without nvidia-smi)."""
    try:
        import subprocess
        out = subprocess.run(["nvidia-smi", "--query-gpu=memory.total,compute_cap", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=5).stdout
        mem, cap = [x.strip() for x in out.strip().splitlines()[0].split(",")]
        return round(int(mem) / 1024, 1), float(cap)
    except Exception:
        return None, 0.0


def gpu_memory_gb() -> float | None:
    """Total memory of the first NVIDIA GPU in GiB (16 for an RTX 4080), or None without one."""
    return gpu_info()[0]


_auto_ctx: list[int] = []


def num_ctx() -> int:
    """The context window to ask Ollama for: OLLAMA_NUM_CTX from .env, else 65536 tokens on a GPU with 40 GB or more
    (room for a long paper plus a thinking model's reasoning) and 32768 otherwise. Every request uses the same size:
    Ollama reloads the model whenever it changes, and a thinking model needs the room left after the prompt."""
    if config.OLLAMA_NUM_CTX > 0:
        return config.OLLAMA_NUM_CTX
    if not _auto_ctx:
        vram = gpu_memory_gb()
        _auto_ctx.append(65536 if vram and vram >= 40 else 32768)
    return _auto_ctx[0]


def hf_gguf_files(repo: str) -> dict:
    """The GGUF builds of a Hugging Face repo with their sizes, which fit the GPU, and the best one that fits:
    the largest that leaves about 2.5 GB of GPU memory for the context (the text the model is working on)."""
    _allowed("downloads", what="Looking up models on Hugging Face")
    try:
        r = requests.get(f"{HF_API}/{repo}/tree/main", timeout=20)
    except requests.RequestException as e:
        raise LLMError(f"Couldn't reach Hugging Face: {e}")
    if r.status_code == 404:
        raise LLMError(f"Hugging Face has no public model called '{repo}'.")
    if r.status_code != 200:
        raise LLMError(f"Hugging Face answered {r.status_code} for '{repo}'.")
    vram, cap = gpu_info()
    files = []
    for f in r.json():
        name = f.get("path", "")
        low = name.lower()
        if not low.endswith(".gguf") or "mmproj" in low or f.get("size", 0) < 1e9:
            continue  # vision adapters and small draft models are not the language model itself
        m = re.search(r"((?:UD-)?I?Q\d\w*|F16|BF16|F32)\.gguf$", name, re.I)
        quant = m.group(1) if m else name[:-5]
        size = round(f["size"] / 1e9, 1)  # shown in GB as Hugging Face shows it; compared in GiB like the GPU's memory
        # NVFP4 is a number format of RTX 50-series (Blackwell) GPUs; older cards produce no text with it
        unsupported = "nvfp4" in low and vram is not None and cap < 10
        files.append({"quant": quant, "file": name, "size_gb": size, "unsupported": unsupported,
                      "fits": not unsupported and (vram is None or f["size"] / 2 ** 30 <= vram - 2.5)})
    files.sort(key=lambda x: x["size_gb"])
    fitting = [x for x in files if x["fits"]]
    best = fitting[-1]["quant"] if fitting and vram is not None else ""
    return {"repo": repo, "files": files, "vram_gb": vram, "best": best,
            "ollama_name": f"hf.co/{repo}:{best}" if best else ""}


# Ollama's own prompt renderers for model families whose GGUF chat template Ollama can't run
OLLAMA_RENDERERS = {"inkling2_loop": "inkling2", "inkling2": "inkling2"}


def is_inkling2(name: str) -> bool:
    return bool(re.search(r"inkling[-_ .]?(?:mini[-_ .]?)?2", name, re.I))


def _says_something(name: str) -> bool:
    try:
        body = {
            "model": name, "stream": False, "options": {"num_predict": 256, "num_ctx": 4096},
            "messages": [{"role": "user", "content": "Reply with the single word: ready"}]}
        if is_inkling2(name):
            body["think"] = False
        url = f"{config.OLLAMA_URL}/api/chat"
        r = requests.post(url, timeout=600, json=body)
        if "think" in body and r.status_code == 400 and "think" in _ollama_error(r).lower():
            body.pop("think")
            r = requests.post(url, timeout=600, json=body)
        m = r.json().get("message") or {}
        return bool(visible_text(m.get("content") or "").strip()
                    or (not is_inkling2(name) and (m.get("thinking") or "").strip()))
    except Exception:
        return False


def check_model(name: str) -> str:
    """Make sure a downloaded model writes text. If it answers with nothing, retry through Ollama's built-in renderer
    for its family (saved as a new local model). Returns the Ollama name to use; raises LLMError if nothing works."""
    if _says_something(name):
        return name
    try:
        info = requests.post(f"{config.OLLAMA_URL}/api/show", json={"model": name}, timeout=30).json()
    except Exception:
        info = {}
    arch = (info.get("model_info") or {}).get("general.architecture", "")
    renderer = OLLAMA_RENDERERS.get(arch)
    if renderer:
        base = name.split("/")[-1].split(":")[0].lower().replace("-gguf", "")
        quant = name.split(":")[-1].lower() if ":" in name else "latest"
        wrapped = f"{base}:{quant}"
        r = requests.post(f"{config.OLLAMA_URL}/api/create", timeout=600, json={
            "model": wrapped, "from": name, "template": "{{ .Prompt }}", "renderer": renderer, "parser": renderer,
            "stream": False})
        if r.status_code == 200 and _says_something(wrapped):
            return wrapped
    raise LLMError(f"{name} downloaded, but it writes no text on this computer. It may use a number format your GPU "
                   "doesn't support (for example NVFP4 or some 'UD' builds on cards older than RTX 50). "
                   "Try another build, such as one from bartowski.")


def pull_model(name: str, on_progress=None):
    """Download a model into the local Ollama server. name: 'hf.co/user/repo:quant' or an Ollama library name.
    on_progress(status, completed_bytes, total_bytes) is called as it goes."""
    _allowed("downloads", what="Downloading models")
    _allowed("remote_models", config.OLLAMA_URL)
    try:
        r = requests.post(f"{config.OLLAMA_URL}/api/pull", json={"model": name, "stream": True}, stream=True,
                          timeout=(5, 600))
    except requests.ConnectionError:
        raise LLMError(f"The Ollama server isn't running at {config.OLLAMA_URL}. Start Ollama, then try again.")
    except requests.RequestException as e:
        raise LLMError(f"Couldn't reach Ollama: {e}")
    try:
        for line in r.iter_lines(decode_unicode=True):
            if not line:
                continue
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if d.get("error"):
                raise LLMError(f"Ollama couldn't download {name}: {d['error']}")
            if on_progress:
                on_progress(d.get("status") or "", int(d.get("completed") or 0), int(d.get("total") or 0))
    finally:
        r.close()


def _allowed(service: str, url: str = "", what: str = ""):
    """Raise LLMError when the network policy blocks this request."""
    try:
        net.check(service, url, what)
    except net.NetworkBlocked as e:
        raise LLMError(str(e)) from None


def _model_allowed(model: str):
    problem = net.check_model(model, is_local(model))
    if problem:
        raise LLMError(problem)


def visible_text(text: str) -> str:
    """Drop <think>...</think> reasoning that local reasoning models put in their answer (also while streaming)."""
    text = THINK_RE.sub("", text)
    i = text.find("<think>")
    return text[:i] if i != -1 else text


class Cancelled(Exception):
    pass


class LLMError(Exception):
    pass


class ImagesUnsupported(LLMError):
    pass


class ToolsUnsupported(LLMError):
    """The model can't call tools; the chat falls back to edits written as text."""


class ThinkingOnly(LLMError):
    """Generation ended without either a visible answer or a tool call."""


class ToolCallError(LLMError):
    """The model wrote a tool call that isn't valid JSON; it can be asked to send it again."""


_tool_models: dict[str, bool] = {}


def supports_tools(model: str) -> bool:
    """Whether a local model can call tools (Ollama lists it among the model's capabilities). Cloud models answer
    False: their chat uses edits written as text."""
    if not is_local(model) or net.check_model(model, True):
        return False
    name = local_name(model)
    if name not in _tool_models:
        try:
            r = requests.post(f"{config.OLLAMA_URL}/api/show", json={"model": name}, timeout=10)
            if r.status_code != 200:
                return False
            _tool_models[name] = "tools" in (r.json().get("capabilities") or [])
        except Exception:  # Ollama isn't running: the request itself gives the proper message
            return False
    return _tool_models[name]


# --------------------------------------------------------------------------- #
# Job state (read by the web server while the pipeline runs in a thread)
# --------------------------------------------------------------------------- #
class Job:
    def __init__(self, job_id: str, run_dir: str):
        self.id = job_id
        self.run_dir = run_dir
        self.status = "running"  # running | done | error | cancelled
        self.step = "outline"
        self.logs: list[str] = []
        self.error = None
        self.cost = 0.0
        self.tokens = {"input": 0, "output": 0, "reasoning": 0}  # reasoning tokens are part of output
        self.files: dict[str, str] = {}  # download name -> absolute path
        self.cancel_requested = False
        self.started_at = time.time()
        self.finished_at = None
        self._lock = threading.Lock()

    def log(self, msg: str):
        line = f"[{time.strftime('%H:%M:%S')}] {msg}"
        with self._lock:
            self.logs.append(line)
        with open(os.path.join(self.run_dir, "log.txt"), "a", encoding="utf-8") as f:
            f.write(line + "\n")

    def add_cost(self, c):
        with self._lock:
            self.cost += float(c or 0)

    def add_usage(self, usage):
        """Record one response's usage block: cost and input / output / reasoning tokens."""
        usage = usage or {}
        details = usage.get("completion_tokens_details") or {}
        with self._lock:
            self.cost += float(usage.get("cost") or 0)
            self.tokens["input"] += int(usage.get("prompt_tokens") or 0)
            self.tokens["output"] += int(usage.get("completion_tokens") or 0)
            self.tokens["reasoning"] += int(details.get("reasoning_tokens") or 0)

    def check(self):
        if self.cancel_requested:
            raise Cancelled()

    def snapshot(self, since: int = 0) -> dict:
        with self._lock:
            return {
                "id": self.id,
                "status": self.status,
                "step": self.step,
                "logs": self.logs[since:],
                "log_count": len(self.logs),
                "error": self.error,
                "cost": round(self.cost, 4),
                "tokens": dict(self.tokens),
                "files": sorted(self.files.keys()),
                "run_dir": self.run_dir,
                "project": os.path.basename(self.run_dir),
                "started_at": self.started_at,
                "finished_at": self.finished_at,
            }


# --------------------------------------------------------------------------- #
# OpenRouter client
# --------------------------------------------------------------------------- #
def _data_url(path: str) -> str:
    mime = mimetypes.guess_type(path)[0] or "image/png"
    with open(path, "rb") as f:
        return f"data:{mime};base64,{base64.b64encode(f.read()).decode()}"


INSTRUCTIONS_HEAD = ("--- INSTRUCTIONS FROM THE AUTHORS (follow them in this and every step; where they differ from "
                     "the general rules above, they take priority) ---")


GUIDE_HEAD = ("--- WRITING GUIDE (the house style chosen for this paper: follow it wherever you write or revise text. "
              "It never overrides the rules above about facts: do not invent results, numbers or citations, and do not "
              "add citations to reach a count. The venue's template and formatting rules come first) ---")


class LLM:
    instructions = ""  # the authors' standing instructions from the home page, added to every system prompt
    guide = ""         # the writing guide chosen for the paper (writing_guides.py), added before the instructions

    def _with_instructions(self, system):
        """The system prompt with the writing guide and the authors' instructions appended (once each, however often
        it passes through here). The instructions come last: they are about this paper, so they win."""
        guide, note = (self.guide or "").strip(), (self.instructions or "").strip()
        blocks = [system] if system else []
        if guide and GUIDE_HEAD not in (system or ""):
            blocks.append(f"{GUIDE_HEAD}\n{guide}\n--- END OF THE WRITING GUIDE ---")
        if note and INSTRUCTIONS_HEAD not in (system or ""):
            blocks.append(f"{INSTRUCTIONS_HEAD}\n{note}\n--- END OF THE AUTHORS' INSTRUCTIONS ---")
        return "\n\n".join(blocks) if blocks else system

    def __init__(self, api_key: str, job: Job, reasoning: str = ""):
        self.api_key = api_key
        self.reasoning = normalize_effort(reasoning)
        self.job = job

    def chat(self, model, system, user, images=(), temperature=0.7, web=False, history=()) -> str:
        _model_allowed(model)
        system = self._with_instructions(system)
        if is_local(model):
            return self._ollama(model, system, user, images=images, temperature=temperature, history=history, web=web)
        if web:
            _allowed("web_search")
        if images:
            content = [{"type": "text", "text": user}] + [
                {"type": "image_url", "image_url": {"url": _data_url(p)}} for p in images
            ]
        else:
            content = user
        messages = ([{"role": "system", "content": system}] if system else []) + list(history) + [
            {"role": "user", "content": content}
        ]
        body = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": 32000,
            "usage": {"include": True},
        }
        if self.reasoning:
            body["reasoning"] = {"effort": self.reasoning}
        if web:
            body["plugins"] = [{"id": "web", "max_results": 3}]  # 3 results = about $0.012 per search
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
            "HTTP-Referer": "http://localhost",
            "X-Title": "PaperScriptor",
        }

        last_err = "unknown error"
        cut_off = 0  # answers lost because the model spent its whole output allowance thinking
        for attempt in range(5):
            self.job.check()
            try:
                r = requests.post(OPENROUTER_URL, headers=headers, json=body, timeout=900)
            except requests.RequestException as e:
                last_err = f"network error: {e}"
                time.sleep(3 * (attempt + 1))
                continue

            msg = _error_message(r)
            if r.status_code == 200 and not msg:
                data = r.json()
                choice = (data.get("choices") or [{}])[0]
                text = (choice.get("message") or {}).get("content") or ""
                self.job.add_usage(data.get("usage"))
                if choice.get("finish_reason") == "length":
                    self.job.log("  ! The model hit its output limit; the response may be cut off.")
                if text.strip():
                    return text
                if choice.get("finish_reason") == "length":
                    cut_off += 1
                    if cut_off >= 2:  # each such attempt costs the full output allowance; don't pay for five
                        raise LLMError("the model used its whole output allowance thinking and gave no answer (twice)")
                last_err = "empty response from model"
                time.sleep(2)
                continue

            low = (msg or "").lower()
            if r.status_code == 401:
                if "expired" in low:
                    raise LLMError("Your OpenRouter API key has expired (401). Make a new one at openrouter.ai/settings/keys.")
                raise LLMError("OpenRouter rejected the API key (401). Check the key.")
            if r.status_code == 402:
                raise LLMError("OpenRouter says the account is out of credits (402).")
            if images and ("image" in low or "modalit" in low):
                raise ImagesUnsupported(msg)
            if r.status_code == 400 and "reasoning" in body and "reason" in low:
                body.pop("reasoning")  # this model doesn't take a reasoning effort; use its default
                self.job.log(f"  ! '{model}' does not accept a reasoning effort; using its default.")
                last_err = msg
                continue
            if r.status_code in (400, 404) and "max_tokens" in body:
                # Some models reject max_tokens=32000; let OpenRouter pick the default.
                body.pop("max_tokens")
                last_err = msg
                continue
            if r.status_code in (400, 404):
                raise LLMError(f"OpenRouter error {r.status_code} for model '{model}': {msg}")
            last_err = f"HTTP {r.status_code}: {msg}"
            time.sleep(min(30, 3 * 2**attempt))
        raise LLMError(f"OpenRouter call failed after retries: {last_err}")


    def stream_chat(self, model, system, user, temperature=0.7, history=(), on_text=None) -> str:
        """Like chat(), but streams the reply and calls on_text(text_so_far) as it arrives.
        Falls back to chat() (with its retries and error messages) if streaming doesn't work."""
        _model_allowed(model)
        system = self._with_instructions(system)
        if is_local(model):
            return self._ollama(model, system, user, temperature=temperature, history=history, on_text=on_text or (lambda t: None))
        messages = ([{"role": "system", "content": system}] if system else []) + list(history) + [
            {"role": "user", "content": user}
        ]
        body = {"model": model, "messages": messages, "temperature": temperature, "max_tokens": 32000,
                "usage": {"include": True}, "stream": True}
        if self.reasoning:
            body["reasoning"] = {"effort": self.reasoning}
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
            "HTTP-Referer": "http://localhost",
            "X-Title": "PaperScriptor",
        }
        fallback = lambda: self.chat(model, system, user, temperature=temperature, history=history)
        for _ in range(2):
            self.job.check()
            try:
                r = requests.post(OPENROUTER_URL, headers=headers, json=body, stream=True, timeout=(30, 300))
            except requests.RequestException:
                return fallback()
            if r.status_code != 200:
                r.close()
                if r.status_code in (400, 404) and "max_tokens" in body:
                    body.pop("max_tokens")
                    continue
                return fallback()  # gives the proper error message (401, 402, ...) or retries
            r.encoding = "utf-8"
            text, finish = "", None
            try:
                for raw in r.iter_lines(decode_unicode=True):
                    if self.job.cancel_requested:
                        raise Cancelled()
                    if not raw or not raw.startswith("data:"):
                        continue  # keep-alive comments such as ": OPENROUTER PROCESSING"
                    data = raw[5:].strip()
                    if data == "[DONE]":
                        break
                    try:
                        chunk = json.loads(data)
                    except ValueError:
                        continue
                    if chunk.get("error"):
                        err = chunk["error"]
                        raise LLMError(f"OpenRouter error: {err.get('message', err) if isinstance(err, dict) else err}")
                    if chunk.get("usage"):
                        self.job.add_usage(chunk["usage"])
                    choice = (chunk.get("choices") or [{}])[0]
                    delta = (choice.get("delta") or {}).get("content") or ""
                    if delta:
                        text += delta
                        if on_text:
                            on_text(text)
                    finish = choice.get("finish_reason") or finish
            except requests.RequestException:
                if not text.strip():
                    return fallback()
            finally:
                r.close()
            if finish == "length":
                self.job.log("  ! The model hit its output limit; the response may be cut off.")
            if text.strip():
                return text
        return fallback()

    # ------------------------------------------------------------------ local models (Ollama)
    def tool_turn(self, model, messages, tools, on_text=None, temperature=0.2) -> dict:
        """One turn of a conversation in which a local model may call tools. messages is the whole conversation.
        Returns {"text", "calls": [{"name", "args"}], "message" (to append to messages), "cut" (the reply was cut off
        or empty)}. Raises ToolsUnsupported, or ToolCallError for a call that can't be read."""
        return self._ollama(model, None, None, temperature=temperature, on_text=on_text or (lambda t: None),
                            messages=messages, tools=tools)

    def _ollama(self, model, system, user, images=(), temperature=0.7, history=(), web=False, on_text=None,
                messages=None, tools=None):
        """Call the local Ollama server with its native API, which lets us ask for a context window big enough for
        a whole paper (Ollama's default is small and would silently cut long prompts). Returns the answer's text, or
        what tool_turn describes when tools are given."""
        _model_allowed(model)
        name = local_name(model)
        if web and not getattr(self, "_told_web", False):
            self._told_web = True
            self.job.log("  Web search isn't available for local models; papers are suggested from the model's own knowledge.")
        user_msg = {"role": "user", "content": user}
        if images:
            pics = []
            for p in images:
                with open(p, "rb") as f:
                    pics.append(base64.b64encode(f.read()).decode())
            user_msg["images"] = pics
        if messages is None:
            messages = ([{"role": "system", "content": system}] if system else []) + [
                {"role": m["role"], "content": m["content"] if isinstance(m["content"], str) else str(m["content"])}
                for m in history] + [user_msg]
        ctx = num_ctx()
        need = int(sum(len(m.get("content") or "") for m in messages) / 3.5) + 8192  # prompt tokens (rough) + room to answer
        if need > ctx and not getattr(self, "_told_ctx", False):
            self._told_ctx = True
            self.job.log(f"  ! This request needs about {need:,} tokens of context, more than the {ctx:,} "
                         "allowed for local models, so the model may miss part of it. Set OLLAMA_NUM_CTX higher in .env "
                         "if your computer has the memory.")
        stream = on_text is not None
        # The same window every time: whatever the prompt leaves is room for the model to think and answer. The reply
        # (thinking included) is capped: a thinking model can otherwise go on for many thousands of tokens.
        max_out = config.OLLAMA_NUM_PREDICT or (8192 if stream else 16384)
        body = {"model": name, "messages": messages, "stream": stream,
                "options": {"temperature": temperature, "num_ctx": ctx, "num_predict": max_out}}
        if tools:
            body["tools"] = tools
        if self.reasoning == "none":
            body["think"] = False  # reasoning effort "Off" also turns thinking off for local models that think
        elif self.reasoning:
            body["think"] = (self.reasoning if is_inkling2(name) else
                             {"minimal": "low", "xhigh": "high"}.get(self.reasoning, self.reasoning))
        can_switch = True    # whether this model accepts Ollama's thinking switch
        stage = getattr(self.job, "stage", None)  # the editor chat's status line, shown while the reply is written
        # Stop a stalled short-effort editor turn before it eats the whole response budget. Never cut
        # a tool call or visible answer, or limit longer reasoning explicitly requested by the author.
        brief = stage is not None and self.reasoning in ("none", "minimal", "low")
        thought_out = False  # an answer was lost because the model filled its context window thinking
        url = f"{config.OLLAMA_URL}/api/chat"
        last_err = "unknown error"
        for attempt in range(3):
            self.job.check()
            try:
                r = requests.post(url, json=body, stream=stream, timeout=(10, 3600))
            except requests.ConnectionError:
                raise LLMError(f"Ollama isn't running at {config.OLLAMA_URL}. Start the Ollama app (or run "
                               "`ollama serve`), then try again.")
            except requests.RequestException as e:
                last_err = f"network error: {e}"
                time.sleep(2)
                continue
            if r.status_code != 200:
                msg = _ollama_error(r)
                r.close()
                if r.status_code == 404 or "not found" in msg.lower():
                    raise LLMError(f"The model '{name}' isn't installed in Ollama. Run:  ollama pull {name}")
                if images and "image" in msg.lower():
                    raise ImagesUnsupported(msg)
                if tools and "support tools" in msg.lower():
                    _tool_models[name] = False
                    raise ToolsUnsupported(msg)
                if tools and "tool call" in msg.lower():
                    raise ToolCallError(msg)
                if "think" in body and "think" in msg.lower():
                    if isinstance(body.pop("think"), bool):  # "... does not support thinking": ask without the switch
                        can_switch = False
                    last_err = msg                           # (a level it doesn't take: its own default instead)
                    continue
                last_err = f"HTTP {r.status_code}: {msg}"
                time.sleep(2)
                continue
            text, thinking, reason, calls = "", "", None, []
            try:
                if stream:
                    r.encoding = "utf-8"
                    for raw in r.iter_lines(decode_unicode=True):
                        if self.job.cancel_requested:
                            raise Cancelled()
                        if not raw:
                            continue
                        try:
                            chunk = json.loads(raw)
                        except ValueError:
                            continue
                        if chunk.get("error"):
                            if tools and "tool call" in str(chunk["error"]).lower():
                                raise ToolCallError(str(chunk["error"]))
                            raise LLMError(f"Ollama error: {chunk['error']}")
                        calls += (chunk.get("message") or {}).get("tool_calls") or []
                        thinking += (chunk.get("message") or {}).get("thinking") or ""
                        piece = (chunk.get("message") or {}).get("content") or ""
                        if piece:
                            text += piece
                            on_text(visible_text(text))
                        if stage is not None:
                            visible = visible_text(text)
                            hidden = len(thinking) + len(text) - len(visible)
                            waiting = hidden and not calls and not visible.strip()
                            self.job.stage = f"Thinking… about {hidden // 4:,} tokens so far" if waiting else stage
                            if brief and waiting and hidden >= 4096 and not chunk.get("done"):
                                break
                        if chunk.get("done"):
                            reason = chunk.get("done_reason")
                            self.job.add_usage({"prompt_tokens": chunk.get("prompt_eval_count"),
                                                "completion_tokens": chunk.get("eval_count")})
                            break
                else:
                    data = r.json()
                    if data.get("error"):
                        raise LLMError(f"Ollama error: {data['error']}")
                    msg = data.get("message") or {}
                    text, thinking, reason = msg.get("content") or "", msg.get("thinking") or "", data.get("done_reason")
                    self.job.add_usage({"prompt_tokens": data.get("prompt_eval_count"),
                                        "completion_tokens": data.get("eval_count")})
            except requests.RequestException as e:
                last_err = f"connection lost: {e}"
                continue
            finally:
                r.close()
            if reason == "length":
                self.job.log("  ! The local model hit its output limit; the response may be cut off.")
            answer = visible_text(text).strip()
            only_thought = not answer and not calls and (thinking.strip() or "<think>" in text)
            if tools and not only_thought:
                message = {"role": "assistant", "content": answer}
                if thinking:   # models that think between calls expect their thinking back
                    message["thinking"] = thinking
                if calls:
                    message["tool_calls"] = calls
                return {"text": answer, "message": message, "cut": not calls and (reason == "length" or not answer),
                        "calls": [{"name": (c.get("function") or {}).get("name") or "",
                                   "args": (c.get("function") or {}).get("arguments")} for c in calls]}
            if answer:
                return answer
            # Only reasoning came back (Ollama's separate thinking field, or a <think> the model never closed): it
            # thought until it reached its limit. Ask once more with thinking off; asking again as-is ends the same way.
            if only_thought:
                thought_out = True
                if can_switch and body.get("think") is not False:
                    body["think"] = False
                    if stage is not None:
                        self.job.stage = "Thinking took too long; answering without it…"
                    self.job.log(f"  ! {name} returned only thinking; asking again with thinking off.")
                    continue
                break
            last_err = "empty response from model"
        if thought_out:
            raise ThinkingOnly(f"The local model '{name}' was still thinking when it reached its limit and gave no answer. "
                           "Set reasoning effort to Low or Off, raise OLLAMA_NUM_PREDICT or OLLAMA_NUM_CTX in .env if "
                           "your GPU has the memory, or pick another model.")
        raise LLMError(f"The local model '{name}' failed: {last_err}")


def _ollama_error(r) -> str:
    try:
        data = r.json()
        return str(data.get("error") or data)[:300]
    except ValueError:
        return r.text[:300]


def _error_message(r) -> str:
    try:
        data = r.json()
    except ValueError:
        return "" if r.status_code == 200 else r.text[:300]
    err = data.get("error") if isinstance(data, dict) else None
    if err:
        return err.get("message", str(err)) if isinstance(err, dict) else str(err)
    return "" if r.status_code == 200 else str(data)[:300]
