"""Voice requests: finding the local Whisper model, setup and transcription endpoints (no real Whisper).
Run: python tests/test_voice.py"""
import os, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["OPENROUTER_API_KEY"] = "sk-or-test"
from fastapi.testclient import TestClient
from paperscriptor import config, server, voice

config.RUNS_DIR = tempfile.mkdtemp()
c = TestClient(server.app)

# ---- 1. the model: WHISPER_MODEL wins; else a models/**/faster-whisper-large-v3 folder next to the app ----
root = tempfile.mkdtemp()
home = os.path.join(root, "paper-orchestra"); os.makedirs(home)
turbo = os.path.join(root, "models", "speech-to-text", "x__faster-whisper-large-v3-turbo"); os.makedirs(turbo)
big = os.path.join(root, "models", "speech-to-text", "Systran__faster-whisper-large-v3"); os.makedirs(big)
for d in (turbo, big):
    open(os.path.join(d, "model.bin"), "wb").write(b"x")
empty = os.path.join(root, "models", "other", "faster-whisper-large-v3"); os.makedirs(empty)   # no model.bin: skipped
config.HOME, config.WHISPER_MODEL = home, ""
voice._found.clear()
assert voice.find_model() == big, voice.find_model()          # large-v3, not the turbo folder, not the empty one
config.WHISPER_MODEL = turbo
assert voice.find_model() == turbo
config.WHISPER_MODEL = ""
voice._found.clear()
config.HOME = tempfile.mkdtemp()
os.environ["HF_HOME"] = tempfile.mkdtemp()
assert voice.find_model() == "large-v3"                        # nothing local: faster-whisper downloads it once

# ---- 2. status and setup ----
voice.installed = lambda: False
s = c.get("/api/voice").json()
assert s["installed"] is False and s["installing"] is False and s["model"] == "large-v3", s
calls = []
voice.install = lambda wait=False: calls.append(wait) or {"installing": True}
assert c.post("/api/voice/setup").json() == {"installing": True} and calls == [False]
assert set(voice.PACKAGES) == {"faster-whisper==1.2.1", "av>=11,<16"}

# ---- 3. transcription endpoint ----
got = {}
def fake_transcribe(data, language=""):
    got.update(data=data, language=language)
    return {"text": "Shorten the abstract.", "language": "en", "seconds": 0.4, "device": "cuda"}
voice.transcribe = fake_transcribe
r = c.post("/api/voice/transcribe", files={"audio": ("voice.webm", b"\x1aE\xdf\xa3" + b"0" * 4000, "audio/webm")})
assert r.status_code == 200 and r.json()["text"] == "Shorten the abstract." and got["data"].startswith(b"\x1aE"), r.text
assert c.post("/api/voice/transcribe", files={"audio": ("voice.webm", b"", "audio/webm")}).status_code == 400
def not_ready(data, language=""):
    raise RuntimeError("Voice input isn't set up yet.")
voice.transcribe = not_ready
r = c.post("/api/voice/transcribe", files={"audio": ("v.webm", b"abc" * 1000, "audio/webm")})
assert r.status_code == 400 and "set up" in r.json()["detail"]

# ---- 4. GPU trouble falls back to the processor ----
assert voice._gpu_failed(RuntimeError("Library cublas64_12.dll is not found or cannot be loaded"))
assert voice._gpu_failed(RuntimeError("CUDA failed with error out of memory"))
assert not voice._gpu_failed(RuntimeError("Invalid input features shape"))

print("ALL VOICE TESTS PASSED")
