"""Paths and settings shared by the web app, the CLI and the pipeline.

Data (your papers in runs/, the LaTeX engine in tools/, and .env) lives in HOME:
- the repository folder when you run from a checkout (or after `pip install -e .`);
- otherwise ~/PaperScriptor, or wherever PAPERSCRIPTOR_HOME points.
"""

import os

PACKAGE_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(PACKAGE_DIR, "static")
TEMPLATES_DIR = os.path.join(PACKAGE_DIR, "templates")


def _default_home() -> str:
    if os.environ.get("PAPERSCRIPTOR_HOME"):
        return os.path.abspath(os.environ["PAPERSCRIPTOR_HOME"])
    repo = os.path.dirname(PACKAGE_DIR)
    if os.path.exists(os.path.join(repo, "pyproject.toml")):
        return repo
    return os.path.join(os.path.expanduser("~"), "PaperScriptor")


def load_env_file(path: str):
    """Read KEY=VALUE lines from .env (optional) without overriding real environment variables."""
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


HOME = _default_home()
load_env_file(os.path.join(HOME, ".env"))

RUNS_DIR = os.path.join(HOME, "runs")
TOOLS_DIR = os.path.join(HOME, "tools")
PORT = int(os.environ.get("PORT", "8000"))
# Where the app listens. 127.0.0.1 (the default): this computer only. 0.0.0.0: also other computers on the network,
# which then need SHARE_PASSWORD (the app has no accounts; without a password anyone there could use it).
HOST = (os.environ.get("HOST") or "127.0.0.1").strip()
SHARE_PASSWORD = os.environ.get("SHARE_PASSWORD", "")


def sharing() -> bool:
    """Whether other computers can reach the app."""
    return HOST not in ("127.0.0.1", "localhost", "::1")

# Local models: write "ollama/<model>" (e.g. ollama/qwen3:14b) in any model field. No API key is needed for them.
OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")  # 127.0.0.1: "localhost" can stall on Windows
# Context window for local models, in tokens: the prompt plus everything the model thinks and writes must fit in it.
# 0 (the default) picks it from the GPU's memory: 65536 with 40 GB or more, else 32768 (see llm.num_ctx).
OLLAMA_NUM_CTX = int(os.environ.get("OLLAMA_NUM_CTX") or 0)
# Longest reply of a local model in tokens, thinking included. 0 (the default): 8192 in the editor's chat, 16384 while
# writing a paper. A thinking model that reaches it with no answer is asked once more with thinking off.
OLLAMA_NUM_PREDICT = int(os.environ.get("OLLAMA_NUM_PREDICT") or 0)
WHISPER_MODEL = os.environ.get("WHISPER_MODEL", "").strip()  # voice input: a faster-whisper model folder or name

DEFAULT_WRITER = "openai/gpt-6-luna"  # cheap, follows instructions, and its reasoning effort can be set
DEFAULT_SEARCH = "thinkingmachines/inkling-2-small"  # accurate paper titles, cheap; openai/gpt-oss-20b is cheaper still
# Page limits of the built-in templates, shown next to the PDF's page count in the editor's outline
PAGE_LIMITS = {
    "iclr2025": {"pages": 10, "note": "ICLR 2025 allows 10 pages of main text, excluding references and appendix"},
    "cvpr2025": {"pages": 8, "note": "CVPR: 8 pages; references don't count"},
}
CAREFUL_MODEL = "openai/gpt-oss-120b"  # Careful mode: a second, different model double-checks automatic edits
DEFAULT_REASONING = ""  # "" lets each model decide; otherwise none, minimal, low, medium, high or xhigh
# The app's model boxes have two sections.
# Local: these recommendations (each offered for download if it isn't installed yet), plus the models the user adds
# by name in the app. Other models installed in Ollama are not listed, but typing their name selects them.
# Online: empty until the user adds OpenRouter model ids by name in the app.
#   repo: a Hugging Face GGUF repo (the build that fits the GPU is picked); pull: an Ollama library name
#   match: how an installed copy is recognised among Ollama's model names; size_gb: the download, for the label
LOCAL_RECOMMENDED = [
    {"label": "Inkling 2 Mini", "repo": "bartowski/Inkling-2-Mini-GGUF", "match": r"inkling[-_. ]?2[-_. ]?mini",
     "size_gb": 19, "note": "26B, 5.4B active"},
    {"label": "Qwen 4", "pull": "qwen4:35b-a3b", "match": r"qwen[-_. ]?4(?![\d.])", "size_gb": 37,
     "note": "35B, 3B active"},
    {"label": "Muse Glimmer", "pull": "muse-glimmer:30b", "match": r"muse[-_. ]?glimmer", "size_gb": 18,
     "note": "30B"},
    {"label": "Gemma 4", "pull": "gemma4:12b", "match": r"gemma[-_. ]?4(?![\d.])", "size_gb": 8, "note": "12B"},
]
RECOMMENDED_MODELS: list[tuple[str, str]] = []  # online models listed before the user adds any: none for now
TEMPLATE_LABELS = {
    "iclr2025": "ICLR 2025",
    "cvpr2025": "CVPR 2025",
    "nature": "Nature (Springer Nature template)",
}
