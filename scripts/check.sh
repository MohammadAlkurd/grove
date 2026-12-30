#!/bin/sh
# Lint, build the worker and run every test with a fresh config, so local settings can't change results.
# Extra arguments go to unittest, e.g. scripts/check.sh -k Memory
set -e
cd "$(dirname "$0")/.."
PY=python3; [ -x .venv/bin/python ] && PY=.venv/bin/python
[ -f desktop/math.js ] || { echo "desktop/math.js is missing: run scripts/setup.sh"; exit 1; }
if $PY -m ruff --version >/dev/null 2>&1; then
    $PY -m ruff check --quiet --select F desktop evaluation
else
    echo "ruff is not installed, skipping lint (pip install ruff)"
fi
cargo build --quiet --locked  # the tests run target/debug/grove-chat, which cargo test doesn't rebuild
cargo test --quiet --locked
XDG_CONFIG_HOME="$(mktemp -d)"  # a failed mktemp must stop here, not fall back to the real config
export XDG_CONFIG_HOME QT_QPA_PLATFORM=offscreen QT_QUICK_BACKEND=software
trap 'rm -rf "$XDG_CONFIG_HOME"' EXIT
$PY -m unittest discover -s evaluation -t . -p 'test_*.py' "$@"
