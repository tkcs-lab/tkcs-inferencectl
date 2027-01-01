#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
source .venv/bin/activate
export HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1
exec python -I -B -u serve_granite.py "${TKCS_BIND:?}" "${TKCS_PORT:?}"
