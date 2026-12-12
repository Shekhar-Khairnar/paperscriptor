"""Voice commands: speech to text with a local Whisper model (faster-whisper). Nothing leaves the computer.

The model is a faster-whisper (CTranslate2) folder such as Systran/faster-whisper-large-v3. WHISPER_MODEL in .env
can name one; otherwise a models/**/faster-whisper-large-v3 folder next to the app is used, then the Hugging Face
cache, then the name "large-v3" (faster-whisper then downloads it once, about 3 GB)."""

import glob
import io
import os
import subprocess
import sys
import threading
import time

from . import config, net

PACKAGES = ["faster-whisper==1.2.1", "av>=11,<16"]           # faster-whisper 1.2.1 breaks with PyAV 16+
GPU_PACKAGES = ["nvidia-cublas-cu12", "nvidia-cudnn-cu12==9.*"]  # CUDA 12 libraries CTranslate2 needs on NVIDIA GPUs
IDLE_UNLOAD = 600   # free the GPU memory after 10 minutes without a voice command
PROMPT = ("A short instruction to edit a LaTeX research paper, mentioning sections, abstract, introduction, "
          "figures, tables, citations, references, equations, results, limitations.")

_state = {"model": None, "path": "", "device": "", "last": 0.0, "installing": False, "install_log": "", "error": ""}
_lock = threading.Lock()


def installed() -> bool:
    import importlib.util
    return importlib.util.find_spec("faster_whisper") is not None


_found: dict = {}


def find_model() -> str:
    if config.WHISPER_MODEL:
        return config.WHISPER_MODEL
    if "path" not in _found:  # searching the models folder can take a moment; do it once
        _found["path"] = _search_model()
    return _found["path"]


def _search_model() -> str:
    roots = [os.path.join(os.path.dirname(config.HOME), "models"), os.path.join(config.HOME, "models")]
    found = []
    for root in roots:
        found += glob.glob(os.path.join(root, "**", "*faster-whisper-large-v3"), recursive=True)
    hub = os.environ.get("HF_HUB_CACHE") or os.path.join(os.environ.get("HF_HOME") or
                                                         os.path.join(os.path.expanduser("~"), ".cache", "huggingface"), "hub")
    found += glob.glob(os.path.join(hub, "models--Systran--faster-whisper-large-v3", "snapshots", "*"))
    found = [f for f in found if os.path.isfile(os.path.join(f, "model.bin"))]
    return found[0] if found else "large-v3"


def _cuda_dlls():
    """pip puts the CUDA 12 cuBLAS / cuDNN DLLs under site-packages/nvidia/*/bin; Windows must be told where.
    CTranslate2 loads cuBLAS with the plain search order, which reads PATH, so add_dll_directory alone isn't enough."""
    if sys.platform != "win32":
        return
    dirs = glob.glob(os.path.join(sys.prefix, "Lib", "site-packages", "nvidia", "*", "bin"))
    path = os.environ.get("PATH", "")
    missing = [d for d in dirs if d.lower() not in path.lower()]
    if missing:
        os.environ["PATH"] = os.pathsep.join(missing + [path])
    for d in dirs:
        try:
            os.add_dll_directory(d)
        except (OSError, AttributeError):
            pass


def _gpu_failed(e: Exception) -> bool:
    msg = str(e).lower()
    return any(w in msg for w in ("memory", "cuda", "cublas", "cudnn", ".dll", "device"))


def _load(device: str):
    _cuda_dlls()  # before CTranslate2 is imported
    from faster_whisper import WhisperModel
    path = find_model()
    local_only = not net.allows("downloads")  # a model name alone would make faster-whisper download it
    try:
        if device == "cuda":
            model = WhisperModel(path, device="cuda", compute_type="int8_float16", local_files_only=local_only)
        else:
            model = WhisperModel(path, device="cpu", compute_type="int8", local_files_only=local_only)
    except Exception as e:
        if local_only and not os.path.isdir(path):
            raise RuntimeError(f"No Whisper model was found on this computer, and {net.blocked_message('downloads')} "
                               "Set WHISPER_MODEL in .env to a faster-whisper model folder.") from e
        raise
    _state.update(model=model, path=path, device=device)
    return model


