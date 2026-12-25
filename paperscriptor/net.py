"""Network policy: which outside services PaperScriptor may contact. Shared by the web app and the CLI.

Three modes:
- offline: only models on this computer (Ollama on 127.0.0.1 / localhost). No cloud models, no reference check,
  no web search, no price list, no downloads of models, tools or packages.
- hybrid: local models, plus the services you allow by name (PAPERSCRIPTOR_ALLOW, --allow or the home page).
- cloud: every service the app knows. This is the default, and what earlier versions did.

Set the mode with PAPERSCRIPTOR_NETWORK in .env, `paperscriptor --network offline ...` (or --offline), or the
Network setting on the home page. Every outgoing request goes through check(), so a blocked service is never
contacted, and nothing falls back to the cloud on its own.
"""

import ipaddress
import os
import shutil
import threading
from urllib.parse import urlsplit

from . import config

MODES = ("offline", "hybrid", "cloud")

# service id: (name, where the data goes, what is sent)
SERVICES = {
    "remote_models": ("Cloud and remote models", "openrouter.ai, or an Ollama server on another computer",
                      "your notes, results, figures, the paper and your chat requests"),
    "literature": ("Reference check", "api.semanticscholar.org and api.openalex.org",
                   "titles of the papers the model suggests (and your API keys for these services)"),
    "crossref": ("Retraction check", "api.crossref.org", "titles and DOIs of the papers you cite (and CROSSREF_MAILTO, if you set it)"),
    "web_search": ("Web search for papers", "openrouter.ai (web search plugin)", "search queries about your topic"),
    "prices": ("Model price list", "openrouter.ai", "nothing about you or your paper (a public list)"),
    "trackers": ("Experiment trackers", "api.wandb.ai (or the W&B server you are logged in to)",
                 "your W&B login and the names of the project and runs to read"),
    "drawio": ("draw.io editor", "embed.diagrams.net", "nothing: the editor's program is loaded from there, and your diagram stays in the browser"),
    "downloads": ("Downloads", "huggingface.co, ollama.com, github.com, pypi.org and the Tectonic package server",
                  "names of the models, tools and LaTeX packages to download"),
}
MODE_TEXT = {
    "offline": "Offline: only models on this computer. Nothing is sent to other computers.",
    "hybrid": "Hybrid: models on this computer, plus the outside services you allowed.",
    "cloud": "Cloud: cloud models and every outside service can be used.",
}


class NetworkBlocked(Exception):
    """A request the network policy doesn't allow. The message says why and how to allow it."""


class _Policy:
    """The policy of this process: one mode, the services allowed in hybrid mode, and where the setting came from."""

    def __init__(self):
        self.mode = "cloud"
        self.allow: frozenset[str] = frozenset()
        self.source = "default"


_lock = threading.Lock()
_policy = _Policy()


def _parse_allow(value) -> frozenset[str]:
    items = value.split(",") if isinstance(value, str) else (value or [])
    out = {str(i).strip().lower().replace("-", "_") for i in items if str(i).strip()}
    unknown = out - set(SERVICES)
    if unknown:
        raise ValueError(f"Unknown service(s): {', '.join(sorted(unknown))}. Use: {', '.join(SERVICES)}.")
    return frozenset(out)


def set_mode(mode: str, allow=None, source: str = "setting"):
    """Change the policy for this process. allow: services for hybrid mode (a list or a comma-separated string)."""
    mode = (mode or "").strip().lower()
    if mode not in MODES:
        raise ValueError(f"Unknown network mode '{mode}'. Use offline, hybrid or cloud.")
    allowed = _parse_allow(allow) if mode == "hybrid" else frozenset()
    with _lock:
        _policy.mode, _policy.allow, _policy.source = mode, allowed, source


def load_from_env():
    """Read PAPERSCRIPTOR_NETWORK and PAPERSCRIPTOR_ALLOW. Without them the mode is cloud (as in earlier versions)."""
    mode = os.environ.get("PAPERSCRIPTOR_NETWORK", "").strip()
    if mode:
        set_mode(mode, os.environ.get("PAPERSCRIPTOR_ALLOW", ""), source="PAPERSCRIPTOR_NETWORK")
    else:
        set_mode("cloud", source="default")


