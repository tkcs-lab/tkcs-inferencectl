"""Offline checks for the reviewed KH16 launcher and single-threaded adapter."""

import hashlib
import json
import os
from pathlib import Path
import subprocess

MODEL = "ibm-granite/granite-docling-v2-2b"
REVISION = "1188de9c73d1944d15bbd03ea8691fffe9d1ac09"
MLX_VLM = "0.8.6"
PACKAGES = {"mlx": "0.33.0", "mlx-vlm": MLX_VLM, "transformers": "5.27.1",
            "huggingface-hub": "2.8.0", "pillow": "13.0.0", "safetensors": "0.8.0"}

# These are the reviewed scripts, not the model weights. The adapter hard-codes
# MODEL and loads info['path'] at module scope, so never import it for preflight.
SCRIPTS = {
    "start-model.sh": "6e4b95affe41f676aae12955712f69f1055c4f3075ab5f53c08e1ae1a6eb7bf7",
    "serve_granite.py": "258c36f6ba4bc1c554c65a499684aa2e9f70f35678b8d1bd27f8a3b4da5bc886",
}
ASSET_BYTES = {
    "chat_template.jinja": 588, "config.json": 1798, "generation_config.json": 236,
    "model.safetensors": 5367138000, "model.sig": 8437, "processor_config.json": 789,
    "tokenizer.json": 13385514, "tokenizer_config.json": 118519,
}


class Invalid(Exception):
    """Fixed diagnostic safe for the transition journal."""


