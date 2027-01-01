#!/usr/bin/env python3
"""Offline deployment only. Never issue launchctl mutations, run a launcher or fetch models."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import plistlib
import shutil
import stat
import subprocess
import sys
import tempfile

import bundle
import controller
import granite as adapter
import runtime_manifest as rm

from macos import (Layout, Mac, Refused, check_endpoint, check_private, validate_runtime,
                   worker_home, write_file)

SOURCE = Path(__file__).resolve().parent
TRIGGERS = ("Sockets", "MachServices", "WatchPaths", "QueueDirectories", "StartInterval",
            "StartCalendarInterval", "LaunchEvents", "OnDemand", "OtherJobEnabled")


def managed_ollama(original, site):
    job = plistlib.loads(original)
    args = job.get("ProgramArguments", [])
    if (job.get("Label") != "name.tkcs.ollama" or not isinstance(args, list) or len(args) != 2
            or not isinstance(args[0], str) or not Path(args[0]).is_absolute()
            or Path(args[0]).name != "ollama" or job.get("Program", args[0]) != args[0]
            or args[1] != "serve"):
        raise Refused("review existing Ollama executable, arguments and label")
    if (any(key in job for key in TRIGGERS)
            or any(job.get(key) for key in ("Disabled", "LaunchOnlyOnce", "StartOnMount"))):
        raise Refused("review additional Ollama launchd triggers or disabled job")
    check_endpoint(job, "ollama", site)
    job.update(RunAtLoad=False, KeepAlive=False)
    return job


def render_granite(home, ollama, directory, site, pin=None):
    cache = Path(site["hub_cache"])
    ep = site["granite"]
    if directory != adapter.releases(home) / rm.release(directory.name):
        raise Refused("use the worker Granite releases and shared Hub cache")
    adapter.trusted(home, directory)
    check_private(directory, directory=True)
    if pin is None:
        receipt = directory / "approved.json"
        check_private(receipt)
        approval = rm.read_json(receipt)
        pin = approval["sha256"]
        rm.require(approval == receipt_data(directory, pin), "staged activation or interpreter changed")
    if not directory.is_absolute() or not cache.is_absolute():
        raise Refused("provide absolute Granite and hub cache paths")
    job = plistlib.loads((SOURCE / "deploy/name.tkcs.granite.plist").read_bytes())
    job["ProgramArguments"] = [str(directory / "start-model.sh")]
    job["WorkingDirectory"] = str(directory)
    job["EnvironmentVariables"].update(HOME=str(home), HF_HUB_CACHE=str(cache),
                                       TKCS_BIND=ep["bind"], TKCS_PORT=str(ep["port"]),
                                       TKCS_RUNTIME_SHA256=rm.digest(pin),
                                       **adapter.environment_pins(directory))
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


def receipt_data(directory, pin):
    return dict(sha256=rm.digest(pin), **adapter.environment_pins(directory))


def candidate(layout, directory, pin=None):
    data, _ = read_original(layout.agents["ollama"])
    site = layout.site()
    job = render_granite(layout.home, managed_ollama(data, site), directory, site, pin)
    validate_runtime(job)
    return job


def stage(layout, source, pin):
    site = layout.site()
    managed_ollama(read_original(layout.agents["ollama"])[0], site)
    m = bundle.verify(source, pin)
    directory = layout.releases / m["release"]
    for folder in (layout.releases.parent, layout.releases):
        folder.mkdir(mode=0o700, exist_ok=True)
        adapter.trusted(layout.home, folder)
    bundle.check_python(m["python"])
    independent_python(layout.home)
    directory.mkdir(mode=0o700)  # No overwrite, resume or relocation of a partial venv.
    write_file(directory / "staging.sha256", pin.encode())
    for name in (*m["scripts"], "runtime.json", "lock.json"):
        write_file(directory / name, (source / name).read_bytes(),
                   0o700 if name == "start-model.sh" else 0o600)
    rm.load(directory, pin)
    write_file(directory / "model.json", adapter.model_bytes(Path(site["hub_cache"]), m))
    bundle.provision(directory, source, m)
    candidate(layout, directory, pin)
    write_file(directory / "approved.json", json.dumps(receipt_data(directory, pin)).encode())
    return directory


def independent_python(home):
    executable = Path(sys.executable)
    root = adapter.releases(home)
    if (sys.prefix != sys.base_prefix or executable.is_relative_to(root)
            or executable.resolve().is_relative_to(root.resolve())
            or Path(sys.prefix).resolve().is_relative_to(root.resolve())):
        raise Refused("use a permanent base Python outside Granite releases")


def install(mac, directory):
    independent_python(mac.layout.home)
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
    site = layout.site()
    ollama = managed_ollama(original, site)
    granite = render_granite(layout.home, ollama, directory, site)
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
        "site.json": json.dumps(site, sort_keys=True).encode(),
        "controller.py": (SOURCE / "controller.py").read_bytes(),
        "granite.py": (SOURCE / "granite.py").read_bytes(),
        "runtime_manifest.py": (SOURCE / "runtime_manifest.py").read_bytes(),
        "macos.py": (SOURCE / "macos.py").read_bytes(),
        "tkcs-inferencectl": f"#!{python} -I\n".encode() + entry,
    }
    manifest = dict(site_sha256=hashlib.sha256(files["site.json"]).hexdigest(),
                    mode=mode, original=hashlib.sha256(original).hexdigest(),
                    ollama=hashlib.sha256(managed).hexdigest(),
                    granite=hashlib.sha256(granite_data).hexdigest(),
                    granite_path=str(granite_path), selected=directory.name, previous=None)
    if current.exists():
        manifest["previous"] = layout.installation()["previous"]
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


def retire_for_restage(mac, source, pin, drained):
    """Retain all host-local releases as evidence before a fresh installation."""
    layout = mac.layout
    controller.no_pending(layout)
    maintenance(mac, drained)
    job = layout.plist("granite")
    selected, _ = adapter.definition(job)
    if pin != job["EnvironmentVariables"]["TKCS_RUNTIME_SHA256"]:
        raise Refused("retained bundle must match the selected Granite pin")
    adapter.trusted(layout.home, layout.releases)
    for path in (source, Path(layout.site()["hub_cache"]), Path(sys.executable)):
        if any(path.resolve().is_relative_to(root.resolve())
               for root in (layout.releases, layout.current)):
            raise Refused("keep bundle, cache and base Python outside the retired trees")
    verified = bundle.verify(source, pin)
    if verified != selected:
        raise Refused("retained bundle differs from selected release")
    bundle.check_python(verified["python"])
    maintenance(mac, drained)
    controller.Journal(layout).audit("standby", f"retire for restage {selected['release']} {pin}")
    uninstall(mac, archive_releases=True)


def uninstall(mac, *, archive_releases=False):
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
    if archive_releases:
        if not retire_granite:
            raise Refused("cannot archive releases without the installed Granite agent")
        # Rename first. An interruption leaves either the entire tree in place
        # or a recoverable archive and a controller that cannot start Granite.
        layout.releases.rename(archive / "releases")
    if retire_granite:
        granite_path.rename(archive / granite_path.name)
    write_file(path, original, manifest["mode"])
    current.rename(archive / "retired")
    print(f"Retained private backup and history in {archive}")


def maintenance(mac, drained):
    if not drained:
        raise Refused("confirm workload drain with --drained")
    state = controller.Journal(mac.layout).read(locked=True)
    if state["transition_state"] != "idle" or state["release_pids"]:
        raise Refused("reconcile the mode transition before changing packages")
    require_offline(mac)
    mac.layout.plist("ollama")


def activate(mac, release, drained):
    layout = mac.layout
    controller.no_pending(layout)
    maintenance(mac, drained)
    record = layout.installation()
    rollback = release is None
    if rollback:
        if not record["previous"]:
            raise Refused("no previous Granite package")
        release = record["previous"]["release"]
    if release == record["selected"]:
        raise Refused("Granite package already selected")
    path = layout.agents["granite"]
    layout.plist("granite")
    old = path.read_bytes()
    for module in ("controller.py", "granite.py", "runtime_manifest.py", "macos.py"):
        if (layout.current / module).read_bytes() != (SOURCE / module).read_bytes():
            raise Refused("activate using the installed controller revision")
    job = candidate(layout, layout.releases / rm.release(release))
    new = plistlib.dumps(job)
    digest = hashlib.sha256(new).hexdigest()
    previous = record["previous"]
    if previous and release == previous["release"] and digest != previous["granite"]:
        raise Refused("previous Granite package changed")
    mac.check_enabled("granite")
    maintenance(mac, drained)
    layout.plist("granite")
    audit = controller.Journal(layout)
    event = "rollback" if rollback else "activate"
    audit.audit("standby", f"{event} {release} started")
    # The installation record is the commit point. In either crash window
    # recovery can identify its exact plist without trusting a staged package.
    write_file(layout.pending, plistlib.dumps([old, new]))
    write_file(path, new)
    record.update(previous=dict(release=record["selected"], granite=record["granite"]),
                  selected=release, granite=digest)
    write_file(layout.current / "manifest.json", json.dumps(record).encode())
    layout.pending.unlink()
    audit.audit("standby", f"{event} {release} committed")


def recover_activation(mac, drained):
    layout = mac.layout
    maintenance(mac, drained)
    check_private(layout.pending)
    pair = plistlib.loads(layout.pending.read_bytes())
    path = layout.agents["granite"]
    live, _ = read_original(path)
    digest = layout.installation()["granite"]
    if not isinstance(pair, list) or len(pair) != 2 or live not in pair:
        raise Refused("review interrupted activation and live plist")
    committed, = [data for data in pair if hashlib.sha256(data).hexdigest() == digest]
    if live != committed:
        write_file(path, committed)
    layout.plist("granite")
    layout.pending.unlink()
    controller.Journal(layout).audit("standby", "activation reconciled")


def remove_release(mac, release, drained):
    layout = mac.layout
    controller.no_pending(layout)
    directory = layout.releases / rm.release(release)
    adapter.trusted(layout.home, directory)
    check_private(directory, directory=True)
    marker = directory / "staging.sha256"
    check_private(marker)
    rm.digest(marker.read_text())
    if layout.current.exists():
        maintenance(mac, drained)
        layout.plist("granite")
        record = layout.installation()
        if release in (record["selected"], (record["previous"] or {}).get("release")):
            raise Refused("cannot remove selected or rollback release")
    elif layout.agents["granite"].exists() or (directory / "approved.json").exists():
        raise Refused("only incomplete staging can be removed before installation")
    shutil.rmtree(directory)


def main():
    parser = argparse.ArgumentParser(allow_abbrev=False)
    commands = parser.add_subparsers(dest="action", required=True)
    for action in ("install", "check-granite"):
        add = commands.add_parser(action, allow_abbrev=False)
        add.add_argument("--granite-dir", type=Path, required=True)
        add.add_argument("--site", type=Path)
    commands.add_parser("uninstall")
    for action in ("stage", "retire-for-restage"):
        add = commands.add_parser(action, allow_abbrev=False)
        add.add_argument("bundle", type=Path)
        add.add_argument("sha256")
        if action == "stage":
            add.add_argument("--site", type=Path)
        else:
            add.add_argument("--drained", action="store_true", required=True)
    for action in ("activate", "rollback", "recover-activation", "remove"):
        add = commands.add_parser(action, allow_abbrev=False)
        if action in ("activate", "remove"):
            add.add_argument("release")
        add.add_argument("--drained", action="store_true", required=True)
    args = parser.parse_args()
    try:
        layout = Layout(worker_home())
        if args.action == "uninstall" and not layout.root.exists():
            return 0
        for folder in (layout.root.parent.parent, layout.root.parent, layout.root):
            adapter.trusted(layout.home, folder.parent)
            folder.mkdir(mode=0o700, exist_ok=True)
        adapter.trusted(layout.home, layout.root)
        with layout.lock():
            if getattr(args, "site", None) is not None:
                check_private(args.site)
                layout.initial_site = rm.read_json(args.site)
            mac = Mac(layout)
            if args.action != "recover-activation":
                controller.no_pending(layout)
            if args.action == "stage":
                print(stage(layout, args.bundle, args.sha256))
            elif args.action == "retire-for-restage":
                retire_for_restage(mac, args.bundle, args.sha256, args.drained)
            elif args.action == "check-granite":
                candidate(layout, args.granite_dir)
                print("Granite offline preflight passed")
            elif args.action == "install":
                install(mac, args.granite_dir)
                print(layout.current / "tkcs-inferencectl")
            elif args.action == "uninstall":
                uninstall(mac)
            elif args.action == "remove":
                remove_release(mac, args.release, args.drained)
            elif args.action == "recover-activation":
                recover_activation(mac, args.drained)
            else:
                activate(mac, getattr(args, "release", None), args.drained)
        return 0
    except (Refused, rm.Invalid) as exc:
        print(exc, file=sys.stderr)
    except (OSError, KeyError, ValueError, TypeError, RuntimeError,
            subprocess.CalledProcessError, plistlib.InvalidFileException):
        print("Review paths, permissions, backup and deployment inputs", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
