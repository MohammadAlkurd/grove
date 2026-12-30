#!/bin/sh
# Installs what Grove needs inside this folder. Nothing is installed system-wide.
set -eu
cd -- "$(dirname "$0")/.."
if ! python3 -c 'import sys; raise SystemExit(sys.version_info < (3, 11))' 2>/dev/null; then
    echo "Python 3.11+ is required." >&2
    exit 1
fi
missing=""
for tool in python3 node npm; do
    command -v "$tool" >/dev/null 2>&1 || missing="$missing $tool"
done
if [ -n "$missing" ]; then
    echo "Install these first:$missing" >&2
    exit 1
fi
if [ ! -f desktop/math.js ] || [ -n "$(find package-lock.json scripts/build-math.mjs desktop/math.mjs -newer desktop/math.js)" ]; then
    npm ci --silent
    node scripts/build-math.mjs
fi
if ! python3 -c 'import PySide6, cryptography, jsonschema, referencing' 2>/dev/null; then
    [ -x .venv/bin/pip ] || python3 -m venv --clear .venv
    .venv/bin/pip install --quiet -r requirements.txt
fi
[ -x .venv-mcp/bin/pip ] || python3 -m venv --clear .venv-mcp
.venv-mcp/bin/pip install --quiet -r requirements-mcp.txt
for tool in bwrap pdflatex; do
    command -v "$tool" >/dev/null 2>&1 || echo "Optional: install $tool to create PDFs."
done
echo "Done. Start Grove with ./Grove"
