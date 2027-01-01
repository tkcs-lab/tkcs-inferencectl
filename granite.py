"""Granite adapter checks. Never import the adapter or load the model here."""

import json
import os
import platform
from pathlib import Path
import re
import stat
import subprocess
import sys

from runtime_manifest import Invalid, load, regular, release, require, sha, sha_stream


def releases(home):
    return home / "Library/Application Support/TKCS/granite/releases"


def snapshot_path(cache, m):
    return cache / ("models--" + m["repo"].replace("/", "--")) / "snapshots" / m["revision"]


def model_bytes(cache, m):
    model, revision, mlx = identity(m)
    return json.dumps(dict(repo=model, revision=revision, path=str(snapshot_path(cache, m)),
                           mlx_vlm=mlx), sort_keys=True).encode()


def trusted(home, path, message="unsafe Granite directory"):
    """No redirection below the account home. Check every ancestor before writing."""
    for part in path.relative_to(home).parts:
        require(part != "..", "unsafe Granite path")
        home = home / part
        info = home.lstat()
        require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid()
                and not info.st_mode & 0o022, message)


def definition(job):
    try:
        env = job["EnvironmentVariables"]
        home = Path(env["HOME"])
        directory = Path(job["WorkingDirectory"])
        require(home.is_absolute() and directory == releases(home) / release(directory.name)
                and Path(env["HF_HUB_CACHE"]).is_relative_to(home)
                and ".." not in Path(env["HF_HUB_CACHE"]).parts
                and job["ProgramArguments"] == [str(directory / "start-model.sh")]
                and env.get("HF_HUB_OFFLINE") == env.get("TRANSFORMERS_OFFLINE") == "1",
                "unexpected Granite launcher or offline configuration")
        trusted(home, directory)
        require(not directory.stat().st_mode & 0o077, "expected private Granite directory")
        marker = regular(directory / "staging.sha256", 64)
        require(marker.read_bytes() == env["TKCS_RUNTIME_SHA256"].encode("ascii"),
                "staging pin disagrees with Granite agent")
        m, pins = load(directory, env["TKCS_RUNTIME_SHA256"])
        require(m["release"] == directory.name, "Granite release mismatch")
        return m, pins
    except (OSError, KeyError, TypeError, ValueError, RuntimeError) as exc:
        raise Invalid("unavailable Granite runtime package") from exc


def configured_snapshot(job, m):
    directory = Path(job["WorkingDirectory"])
    env = job["EnvironmentVariables"]
    cache = Path(env["HF_HUB_CACHE"])
    try:
        allowed = {".venv", "runtime.json", "lock.json", "model.json", "approved.json",
                   "staging.sha256", "__pycache__", *m["scripts"]}
        require(all(p.name in allowed for p in directory.iterdir()),
                "unexpected file in Granite runtime directory")
        for name, digest in m["scripts"].items():
            if sha(regular(directory / name, 65536)) != digest:
                raise Invalid(f"missing or changed Granite {name}")
        metadata = regular(directory / "model.json", 65536)
        require(metadata.read_bytes() == model_bytes(cache, m),
                "unexpected Granite model.json identity or path")
        snapshot = snapshot_path(cache, m)
        home = Path(env["HOME"])
        error = "Granite model.json path does not match pinned cache snapshot"
        trusted(home, snapshot, error)
        require(snapshot.resolve(strict=True) == home.resolve() / snapshot.relative_to(home), error)
        return snapshot
    except (OSError, ValueError, RuntimeError) as exc:
        raise Invalid("unreadable Granite scripts, model.json or cache snapshot") from exc


def cache_asset(snapshot, name):
    """Check each literal hop from the configured snapshot before accessing its target."""
    repo = snapshot.parent.parent
    cache = repo.parent
    path = snapshot / name
    info = path.lstat()
    for root in (repo, cache):
        if not stat.S_ISLNK(info.st_mode):
            break
        error = f"unexpected Granite cache link for {name}"
        require(info.st_uid == os.getuid(), error)
        target = os.readlink(path)
        leaf = os.path.basename(target)
        if root == repo:
            require(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", leaf), error)
            suffix = leaf
        else:
            # huggingface-hub 2.8.0 shards by Xet file hash, not content SHA-256.
            require(re.fullmatch(r"[0-9a-f]{64}", leaf), error)
            suffix = f"{leaf[:2]}/{leaf}"
        path = root / "blobs" / suffix
        require(target in (f"../../blobs/{suffix}", str(path)), error)
        trusted(root, path.parent, "unsafe Granite cache directory")
        info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_uid == os.getuid()
            and info.st_mode & stat.S_IRUSR and not info.st_mode & 0o022,
            f"unsafe Granite cache asset {name}")
    return path, info


def check_assets(snapshot, assets):
    try:
        # Standalone checks also start at the configured Hub root.
        cache = snapshot.parents[2]
        trusted(cache.parent, snapshot, "unsafe Granite cache directory")
        if set(snapshot.glob("*.safetensors")) != {snapshot / "model.safetensors"}:
            raise Invalid("unexpected weight inventory in Granite cache")
        for name, spec in assets.items():
            path, info = cache_asset(snapshot, name)
            with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
                opened = os.fstat(stream.fileno())
                require(os.path.samestat(info, opened) and opened.st_size == spec["bytes"],
                        f"missing or incomplete Granite cache asset {name}")
                if "sha256" in spec:
                    require(sha_stream(stream) == spec["sha256"], f"modified Granite cache asset {name}")
                    stream.seek(0)
                if name.endswith(".json"):
                    data = json.load(stream)
                    if not isinstance(data, dict) or not data:
                        raise Invalid(f"invalid Granite cache asset {name}")
                elif not stream.read(1):
                    raise Invalid(f"unreadable Granite cache asset {name}")
    except (OSError, ValueError, RuntimeError) as exc:
        raise Invalid("unreadable or invalid Granite cache asset") from exc


