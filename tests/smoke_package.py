"""Package smoke test: build the wheel, check that it holds every module and the web assets, and (with --install)
install it into a new virtual environment outside the repository and start the CLI from there.

Not part of run_all.py (it builds and installs). Run: python tests/smoke_package.py [--install]
--install needs network access for the dependencies; CI runs it on every push."""
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def run(cmd, **kw):
    print("$", " ".join(cmd), flush=True)
    return subprocess.run(cmd, check=True, **kw)


def main() -> int:
    work = tempfile.mkdtemp(prefix="ps-wheel-")
    leftovers = [p for p in (os.path.join(ROOT, "build"), os.path.join(ROOT, "paperscriptor.egg-info"))
                 if not os.path.exists(p)]  # setuptools builds in the tree; remove only what this run creates
    try:
        run([sys.executable, "-m", "pip", "wheel", "--no-deps", "-q", "-w", work, ROOT])
    finally:
        for p in leftovers:
            shutil.rmtree(p, ignore_errors=True)
    wheel = next(os.path.join(work, f) for f in os.listdir(work) if f.endswith(".whl"))
    names = set(zipfile.ZipFile(wheel).namelist())

    expected = set()
    for root, dirs, files in os.walk(os.path.join(ROOT, "paperscriptor")):
        dirs[:] = [d for d in dirs if d != "__pycache__"]
        for f in files:
            if f.endswith((".py", ".html", ".css", ".js", ".tex", ".sty", ".cls", ".bst", ".md", ".bib", ".fd", ".otf", ".ttf", ".txt")):
                expected.add(os.path.relpath(os.path.join(root, f), ROOT).replace("\\", "/"))
    missing = sorted(expected - names)
    if missing:
        print("The wheel is missing:\n  " + "\n  ".join(missing))
        return 1
    print(f"wheel has all {len(expected)} package files: {os.path.basename(wheel)}")

    if "--install" in sys.argv:
        env_dir = os.path.join(tempfile.mkdtemp(prefix="ps-venv-"), "venv")
        run([sys.executable, "-m", "venv", env_dir])
        py = os.path.join(env_dir, "Scripts" if os.name == "nt" else "bin", "python")
        run([py, "-m", "pip", "install", "-q", wheel])
        outside = tempfile.mkdtemp(prefix="ps-cwd-")  # not the repository, so the installed copy is the one used
        env = {**os.environ, "PAPERSCRIPTOR_HOME": outside}
        run([py, "-m", "paperscriptor", "--help"], cwd=outside, env=env, stdout=subprocess.DEVNULL)
        run([py, "-m", "paperscriptor", "--offline", "network"], cwd=outside, env=env)
        check = ("import os, paperscriptor, paperscriptor.config as c; "
                 "assert 'site-packages' in paperscriptor.__file__, paperscriptor.__file__; "
                 "assert os.path.exists(os.path.join(c.STATIC_DIR, 'index.html')); "
                 "assert os.path.exists(os.path.join(c.STATIC_DIR, 'js', 'app.js')); "
                 "assert os.path.exists(os.path.join(c.TEMPLATES_DIR, 'iclr2025', 'template.tex')); "
                 "from paperscriptor import server; print('installed package works')")
        run([py, "-c", check], cwd=outside, env=env)
    print("PACKAGE SMOKE TEST PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