def unique_fields(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON field")
    return result


def configured_snapshot(job):
    """Check the path actually read by the adapter against the declared Hub cache."""
    directory = Path(job["WorkingDirectory"])
    env = job["EnvironmentVariables"]
    cache = Path(env["HF_HUB_CACHE"])
    if (not directory.is_absolute() or not cache.is_absolute()
            or job["ProgramArguments"] != [str(directory / "start-model.sh")]
            or env.get("HF_HUB_OFFLINE") != "1" or env.get("TRANSFORMERS_OFFLINE") != "1"):
        raise Invalid("unexpected Granite launcher or offline configuration")
    try:
        for name, digest in SCRIPTS.items():
            path = directory / name
            if (not path.is_file() or path.stat().st_size > 65536
                    or hashlib.sha256(path.read_bytes()).hexdigest() != digest):
                raise Invalid(f"missing or changed KH16 {name}")
        metadata = directory / "model.json"
        if not metadata.is_file() or metadata.stat().st_size > 65536:
            raise Invalid("missing or invalid Granite model.json")
        info = json.loads(metadata.read_bytes(), object_pairs_hook=unique_fields)
        if (not isinstance(info, dict) or info.get("repo") != MODEL
                or info.get("revision") != REVISION or info.get("mlx_vlm") != MLX_VLM
                or any(info.get(k, MODEL) != MODEL for k in ("model", "model_id", "repo_id"))
                or info.get("model_revision", REVISION) != REVISION):
            raise Invalid("unexpected Granite model.json identity")
        snapshot = cache / ("models--" + MODEL.replace("/", "--")) / "snapshots" / REVISION
        # The Hub normally symlinks individual files to blobs. Do not follow a
        # redirected snapshot directory into a different repository or revision.
        if (info.get("path") != str(snapshot) or not snapshot.is_dir()
                or snapshot.resolve(strict=True) != cache.resolve(strict=True) / snapshot.relative_to(cache)):
            raise Invalid("Granite model.json path does not match pinned cache snapshot")
        return snapshot
    except (OSError, ValueError, RuntimeError) as exc:
        raise Invalid("unreadable KH16 scripts, model.json or cache snapshot") from exc


def check_assets(snapshot):
    try:
        if set(snapshot.glob("*.safetensors")) != {snapshot / "model.safetensors"}:
            raise Invalid("unexpected weight inventory in Granite cache")
        for name, size in ASSET_BYTES.items():
            path = snapshot / name
            if not path.is_file() or path.stat().st_size != size:
                raise Invalid(f"missing or incomplete Granite cache asset {name}")
            if path.is_symlink() and path.resolve(strict=True).parent != snapshot.parent.parent.resolve() / "blobs":
                raise Invalid(f"unexpected Granite cache link for {name}")
            with path.open("rb") as stream:
                if name.endswith(".json"):
                    data = json.load(stream)
                    if not isinstance(data, dict) or not data:
                        raise Invalid(f"invalid Granite cache asset {name}")
                elif not stream.read(1):
                    raise Invalid(f"unreadable Granite cache asset {name}")
    except (OSError, ValueError, RuntimeError) as exc:
        raise Invalid("unreadable or invalid Granite cache asset") from exc


# Reproduce the launcher's activation and interpreter selection in a child
# with the LaunchAgent environment. Never source start-model.sh or run the server.
CHECK_ENV = """
import json, sys
from importlib.metadata import version
from pathlib import Path

venv = Path('.venv').resolve(strict=True)
if Path(sys.prefix).resolve() != venv or sys.prefix == sys.base_prefix:
    sys.exit(1)
packages = json.loads(sys.argv[1])
if any(version(pkg) != expected for pkg, expected in packages.items()):
    sys.exit(1)
import mlx.core, transformers, huggingface_hub, safetensors
from PIL import Image
from mlx_vlm import generate, load
from mlx_vlm.prompt_utils import apply_chat_template
print('kh16-imports-ok')
"""


def check_environment(job):
    directory = Path(job["WorkingDirectory"])
    try:
        for name in ("pyvenv.cfg", "bin/activate", "bin/python"):
            path = directory / ".venv" / name
            if not path.is_file() or not path.stat().st_size or not os.access(path, os.R_OK):
                raise Invalid(f"missing Granite .venv/{name}")
        if not os.access(directory / ".venv/bin/python", os.X_OK):
            raise Invalid("Granite virtual environment Python is not executable")
        command = ('set -euo pipefail; source .venv/bin/activate; '
                   'export HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1; exec python -B -c "$1" "$2"')
        result = subprocess.run(
            ["/usr/bin/env", "bash", "--noprofile", "--norc", "-c", command,
             "kh16-preflight", CHECK_ENV, json.dumps(PACKAGES)],
            cwd=directory, env=job["EnvironmentVariables"], stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=30)
        if result.returncode or not result.stdout.endswith(b"kh16-imports-ok\n"):
            raise Invalid("check Granite .venv activation, package versions and imports")
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise Invalid("Granite Python environment unavailable or timed out") from exc


def preflight(job):
    check_assets(configured_snapshot(job))
    check_environment(job)


def identity_fields():
    return dict(configured_model=MODEL, configured_revision=REVISION, configured_mlx_vlm=MLX_VLM,
                observed_model=None, observed_revision=None, observed_mlx_vlm=None,
                identity_matches=None, configuration_matches=None)


def health(data):
    """Accept only the KH16 response contract. Never fill in missing observations."""
    if not isinstance(data, dict):
        return "unhealthy", {"identity_matches": False}
    observed = {}
    for key in ("model", "revision", "mlx_vlm"):
        value = data.get(key)
        observed["observed_" + key] = value if isinstance(value, str) and len(value) <= 128 else None
    matches = (observed["observed_model"] == MODEL and observed["observed_revision"] == REVISION
               and observed["observed_mlx_vlm"] == MLX_VLM
               and all(data.get(k, MODEL) == MODEL for k in ("model_id", "repo", "repo_id"))
               and data.get("model_revision", REVISION) == REVISION
               and data.get("mlx_vlm_version", MLX_VLM) == MLX_VLM)
    observed["identity_matches"] = matches
    ready = (matches and data.get("status") == "ok" and not data.get("error")
             and all(data.get(key, True) is True for key in ("ready", "ok", "healthy")))
    return ("ready" if ready else "unhealthy"), observed
