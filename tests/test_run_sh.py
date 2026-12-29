"""Exercise the Unix launcher with a fake interpreter and no network."""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile


def main():
    if os.name == "nt":
        return
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp) / "project with spaces"
        root.mkdir()
        shutil.copy2(Path(__file__).resolve().parents[1] / "run.sh", root)
        creator = root / "python3"
        creator.write_text('#!/bin/sh\nmkdir -p .venv/bin\ntouch .venv/bin/python\nexit 1\n')
        creator.chmod(0o755)
        result = subprocess.run(
            [root / "run.sh"], cwd=temp, env={**os.environ, "PATH": f"{root}:{os.environ['PATH']}"},
            capture_output=True, text=True,
        )
        assert result.returncode == 1
        assert "Python 3.10+ with venv" in result.stderr
        assert not (root / ".venv").exists()

        python = root / ".venv/bin/python"
        python.parent.mkdir(parents=True)
        python.write_text('#!/bin/sh\necho "$*" >> calls\n')
        python.chmod(0o755)
        subprocess.run([root / "run.sh"], cwd=temp, check=True)
        assert (root / "calls").read_text().splitlines() == [
            "-m pip install -q -r requirements.txt",
            "-m paperscriptor setup-latex",
            "-m paperscriptor serve",
        ]


if __name__ == "__main__":
    main()
