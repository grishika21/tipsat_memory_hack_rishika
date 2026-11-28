#!/bin/sh
# Runs once at image build time (with internet). Downloads the local embedding model so the
# container can run offline. BAAI/bge-small-en-v1.5, ONNX, ~130 MB, 384 dimensions.
set -e
DIR="${EMBED_MODEL_DIR:-/opt/models/bge-small-en-v1.5}"
mkdir -p "$DIR"
python - "$DIR" <<'PY'
import sys
from huggingface_hub import snapshot_download
snapshot_download(
    repo_id="BAAI/bge-small-en-v1.5",
    allow_patterns=["onnx/model.onnx", "tokenizer.json", "tokenizer_config.json",
                    "special_tokens_map.json", "config.json", "vocab.txt"],
    local_dir=sys.argv[1],
)
print("embedding model ready in", sys.argv[1])
PY
