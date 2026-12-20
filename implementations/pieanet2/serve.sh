#!/bin/sh
set -eu
: "${PIEANET2_ROOT:?set the extracted P-IEANet2 bundle path}"
: "${PIEANET2_GPU:?set the allocated CUDA device index}"
: "${PIEANET2_TOKEN:?set a random token for this test session}"
: "${PIEANET2_PYTHON:?set the model environment Python path}"
adapter_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
exec "$PIEANET2_PYTHON" -m uvicorn service:app --app-dir "$adapter_dir" \
    --host 127.0.0.1 --port "${PIEANET2_PORT:-0}" --workers 1
