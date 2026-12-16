"""Exercise actual local Ollama edits in a temporary project. Run python tests/smoke_chat.py [model]."""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from paperscriptor import llm, net, server, workspace


def main():
    net.set_mode("offline")
    installed = server.local_models()
    if len(sys.argv) > 1:
        model = "ollama/" + sys.argv[1].removeprefix("ollama/")
    else:
        model = next((m for m in sorted(installed, key=lambda m: "hf.co/" in m) if llm.is_inkling2(m)), "")
    if model not in installed:
        print("Start Ollama with Inkling 2 Mini installed or specify an installed model.")
        return 1
    print(f"Testing {model}, context {llm.num_ctx()}, tools {llm.supports_tools(model)}", flush=True)
    with tempfile.TemporaryDirectory() as run:
        paper = Path(run) / "paper"
        (paper / "sections").mkdir(parents=True)
        root = "\\documentclass{article}\n\\begin{document}\n\\input{sections/intro}\n\\input{sections/results}\n\\end{document}\n"
        (paper / "main.tex").write_text(root, encoding="utf-8")
        (paper / "sections/intro.tex").write_text("Old introduction.\n", encoding="utf-8")
        (paper / "sections/results.tex").write_text("Old findings.\n", encoding="utf-8")
        workspace.load_state(run, "main.tex")
        request = ("Edit sections/intro.tex and sections/results.tex. Replace 'Old introduction.' with "
                   "'New introduction.' and 'Old findings.' with 'New findings.' Leave main.tex untouched.")
        result = workspace.chat(run, request, "", "main.tex", model, "")
        reply = result["messages"][-1]
        print(reply["text"])
        print("Changed files", (reply.get("diff") or {}).get("files", []))
        expected = {"main.tex": root, "sections/intro.tex": "New introduction.", "sections/results.tex": "New findings."}
        if result["main"] != "main.tex" or any(
                not (paper / p).is_file() or (paper / p).read_text(encoding="utf-8").strip() != text.strip()
                for p, text in expected.items()):
            print("FAILED. The requested two-file edit was incomplete.")
            return 1
    print("PASS. Both sections changed and the main file stayed intact.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
