"""Administrator tooling. Only prepare downloads dependencies. Never download weights."""

import argparse
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile

import runtime_manifest as rm


def pip(*args):
    # No inherited index, user site, proxies, pip configuration or startup hooks.
    env = {"PATH": "/usr/bin:/bin", "PIP_CONFIG_FILE": os.devnull,
           "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1"}
    subprocess.run([sys.executable, "-I", "-B", "-m", "pip", "--isolated",
                    "--disable-pip-version-check", "--no-cache-dir", *args],
                   env=env, stdin=subprocess.DEVNULL, check=True)


def check_python(version):
    rm.require(sys.prefix == sys.base_prefix and platform.python_version() == version
               and sys.implementation.name == "cpython",
               "run with the matching independent base CPython")


def prepare(template, inventory, scripts, output, retained=None):
    m = rm.read_json(template)
    rm.validate(m, template=True)
    data = rm.read_json(inventory)
    rm.require(set(data) == {"platform", "implementation", "python", "packages"}
               and data["platform"] == m["platform"] == rm.host()
               and data["implementation"] == m["implementation"] and data["python"] == m["python"])
    check_python(data["python"])
    pins = data["packages"]
    rm.check_pins(pins)
    rm.require(rm.inventory_digest(pins) == m["inventory_sha256"], "unapproved inventory")
    rm.require(m["required"].items() <= pins.items(), "inventory conflicts with required pins")
    output.mkdir(mode=0o700)
    for name in m["scripts"]:
        shutil.copyfile(rm.regular(scripts / name, 65536), output / name)
    check_scripts(output, m)
    wheels = output / "wheels"
    wheels.mkdir()
    if retained is None:
        pip("download", "--only-binary=:all:", "--no-deps", "--dest", str(wheels),
            *(f"{name}=={version}" for name, version in sorted(pins.items())))
    else:
        for path in retained.iterdir():
            shutil.copyfile(rm.regular(path), wheels / path.name)
    locked = {}
    for path in sorted(wheels.iterdir()):
        name = rm.wheel_name(path.name)
        rm.require(name in pins and name not in locked, "unexpected wheel")
        locked[name] = dict(version=pins[name], file=path.name, sha256=rm.sha(path))
    rm.require(locked.keys() == pins.keys(), "missing wheel")
    lock = output / "lock.json"
    lock.write_text(json.dumps(dict(schema_version=1, wheels=locked), indent=2) + "\n")
    m["lock_sha256"] = rm.sha(lock)
    manifest = output / "runtime.json"
    manifest.write_text(json.dumps(m, indent=2) + "\n")
    pin = rm.sha(manifest)
    verify(output, pin)
    return pin


def check_scripts(directory, m):
    for name, expected in m["scripts"].items():
        rm.require(rm.sha(rm.regular(directory / name, 65536)) == expected,
                   "unreviewed Granite launcher or adapter")


def verify(directory, pin):
    m, _ = rm.load(directory, pin)
    check_scripts(directory, m)
    rm.require({p.name for p in directory.iterdir()} ==
               {*m["scripts"], "runtime.json", "lock.json", "wheels"}, "unexpected bundle contents")
    wheels = directory / "wheels"
    locked = rm.read_json(directory / "lock.json", m["lock_sha256"])["wheels"]
    rm.require(not wheels.is_symlink() and wheels.is_dir()
               and set(wheels.iterdir()) == {wheels / x["file"] for x in locked.values()},
               "unexpected offline wheel inventory")
    for item in locked.values():
        rm.require(rm.sha(rm.regular(wheels / item["file"])) == item["sha256"],
                   "offline wheel hash mismatch")
    return m


def provision(directory, source, m):
    check_python(m["python"])
    base = Path(sys.executable).resolve(strict=True)
    venv = directory / ".venv"
    subprocess.run([str(base), "-I", "-m", "venv", "--without-pip", str(venv)],
                   env={"PATH": "/usr/bin:/bin"}, check=True)
    wheels = rm.read_json(directory / "lock.json", m["lock_sha256"])["wheels"]
    with tempfile.TemporaryDirectory() as temp:
        requirements = Path(temp) / "requirements.txt"
        requirements.write_text("".join(
            f"{name}=={item['version']} --hash=sha256:{item['sha256']}\n"
            for name, item in sorted(wheels.items())))
        target = ("--python", str(venv / "bin/python"))
        pip(*target, "install", "--no-index", "--only-binary=:all:", "--no-deps",
            "--require-hashes", "--find-links", (source / "wheels").resolve().as_uri(),
            "-r", str(requirements))
        pip(*target, "check")


def main():
    parser = argparse.ArgumentParser(allow_abbrev=False)
    commands = parser.add_subparsers(dest="action", required=True)
    make = commands.add_parser("prepare")
    for name in ("template", "inventory", "scripts", "output"):
        make.add_argument(name, type=Path)
    make.add_argument("--wheels", type=Path)
    check = commands.add_parser("verify")
    check.add_argument("directory", type=Path)
    check.add_argument("sha256")
    args = parser.parse_args()
    os.umask(0o077)
    try:
        if args.action == "prepare":
            print(prepare(args.template, args.inventory, args.scripts, args.output, args.wheels))
        else:
            print(verify(args.directory, args.sha256)["release"], "bundle verified")
    except (rm.Invalid, OSError, subprocess.CalledProcessError) as exc:
        sys.exit(str(exc))


if __name__ == "__main__":
    main()
