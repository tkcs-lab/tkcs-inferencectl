"""Closed Granite package format. No manifest field supplies code, argv or a path root."""

import hashlib
import json
import platform
import re
import stat
import sys


class Invalid(Exception):
    """Fixed diagnostic safe for the transition journal."""


def unique_fields(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON field")
    return result


def require(condition, message="invalid Granite runtime manifest"):
    if not condition:
        raise Invalid(message)


def matches(pattern, value):
    return isinstance(value, str) and re.fullmatch(pattern, value) is not None


def digest(value):
    require(matches("[a-f0-9]{64}", value), "invalid SHA-256 pin")
    return value


def release(value):
    require(matches(r"[a-z0-9][a-z0-9_-]{0,47}", value), "invalid Granite release")
    return value


def sha(path):
    with path.open("rb") as stream:
        return sha_stream(stream)


def sha_stream(stream):
    h = hashlib.sha256()
    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
        h.update(chunk)
    return h.hexdigest()


def regular(path, limit=None):
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1
            and (limit is None or 0 < info.st_size <= limit), "unsafe package file")
    return path


def read_json(path, expected=None):
    try:
        raw = regular(path, 1024 * 1024).read_bytes()
        if expected is not None:
            require(hashlib.sha256(raw).hexdigest() == digest(expected),
                    "Granite package digest mismatch")
        data = json.loads(raw, object_pairs_hook=unique_fields)
        require(isinstance(data, dict))
        return data
    except (OSError, ValueError, RecursionError):
        raise Invalid("unreadable Granite package JSON") from None


def check_pins(packages):
    require(isinstance(packages, dict) and 0 < len(packages) <= 1024)
    for name, version in packages.items():
        require(matches(r"[a-z0-9]+(?:-[a-z0-9]+)*", name)
                and matches(r"[0-9][A-Za-z0-9.+!_-]{0,99}", version),
                "invalid dependency pin")


def host():
    return sys.platform + "-" + platform.machine()


# These are capabilities of the installed controller, not release-specific values.
POLICY = dict(runtime="granite", platform="darwin-arm64", implementation="cpython",
              cache="worker-hf-hub-v1", health="granite-healthz-v1",
              parameters="adapter-defined-v1", ownership="exclusive-gpu")
SCRIPTS = {"start-model.sh", "serve_granite.py"}
IMPORTS = {"mlx", "mlx-vlm", "transformers", "huggingface-hub", "pillow", "safetensors"}
REQUIRED_ASSETS = {"chat_template.jinja", "config.json", "generation_config.json",
                   "model.safetensors", "model.sig", "processor_config.json",
                   "tokenizer.json", "tokenizer_config.json"}


def schema(data, fields, version=1):
    require(isinstance(data, dict) and set(data) == set(fields) | {"schema_version"}
            and type(data["schema_version"]) is int and data["schema_version"] == version,
            "unsupported or malformed Granite schema")


def validate(m, template=False):
    schema(m, set(POLICY) | {"release", "python", "lock_sha256", "required", "scripts",
                             "inventory_sha256", "repo", "revision", "assets"}, version=2)
    require(all(m[k] == v for k, v in POLICY.items()), "unsupported Granite policy")
    release(m["release"])
    require(matches(r"3\.[0-9]+\.[0-9]+", m["python"]))
    digest(m["inventory_sha256"])
    if template:
        require(m["lock_sha256"] is None)
    else:
        digest(m["lock_sha256"])
    check_pins(m["required"])
    require(IMPORTS <= m["required"].keys())
    require(isinstance(m["scripts"], dict) and set(m["scripts"]) == SCRIPTS)
    for value in m["scripts"].values():
        digest(value)
    component = r"[A-Za-z0-9][A-Za-z0-9_.-]{0,59}"
    require(matches(component + "/" + component, m["repo"])
            and "--" not in m["repo"] and ".." not in m["repo"]
            and matches("[0-9a-f]{40}", m["revision"]))
    assets = m["assets"]
    require(isinstance(assets, dict) and REQUIRED_ASSETS <= assets.keys())
    for name, spec in assets.items():
        require(matches(r"[a-z0-9][a-z0-9_.-]{0,127}", name) and ".." not in name
                and (not name.endswith(".safetensors") or name == "model.safetensors")
                and isinstance(spec, dict) and set(spec) in ({"bytes"}, {"bytes", "sha256"})
                and type(spec["bytes"]) is int and spec["bytes"] > 0)
        if "sha256" in spec:
            digest(spec["sha256"])


def wheel_name(filename):
    return re.sub(r"[._]+", "-", filename.split("-")[0].lower())


def inventory_digest(packages):
    return hashlib.sha256(json.dumps(packages, sort_keys=True).encode()).hexdigest()


def check_lock(lock, manifest):
    schema(lock, {"wheels"})
    wheels = lock["wheels"]
    require(isinstance(wheels, dict))
    pins = {}
    files = set()
    for name, item in wheels.items():
        require(isinstance(item, dict) and set(item) == {"version", "file", "sha256"})
        digest(item["sha256"])
        filename = item["file"]
        require(matches(r"[A-Za-z0-9_][A-Za-z0-9_.]*-[0-9][A-Za-z0-9_.+!]*"
                        r"(?:-[A-Za-z0-9_.]+){3,4}\.whl", filename)
                and wheel_name(filename) == name and filename.split("-")[1] == item["version"]
                and filename.lower() not in files, "invalid or conflicting wheel")
        files.add(filename.lower())
        pins[name] = item["version"]
    check_pins(pins)
    require(manifest["required"].items() <= pins.items(), "lock conflicts with required pins")
    require(inventory_digest(pins) == manifest["inventory_sha256"], "lock differs from approved inventory")
    return pins


def load(directory, expected):
    m = read_json(directory / "runtime.json", digest(expected))
    validate(m)
    require(host() == m["platform"] and sys.implementation.name == m["implementation"],
            "unsupported Granite host")
    lock = read_json(directory / "lock.json", m["lock_sha256"])
    return m, check_lock(lock, m)