CHECK_ENV = """
import json, sys, platform
from importlib.metadata import distributions
from pathlib import Path
import re

venv = Path('.venv').resolve(strict=True)
if Path(sys.prefix).resolve() != venv or sys.prefix == sys.base_prefix:
    sys.exit(1)
packages, python, host = json.loads(sys.argv[1])
if (platform.python_version() != python or sys.implementation.name != 'cpython'
        or sys.platform + '-' + platform.machine() != host):
    sys.exit(1)
for dist in distributions():
    name = re.sub(r'[-_.]+', '-', dist.metadata['Name']).lower()
    if packages.pop(name) != dist.version or not Path(dist.locate_file('')).resolve().is_relative_to(venv):
        sys.exit(1)
if packages:
    sys.exit(1)
import mlx.core, transformers, huggingface_hub, safetensors
from PIL import Image
from mlx_vlm import generate, load
from mlx_vlm.prompt_utils import apply_chat_template
print('granite-imports-ok')
"""


def environment_pins(directory):
    venv = directory / ".venv"
    trusted(directory, venv / "bin")
    return dict(TKCS_ACTIVATE_SHA256=sha(regular(venv / "bin/activate", 65536)),
                TKCS_VENV_SHA256=sha(regular(venv / "pyvenv.cfg", 65536)),
                TKCS_PYTHON=str((venv / "bin/python").resolve(strict=True)))


def check_environment(job, m, pins):
    directory = Path(job["WorkingDirectory"])
    env = job["EnvironmentVariables"]
    try:
        require(environment_pins(directory).items() <= env.items(),
                "changed Granite .venv activation or interpreter")
        if not os.access(directory / ".venv/bin/python", os.X_OK):
            raise Invalid("Granite virtual environment Python is not executable")
        command = ('set -euo pipefail; source .venv/bin/activate; '
                   'export HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1; exec python -I -B -c "$1" "$2"')
        host = sys.platform + "-" + platform.machine()
        result = subprocess.run(
            ["/usr/bin/env", "bash", "--noprofile", "--norc", "-c", command,
             "granite-preflight", CHECK_ENV, json.dumps([pins, m["python"], host])],
            cwd=directory, env=env, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=30)
        if result.returncode or not result.stdout.endswith(b"granite-imports-ok\n"):
            raise Invalid("check Granite .venv activation, package versions and imports")
    except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
        raise Invalid("Granite Python environment unavailable or timed out") from exc


def preflight(job):
    m, pins = definition(job)
    check_assets(configured_snapshot(job, m), m["assets"])
    check_environment(job, m, pins)


def identity(m):
    return m["repo"], m["revision"], m["required"]["mlx-vlm"]


def aliases_match(data, model, revision, mlx):
    return (all(data.get(k, model) == model for k in ("model", "model_id", "repo", "repo_id"))
            and data.get("model_revision", revision) == revision
            and data.get("mlx_vlm_version", mlx) == mlx)


def identity_fields(m):
    model, revision, mlx = identity(m) if m else (None, None, None)
    return dict(configured_model=model, configured_revision=revision, configured_mlx_vlm=mlx,
                observed_model=None, observed_revision=None, observed_mlx_vlm=None,
                identity_matches=None, configuration_matches=None)


def health(data, m):
    """Never fill in missing observations."""
    if not isinstance(data, dict):
        return "unhealthy", {"identity_matches": False}
    observed = {}
    for key in ("model", "revision", "mlx_vlm"):
        value = data.get(key)
        observed["observed_" + key] = value if isinstance(value, str) and len(value) <= 128 else None
    matches = bool(m and tuple(observed.values()) == identity(m) and aliases_match(data, *identity(m)))
    observed["identity_matches"] = matches
    ready = (matches and data.get("status") == "ok" and not data.get("error")
             and all(data.get(key, True) is True for key in ("ready", "ok", "healthy")))
    return ("ready" if ready else "unhealthy"), observed


def inspect(job):
    """Read-only status. Do not execute package code or import MLX on a busy GPU."""
    from importlib.metadata import distributions

    result = dict(validation="failed", dependencies="unchecked", assets="unchecked")
    try:
        m, pins = definition(job)
        directory = Path(job["WorkingDirectory"])
        env = job["EnvironmentVariables"]
        result.update(runtime=m["runtime"], release=m["release"], schema_version=m["schema_version"],
                      sha256=env["TKCS_RUNTIME_SHA256"], lock_sha256=m["lock_sha256"],
                      python=m["python"], assets="failed")
        check_assets(configured_snapshot(job, m), m["assets"])
        result.update(assets="inventory_checked", dependencies="failed",
                      hashed_assets=sorted(k for k, v in m["assets"].items() if "sha256" in v))
        require(environment_pins(directory).items() <= env.items())
        require(os.access(directory / ".venv/bin/python", os.X_OK))
        python = "python" + m["python"].rsplit(".", 1)[0]
        site = directory / ".venv/lib" / python / "site-packages"
        for dist in distributions(path=[str(site)]):
            name = re.sub(r"[-_.]+", "-", dist.metadata["Name"]).lower()
            require(pins.pop(name) == dist.version)
        require(not pins)
        result.update(validation="static_checks_passed", dependencies="versions_checked")
    except (Invalid, OSError, TypeError, KeyError, ValueError, RuntimeError):
        pass
    return result
