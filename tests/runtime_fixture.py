"""Small offline stand-ins. The real adapter loads the model at import time."""

import hashlib
import json
import sys
import venv
from unittest.mock import patch

import platform
import deploy
import runtime_manifest as rm


TEMPLATE = deploy.SOURCE / "manifests/granite-docling-v2-2b-r1.json"
CONFIG = rm.read_json(TEMPLATE)
MODEL = CONFIG["repo"]
REVISION = CONFIG["revision"]
PACKAGES = CONFIG["required"]
MLX_VLM = PACKAGES["mlx-vlm"]
SCRIPTS = CONFIG["scripts"]
ASSET_BYTES = {k: v["bytes"] for k, v in CONFIG["assets"].items()}


LAUNCHER = (deploy.SOURCE / "runtime/start-model.sh").read_bytes()


def prepare(case):
    directory = case.granite
    launcher = directory / "start-model.sh"
    launcher.write_bytes(LAUNCHER)
    launcher.chmod(0o700)
    # The adapter must never be imported by preflight.
    adapter = directory / "serve_granite.py"
    adapter.write_text("raise RuntimeError('adapter executed')\n")
    for mapping, overrides in [
        (SCRIPTS, {adapter.name: hashlib.sha256(adapter.read_bytes()).hexdigest()}),
        (ASSET_BYTES, {"model.safetensors": 32, "tokenizer.json": 64}),
    ]:
        mock = patch.dict(mapping, overrides)
        mock.start()
        case.addCleanup(mock.stop)

    case.snapshot = (case.cache / "models--ibm-granite--granite-docling-v2-2b"
                     / "snapshots" / REVISION)
    case.snapshot.mkdir(parents=True)
    for name, size in ASSET_BYTES.items():
        data = b'{"test":1}' if name.endswith(".json") else b"fixture"
        (case.snapshot / name).write_bytes(data.ljust(size))
    case.info = dict(repo=MODEL, revision=REVISION,
                     path=str(case.snapshot), mlx_vlm=MLX_VLM)
    (directory / "model.json").write_text(json.dumps(case.info, sort_keys=True))

    # Real activation at the permanent path with local stub packages.
    case.venv = directory / ".venv"
    venv.EnvBuilder(symlinks=True, with_pip=False).create(case.venv)
    case.site = case.venv / "lib" / ("python%d.%d" % sys.version_info[:2]) / "site-packages"
    case.site.mkdir(parents=True, exist_ok=True)
    for package, version in PACKAGES.items():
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
    mock = patch.object(rm, "host", return_value="darwin-arm64")
    mock.start()
    case.addCleanup(mock.stop)
    wheels = {k: dict(version=v, file=k.replace("-", "_") + "-" + v + "-py3-none-any.whl",
                      sha256="0" * 64) for k, v in PACKAGES.items()}
    (directory / "lock.json").write_text(json.dumps(dict(schema_version=1, wheels=wheels)))
    m = dict(CONFIG, python=platform.python_version(), lock_sha256=rm.sha(directory / "lock.json"),
             inventory_sha256=rm.inventory_digest(PACKAGES),
             assets={k: dict(bytes=v) for k, v in ASSET_BYTES.items()})
    approve(directory, m)


def approve(directory, m):
    path = directory / "runtime.json"
    path.write_text(json.dumps(m))
    deploy.write_file(directory / "staging.sha256", rm.sha(path).encode())
    deploy.write_file(directory / "approved.json",
                      json.dumps(deploy.receipt_data(directory, rm.sha(path))).encode())


def hub_blob(snapshot, name, etag, xet=None):
    """Move one synthetic asset into the Hub's local or shared store."""
    asset = snapshot / name
    repo = snapshot.parent.parent
    blob = repo / "blobs" / etag
    blob.parent.mkdir(exist_ok=True)
    target = blob
    if xet:
        target = repo.parent / "blobs" / xet[:2] / xet
        target.parent.mkdir(parents=True, exist_ok=True)
        blob.symlink_to(f"../../blobs/{xet[:2]}/{xet}")
    asset.rename(target)
    target.chmod(0o400)
    asset.symlink_to(f"../../blobs/{etag}")
    return target
