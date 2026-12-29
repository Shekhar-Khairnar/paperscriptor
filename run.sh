#!/bin/sh
set -eu

cd "$(dirname "$0")"
if [ ! -e .venv ]; then
    echo "Creating a Python environment..."
    mkdir .venv
    if ! python3 -m venv .venv; then
        rm -rf .venv
        echo "Setup failed. PaperScriptor needs Python 3.10+ with venv." >&2
        exit 1
    fi
fi

.venv/bin/python -m pip install -q -r requirements.txt
.venv/bin/python -m paperscriptor setup-latex
exec .venv/bin/python -m paperscriptor serve
