#!/usr/bin/env python3
"""Offline deployment only. Never issue launchctl mutations, run a launcher or fetch models."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import plistlib
import stat
import sys
import tempfile

from macos import Layout, Mac, Refused, check_private, validate_runtime, worker_home, write_file

SOURCE = Path(__file__).resolve().parent
OLLAMA = "/opt/homebrew/bin/ollama"
TRIGGERS = ("Sockets", "MachServices", "WatchPaths", "QueueDirectories", "StartInterval",
            "StartCalendarInterval", "LaunchEvents", "OnDemand", "OtherJobEnabled")


def managed_ollama(original):
    job = plistlib.loads(original)
    args = job.get("ProgramArguments", [])
    if (job.get("Label") != "name.tkcs.ollama" or len(args) < 2
            or job.get("Program", args[0]) != OLLAMA or args[1] != "serve"):
        raise Refused("review existing Ollama executable, arguments and label")
    if (any(key in job for key in TRIGGERS)
            or any(job.get(key) for key in ("Disabled", "LaunchOnlyOnce", "StartOnMount"))):
        raise Refused("review additional Ollama launchd triggers or disabled job")
    job.update(RunAtLoad=False, KeepAlive=False)
    return job


def render_granite(home, ollama, directory, cache):
    if not directory.is_absolute() or not cache.is_absolute():
        raise Refused("provide absolute Granite and hub cache paths")
    job = plistlib.loads((SOURCE / "deploy/name.tkcs.granite.plist").read_bytes())
    job["ProgramArguments"] = [str(directory / "start-model.sh")]
    job["WorkingDirectory"] = str(directory)
    job["EnvironmentVariables"].update(HOME=str(home), HF_HUB_CACHE=str(cache))
    for key in ("StandardOutPath", "StandardErrorPath"):
        folder = Path(ollama[key]).parent
        info = folder.lstat()
        if (not folder.is_absolute() or not stat.S_ISDIR(info.st_mode)
                or info.st_uid != os.getuid() or info.st_mode & 0o022):
            raise Refused("review worker log directory ownership and permissions")
        job[key] = str(folder / Path(job[key]).name)
    return job


def require_offline(mac):
    runtimes, errors, _ = mac.observe()
    if errors:
        raise Refused(", ".join(errors))
    if any(r["active"] or r["launchd_state"] != "unloaded" for r in runtimes.values()):
        raise Refused("maintenance requires both runtimes stopped and both jobs booted out")


def read_original(path):
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
            or info.st_nlink != 1 or info.st_mode & 0o022):
        raise Refused("unsafe existing Ollama LaunchAgent")
    return path.read_bytes(), stat.S_IMODE(info.st_mode)


def install(mac, directory, cache):
    layout = mac.layout
    current = layout.current
    path = layout.agents["ollama"]
    granite_path = layout.agents["granite"]
    granite_present = os.path.lexists(granite_path)
    if granite_present and not current.exists():
        raise Refused("review competing Granite plist in LaunchAgents")
    existing, mode = read_original(path)
    if current.exists():
        check_private(current, directory=True)
        original = (current / "original.plist").read_bytes()
    else:
        original = existing
    ollama = managed_ollama(original)
    granite = render_granite(layout.home, ollama, directory, cache)
    for job in (ollama, granite):
        validate_runtime(job)

    managed = plistlib.dumps(ollama)
    granite_data = plistlib.dumps(granite)
    if existing not in (original, managed):
        raise Refused("Ollama LaunchAgent changed; reconcile manually")
    python = sys.executable
    if not os.path.isabs(python) or any(c.isspace() for c in python):
        raise Refused("use a stable absolute Python path without whitespace")
    entry = (SOURCE / "tkcs-inferencectl").read_bytes().split(b"\n", 1)[1]
    files = {
        "original.plist": original,
        "controller.py": (SOURCE / "controller.py").read_bytes(),
        "granite.py": (SOURCE / "granite.py").read_bytes(),
        "macos.py": (SOURCE / "macos.py").read_bytes(),
        "tkcs-inferencectl": f"#!{python} -I\n".encode() + entry,
    }
    manifest = dict(mode=mode, original=hashlib.sha256(original).hexdigest(),
                    ollama=hashlib.sha256(managed).hexdigest(),
                    granite=hashlib.sha256(granite_data).hexdigest(),
                    granite_path=str(granite_path))
    files["manifest.json"] = json.dumps(manifest).encode()
    if current.exists():
        if any((current / key).read_bytes() != data for key, data in files.items()):
            raise Refused("different installation present; review and uninstall before updating")
        if granite_present:
            layout.plist("granite")
            if existing == managed:
                return

    require_offline(mac)
    for name in layout.agents:
        mac.check_enabled(name)
    for key in ("StandardOutPath", "StandardErrorPath"):
        log = Path(granite[key])
        if not log.exists():
            log.touch(mode=0o600, exist_ok=False)
        check_private(log)
    if not current.exists():
        stage = Path(tempfile.mkdtemp(dir=layout.root))
        for key, data in files.items():
            write_file(stage / key, data, 0o700 if key == "tkcs-inferencectl" else 0o600)
        stage.rename(current)
    # The backup and manifest are in place before either LaunchAgent changes.
    if not granite_present:
        write_file(granite_path, granite_data, replace=False)
    if read_original(path) != (existing, mode):
        raise Refused("Ollama changed during installation")
    if existing != managed:
        write_file(path, managed, mode)


def uninstall(mac):
    layout = mac.layout
    current = layout.current
    if not current.exists():
        return
    check_private(current, directory=True)
    require_offline(mac)
    original = (current / "original.plist").read_bytes()
    manifest = json.loads((current / "manifest.json").read_bytes())
    path = layout.agents["ollama"]
    existing, _ = read_original(path)
    if (hashlib.sha256(original).hexdigest() != manifest["original"]
            or hashlib.sha256(existing).hexdigest() not in (manifest["ollama"], manifest["original"])):
        raise Refused("backup or live Ollama plist changed; reconcile manually")
    granite_path = layout.agents["granite"]
    # Earlier installations kept Granite inside current and never owned this path.
    retire_granite = (manifest.get("granite_path") == str(granite_path)
                      and os.path.lexists(granite_path))
    if retire_granite:
        layout.plist("granite")
    archive = Path(tempfile.mkdtemp(prefix="rollback-", dir=layout.root))
    if retire_granite:
        granite_path.rename(archive / granite_path.name)
    write_file(path, original, manifest["mode"])
    current.rename(archive / "retired")
    print(f"Retained private backup and history in {archive}")


def main():
    parser = argparse.ArgumentParser(allow_abbrev=False)
    commands = parser.add_subparsers(dest="action", required=True)
    for action in ("install", "check-granite"):
        add = commands.add_parser(action, allow_abbrev=False)
        add.add_argument("--granite-dir", type=Path, required=True)
        add.add_argument("--hub-cache", type=Path, required=True)
    commands.add_parser("uninstall")
    args = parser.parse_args()
    try:
        layout = Layout(worker_home())
        if args.action == "check-granite":
            data, _ = read_original(layout.agents["ollama"])
            job = render_granite(layout.home, managed_ollama(data), args.granite_dir, args.hub_cache)
            validate_runtime(job)
            print("Granite offline preflight passed")
            return 0
        if args.action == "uninstall" and not layout.root.exists():
            return 0
        layout.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        with layout.lock():
            mac = Mac(layout)
            if args.action == "install":
                install(mac, args.granite_dir, args.hub_cache)
                print(layout.current / "tkcs-inferencectl")
            else:
                uninstall(mac)
        return 0
    except Refused as exc:
        print(exc, file=sys.stderr)
    except (OSError, KeyError, ValueError, TypeError, plistlib.InvalidFileException):
        print("Review paths, permissions, backup and deployment inputs", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