def mode() -> str:
    return _policy.mode


def allows(service: str) -> bool:
    if service not in SERVICES:
        raise ValueError(f"unknown service {service}")
    m = _policy.mode
    return m == "cloud" or (m == "hybrid" and service in _policy.allow)


def is_loopback(url: str) -> bool:
    """True for http(s)://127.x.x.x, [::1] and localhost: a server on this computer."""
    host = (urlsplit(url if "//" in url else "//" + url).hostname or "").lower()
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def how_to_allow(service: str) -> str:
    if _policy.mode == "offline":
        return (f"Switch to hybrid mode and allow '{service}', or to cloud mode (PAPERSCRIPTOR_NETWORK in .env, "
                "--network on the command line, or Network on the home page).")
    return (f"Allow '{service}' (PAPERSCRIPTOR_ALLOW in .env, --allow on the command line, or Network on the home "
            "page), or switch to cloud mode.")


def blocked_message(service: str, what: str = "") -> str:
    name = SERVICES[service][0]
    return (f"{what or name} is off in {_policy.mode} mode, so nothing was sent. {how_to_allow(service)}")


def check(service: str, url: str = "", what: str = ""):
    """Raise NetworkBlocked unless the policy allows this request. A request to a model server on this computer
    (service 'remote_models' with a loopback url) is always allowed: that is local inference."""
    if service == "remote_models" and url and is_loopback(url):
        return
    if not allows(service):
        raise NetworkBlocked(blocked_message(service, what))


def check_model(model: str, is_local: bool, what: str = "") -> str | None:
    """Problem with using this model under the policy, or None. Local models need a local Ollama URL in offline
    mode (OLLAMA_URL can point at another computer)."""
    if is_local:
        if is_loopback(config.OLLAMA_URL) or allows("remote_models"):
            return None
        host = urlsplit(config.OLLAMA_URL).hostname or config.OLLAMA_URL
        return (f"{what or model} runs on the Ollama server at {host}, which is not this computer, and "
                f"{_policy.mode} mode allows only models on this computer. Set OLLAMA_URL=http://127.0.0.1:11434 "
                f"in .env, or allow 'remote_models'.")
    if allows("remote_models"):
        return None
    return (f"{what or model} runs on OpenRouter (a cloud service), and {_policy.mode} mode allows only models on "
            f"this computer. Choose a local model (ollama/<name>). Or: {how_to_allow('remote_models')}")


def warnings() -> list[str]:
    """Things the policy can't control, shown next to the mode."""
    out = []
    if not is_loopback(config.OLLAMA_URL):
        out.append(f"OLLAMA_URL points to another computer ({urlsplit(config.OLLAMA_URL).hostname}). "
                   "Local models then send your paper to that computer.")
    if _policy.mode != "cloud":
        if shutil.which("pdflatex"):
            out.append("pdflatex is installed. MiKTeX can download missing LaTeX packages by itself; turn off "
                       "'install missing packages on-the-fly' in MiKTeX Console to keep compiling offline.")
        out.append("The editor page loads its code editor, PDF viewer and math fonts from cdnjs.cloudflare.com. "
                   "Your browser fetches them; no paper data is sent, but without internet the editor can't load them.")
    return out


def status() -> dict:
    """The effective policy, for the web page and `paperscriptor network`."""
    m = _policy.mode
    return {
        "mode": m,
        "source": _policy.source,
        "text": MODE_TEXT[m],
        "allow": sorted(_policy.allow),
        "ollama_url_local": is_loopback(config.OLLAMA_URL),
        "services": [{"id": k, "name": v[0], "destination": v[1], "data": v[2], "allowed": allows(k)}
                     for k, v in SERVICES.items()],
        "warnings": warnings(),
        "modes": list(MODES),
    }


def settings() -> dict:
    """What a run records about the policy (in inputs/settings.json)."""
    return {"mode": _policy.mode, "allow": sorted(_policy.allow)}


load_from_env()
