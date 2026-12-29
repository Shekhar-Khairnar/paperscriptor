#!/bin/sh
set -eu

cd "$(dirname "$0")"
if [ ! -x .venv/bin/python ]; then
    echo "Creating a Python environment..."
    python3 -m venv .venv
fi

.venv/bin/python -m pip install -q -r requirements.txt
.venv/bin/python -m paperscriptor setup-latex
exec .venv/bin/python -m paperscriptor serve
