#!/bin/sh
# Optional standalone server for the existing BF16 download, separate from Grove.
set -eu
cd -- "$(dirname "$0")/.."
export OLLAMA_HOST=127.0.0.1:11435 OLLAMA_MODELS="$PWD/.runtime/models"
export OLLAMA_NO_CLOUD=1 OLLAMA_NUM_PARALLEL=1
exec ollama serve
