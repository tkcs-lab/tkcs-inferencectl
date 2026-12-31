"""Small offline KH16 stand-ins. The real adapter loads the model at import time."""

import hashlib
import json
import sys
import venv
from unittest.mock import patch

import granite


LAUNCHER = b'''#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
source .venv/bin/activate
export HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1
exec python -u serve_granite.py
'''


def prepare(case):
    directory = case.granite
    launcher = directory / "start-model.sh"
    launcher.write_bytes(LAUNCHER)
    launcher.chmod(0o700)
    # The adapter must never be imported by preflight.
    adapter = directory / "serve_granite.py"
    adapter.write_text("raise RuntimeError('adapter executed')\n")
    for mapping, overrides in [
        (granite.SCRIPTS, {adapter.name: hashlib.sha256(adapter.read_bytes()).hexdigest()}),
        (granite.ASSET_BYTES, {"model.safetensors": 32, "tokenizer.json": 64}),
    ]:
        mock = patch.dict(mapping, overrides)
        mock.start()
        case.addCleanup(mock.stop)

    case.snapshot = (case.cache / "models--ibm-granite--granite-docling-v2-2b"
                     / "snapshots" / granite.REVISION)
    case.snapshot.mkdir(parents=True)
    for name, size in granite.ASSET_BYTES.items():
        data = b'{"test":1}' if name.endswith(".json") else b"fixture"
        (case.snapshot / name).write_bytes(data.ljust(size))
    case.info = dict(repo=granite.MODEL, revision=granite.REVISION,
                     path=str(case.snapshot), mlx_vlm=granite.MLX_VLM)
    (directory / "model.json").write_text(json.dumps(case.info))

    # Real activation through a stable symlink, with local stub packages and metadata.
    case.venv = case.home / "original KH16" / ".venv"
    venv.EnvBuilder(symlinks=True, with_pip=False).create(case.venv)
    (directory / ".venv").symlink_to(case.venv, target_is_directory=True)
    case.site = case.venv / "lib" / ("python%d.%d" % sys.version_info[:2]) / "site-packages"
    case.site.mkdir(parents=True, exist_ok=True)
    for package, version in granite.PACKAGES.items():
        dist = case.site / (package.replace("-", "_") + "-" + version + ".dist-info")
        dist.mkdir()
        (dist / "METADATA").write_text(f"Name: {package}\nVersion: {version}\n")
    for module in ("mlx/core", "transformers", "huggingface_hub", "safetensors", "PIL/Image",
                   "mlx_vlm/__init__", "mlx_vlm/prompt_utils"):
        path = case.site / (module + ".py")
        path.parent.mkdir(exist_ok=True)
        path.write_text("")
    (case.site / "mlx_vlm/__init__.py").write_text(
        "import os\nassert os.environ['HF_HUB_OFFLINE'] == os.environ['TRANSFORMERS_OFFLINE'] == '1'\n"
        "def load(*args): raise RuntimeError('load attempted')\ngenerate = load\n")
    (case.site / "mlx_vlm/prompt_utils.py").write_text("apply_chat_template = None\n")
