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