def _free_gpu_gib() -> float:
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=memory.free", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=5).stdout
        return int(out.strip().splitlines()[0]) / 1024
    except Exception:
        return 0.0


def _model():
    """On the GPU when about 3 GiB are free (half a second per command). With a local LLM filling the GPU, Whisper
    squeezed in beside it takes 20-30 s, while the processor takes about 10 s, so it uses the processor then."""
    if _state["model"] is None:
        try:
            if _free_gpu_gib() < 3:
                raise RuntimeError("not enough free GPU memory")
            _load("cuda")
        except Exception:  # no NVIDIA GPU, missing CUDA libraries, or the GPU is busy
            _load("cpu")
    return _state["model"]


def transcribe(audio: bytes, language: str = "") -> dict:
    """Speech (any format the browser records: webm/opus, ogg, wav) to text."""
    if not installed():
        raise RuntimeError("Voice input isn't set up yet.")
    from faster_whisper.audio import decode_audio
    with _lock:
        t0 = time.time()
        samples = decode_audio(io.BytesIO(audio))
        model = _model()
        try:
            segments, info = model.transcribe(samples, language=language or None, beam_size=5, vad_filter=True,
                                              initial_prompt=PROMPT)
            text = " ".join(s.text.strip() for s in segments).strip()
        except RuntimeError as e:
            if _state["device"] != "cuda" or not _gpu_failed(e):
                raise
            model = _load("cpu")  # the GPU is full or its libraries are missing: finish on the processor
            segments, info = model.transcribe(samples, language=language or None, beam_size=5, vad_filter=True,
                                              initial_prompt=PROMPT)
            text = " ".join(s.text.strip() for s in segments).strip()
        _state["last"] = time.time()
        threading.Timer(IDLE_UNLOAD + 5, _unload_if_idle).start()
        return {"text": text, "language": getattr(info, "language", ""), "seconds": round(time.time() - t0, 1),
                "device": _state["device"]}


def _unload_if_idle():
    with _lock:
        if _state["model"] is not None and time.time() - _state["last"] >= IDLE_UNLOAD:
            _state.update(model=None, device="")


def status() -> dict:
    return {"installed": installed(), "installing": _state["installing"], "error": _state["error"],
            "log": _state["install_log"][-600:], "model": find_model(), "loaded": _state["model"] is not None,
            "device": _state["device"]}


def _has_nvidia() -> bool:
    from .llm import gpu_memory_gb
    return gpu_memory_gb() is not None


def install(wait: bool = False):
    """pip-install faster-whisper (plus the CUDA libraries on NVIDIA computers) into the app's own environment."""
    if _state["installing"] or installed():
        return status()
    if not net.allows("downloads"):
        _state["error"] = net.blocked_message("downloads", "Installing the voice packages")
        return status()
    pkgs = PACKAGES + (GPU_PACKAGES if _has_nvidia() else [])
    _state.update(installing=True, error="", install_log=f"Installing {', '.join(pkgs)}...\n")

    def work():
        try:
            p = subprocess.Popen([sys.executable, "-m", "pip", "install", *pkgs], stdout=subprocess.PIPE,
                                 stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
            for line in p.stdout:
                _state["install_log"] += line
            if p.wait() != 0:
                _state["error"] = "pip couldn't install the voice packages; see the log."
        except Exception as e:
            _state["error"] = f"Couldn't run pip: {e}"
        finally:
            import importlib
            importlib.invalidate_caches()
            _state["installing"] = False
    t = threading.Thread(target=work, daemon=True)
    t.start()
    if wait:
        t.join()
    return status()
