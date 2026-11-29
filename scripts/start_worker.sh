#!/usr/bin/env sh
# Worker for macOS / Linux laptops.  Usage:  ./scripts/start_worker.sh http://<dispatcher-ip>:8700 [name] [extra worker args...]
# Needs: Python 3.9+ and Ollama (https://ollama.com) running locally. Missing models are pulled once.
# CAPS=text (default; right for 4 GB laptops) or CAPS=text,image. Start Ollama with OLLAMA_NUM_PARALLEL=1 OLLAMA_MAX_LOADED_MODELS=1.
set -e
DISPATCHER="${1:?usage: start_worker.sh http://<dispatcher-ip>:8700 [name] [extra args]}"
NAME="${2:-w1}"
[ $# -ge 2 ] && shift 2 || shift 1
cd "$(dirname "$0")/.."
curl -sf http://127.0.0.1:11434/api/version >/dev/null || { echo "Ollama is not running: start it with 'OLLAMA_NUM_PARALLEL=1 ollama serve' (or the Ollama app)"; exit 1; }
exec python3 -m frankenstein.worker --dispatcher "$DISPATCHER" --name "$NAME" --pull-models --label "${LABEL:-}" --caps "${CAPS:-text}" "$@"
