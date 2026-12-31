"""Read-only macOS observations and the three permitted launchctl operations."""

import fcntl
import hashlib
import json
import os
import plistlib
import pwd
import re
import socket
import stat
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

import granite
import runtime_manifest as rm


HOST = "192.168.121.102"
PORTS = {"ollama": 11434, "granite": 8095}
LAUNCHCTL = "/bin/launchctl"


class Refused(Exception):
    """Only fixed, non-sensitive diagnostic messages belong in this exception."""


def worker_home():
    user = pwd.getpwuid(os.getuid())
    if sys.platform != "darwin" or user.pw_name != "worker" or os.getuid() != os.geteuid():
        raise Refused("run locally on macOS as worker")
    os.umask(0o077)
    return Path(user.pw_dir)


def check_private(path, directory=False):
    info = path.lstat()
    correct_type = stat.S_ISDIR if directory else stat.S_ISREG
    if (not correct_type(info.st_mode) or info.st_uid != os.getuid()
            or info.st_mode & 0o077 or (not directory and info.st_nlink != 1)):
        raise Refused("expected private worker-owned controller files and directory")


def write_file(path, data, mode=0o600, *, replace=True):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        try:
            tmp.write(data)
            tmp.flush()
            os.fchmod(tmp.fileno(), mode)
            os.fsync(tmp.fileno())
            tmp.close()
            if replace:
                os.replace(tmp.name, path)
            else:
                # Publish a complete new agent without clobbering a competing file.
                os.link(tmp.name, path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)


class Layout:
    def __init__(self, home):
        self.home = home
        self.root = home / "Library/Application Support/TKCS/inferencectl"
        self.releases = granite.releases(home)
        self.pending = self.root / "activation.plist"
        self.current = self.root / "current"
        self.agents = {name: home / "Library/LaunchAgents" / f"name.tkcs.{name}.plist"
                       for name in PORTS}

    @contextmanager
    def lock(self, shared=False):
        try:
            granite.trusted(self.home, self.root)
        except rm.Invalid as exc:
            raise Refused(str(exc)) from None
        check_private(self.root, directory=True)
        fd = os.open(self.root / "transition.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            check_private(self.root / "transition.lock")
            try:
                fcntl.flock(fd, fcntl.LOCK_NB | (fcntl.LOCK_SH if shared else fcntl.LOCK_EX))
            except BlockingIOError:
                if not shared:
                    raise Refused("another transition or installation holds the lock")
                yield False
            else:
                yield True
        finally:
            os.close(fd)

    def installation(self):
        try:
            check_private(self.current, directory=True)
            path = self.current / "manifest.json"
            check_private(path)
            record = rm.read_json(path)
            selected = rm.release(record["selected"])
            previous = record["previous"]
            if previous is not None:
                rm.require(isinstance(previous, dict) and rm.release(previous["release"]) != selected)
                rm.digest(previous["granite"])
            return record
        except (rm.Invalid, KeyError, OSError):
            raise Refused("invalid installation record") from None

    def plist(self, name):
        path = self.agents[name]
        try:
            info = path.lstat()
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                    or info.st_mode & 0o022):
                raise Refused(f"unsafe {name} LaunchAgent permissions")
            data = path.read_bytes()
            manifest = self.installation()
            if hashlib.sha256(data).hexdigest() != manifest[name]:
                raise Refused(f"{name} LaunchAgent changed since installation")
            job = plistlib.loads(data)
            if (job["Label"] != "name.tkcs." + name or job.get("KeepAlive")
                    or job.get("RunAtLoad")):
                raise ValueError
            if name == "granite":
                if (job["WorkingDirectory"] != str(self.releases / manifest["selected"])
                        or job["EnvironmentVariables"]["HOME"] != str(self.home)):
                    raise Refused("Granite selection disagrees with installed agent")
            return job
        except (OSError, ValueError, KeyError, TypeError, plistlib.InvalidFileException):
            raise Refused(f"missing or invalid {name} LaunchAgent") from None


def validate_executable(job):
    name = job["Label"].split(".")[-1]
    executable = Path(job.get("Program", job["ProgramArguments"][0]))
    if not executable.is_absolute() or not executable.is_file() or not os.access(executable, os.X_OK):
        raise Refused(f"{name} executable missing or not executable")


def validate_runtime(job):
    validate_executable(job)
    if job["Label"] == "name.tkcs.granite":
        try:
            granite.preflight(job)
        except granite.Invalid as exc:
            raise Refused(str(exc)) from None


def run(argv, deadline=None, timeout=5):
    if deadline is not None:
        timeout = min(timeout, deadline - time.monotonic())
        if timeout <= 0:
            raise Refused("operation timed out")
    try:
        # Never pass SSH environment, proxy settings or stdin to a subprocess.
        return subprocess.run(argv, capture_output=True, stdin=subprocess.DEVNULL,
                              env={"LC_ALL": "C", "PATH": "/usr/bin:/bin:/usr/sbin:/sbin"},
                              timeout=timeout, text=True, errors="replace")
    except (OSError, subprocess.TimeoutExpired):
        raise Refused(f"{Path(argv[0]).name} unavailable or timed out") from None


def output(argv, deadline=None):
    result = run(argv, deadline)
    if result.returncode:
        raise Refused(f"{Path(argv[0]).name} failed")
    return result.stdout


def processes(deadline):
    table = {}
    for line in output(["/bin/ps", "-axww", "-o", "pid=,ppid=,command="], deadline).splitlines():
        fields = line.split(None, 2)
        if len(fields) < 2 or not all(f.isdigit() for f in fields[:2]):
            raise Refused("cannot parse process list")
        table[int(fields[0])] = (int(fields[1]), fields[2] if len(fields) == 3 else "")
    if os.getpid() not in table:
        raise Refused("incomplete process list")
    return table


# Match servers and model workers, not commands such as 'ollama list' or the CLI itself.
PATTERNS = {
    "ollama": re.compile(r"(?:^|[\s/])(?:ollama\s+(?:serve|runner)|ollama_llama_server)(?:\s|$)"),
    "granite": re.compile(r"(?:^|[\s/])(?:serve_granite\.py|start-model\.sh)(?:\s|$)"),
}


def descendants(table, pid):
    owned = {pid} if pid in table else set()
    while owned:
        children = {p for p, (parent, _) in table.items() if parent in owned}
        if children <= owned:
            break
        owned.update(children)
    return owned


def listeners(port, deadline):
    result = run(["/usr/sbin/lsof", "-nP", "-a", f"-iTCP:{port}", "-sTCP:LISTEN", "-t"], deadline)
    if result.returncode == 1 and not result.stdout and not result.stderr:
        return set()
    pids = result.stdout.split()
    if result.returncode or result.stderr or not pids or not all(p.isdigit() for p in pids):
        raise Refused("cannot identify listening processes")
    return set(map(int, pids))


def probe(name, deadline, manifest):
    """Only a refused TCP connection counts as closed. Never follow redirects."""
    port = PORTS[name]
    timeout = 1 if deadline is None else min(1, max(0, deadline - time.monotonic()))
    try:
        with socket.create_connection((HOST, port), timeout=timeout):
            pass
    except ConnectionRefusedError:
        return "closed", {}
    except OSError:
        return "unknown", {}

    route = "/api/ps" if name == "ollama" else "/healthz"
    response = run(["/usr/bin/curl", "-q", "--noproxy", "*", "--silent", "--max-time", "2",
                    "--max-filesize", "1048576", "--write-out", "\\n%{http_code}",
                    f"http://{HOST}:{port}{route}"], deadline, timeout=3)
    body, _, code = response.stdout.rpartition("\n")
    if response.returncode == 28 or code in ("502", "503", "504"):
        return "unavailable", {}
    if response.returncode or code != "200":
        return "unhealthy", {}
    try:
        data = json.loads(body, object_pairs_hook=rm.unique_fields)
    except (ValueError, RecursionError):
        data = None
    if name == "granite":
        return granite.health(data, manifest)
    if not isinstance(data, dict) or data.get("error") or not isinstance(data.get("models"), list):
        return "unhealthy", {}
    models = []
    for model in data["models"]:
        if not isinstance(model, dict) or not isinstance(model.get("name"), str):
            return "unhealthy", {}
        models.append({key: model[key] for key in ("name", "size", "size_vram", "expires_at")
                       if key in model and isinstance(model[key], (str, int))})
    return "ready", {"loaded_models": models}


class Mac:
    def __init__(self, layout):
        self.layout = layout
        self.domain = f"gui/{os.getuid()}"

    def check_enabled(self, name):
        # A persistent launchctl disable override takes precedence over plist settings.
        listing = output([LAUNCHCTL, "print-disabled", self.domain])
        label = re.escape("name.tkcs." + name)
        if re.search(rf'"{label}"\s*=>\s*(?:true|disabled|1)\b', listing):
            raise Refused(f"{name} disabled in worker GUI domain")

    def job(self, name, deadline):
        label = "name.tkcs." + name
        result = run([LAUNCHCTL, "print", f"{self.domain}/{label}"], deadline)
        if result.returncode:
            if f'Could not find service "{label}"' in result.stderr:
                return "unloaded", None
            raise Refused(f"cannot inspect {name} in worker GUI domain")
        fields = {}
        # Ignore indented sub-dictionaries (including the job's environment).
        for key, value in re.findall(r"^(?:\t|    )(path|state|pid) = (.+)$", result.stdout, re.M):
            fields[key] = value
        if fields.get("path") != str(self.layout.agents[name]) or "state" not in fields:
            raise Refused(f"unrecognized {name} job or launchctl output")
        pid = fields.get("pid")
        if pid is not None and (not pid.isdigit() or int(pid) <= 1):
            raise Refused("invalid launchd pid")
        return fields["state"], int(pid) if pid else None

    def change(self, action, name, deadline):
        target = f"{self.domain}/name.tkcs.{name}"
        args = {"bootstrap": [self.domain, str(self.layout.agents[name])],
                "bootout": [target], "kickstart": [target]}
        output([LAUNCHCTL, action, *args[action]], deadline)

    def observe(self, deadline=None, *, include_config=False):
        errors = []
        jobs = {}
        for name in PORTS:
            try:
                jobs[name] = self.job(name, deadline)
            except Refused as exc:
                errors.append(str(exc))
                jobs[name] = ("unknown", None)
        try:
            table = processes(deadline)
        except Refused as exc:
            errors.append(str(exc))
            table = {}
        try:
            with socket.socket() as sock:
                sock.bind((HOST, 0))
            local = True
        except OSError:
            local = False
            errors.append("inference IP is not local")

        # Only status needs the configured identity of a stopped Granite job.
        # A failed identity lookup can deny readiness, never erase PID evidence.
        manifest = None
        if include_config or jobs["granite"][1] is not None:
            try:
                job = self.layout.plist("granite")
                manifest, _ = granite.definition(job)
            except (Refused, granite.Invalid):
                pass
        runtimes = {}
        for name, port in PORTS.items():
            state, pid = jobs[name]
            owned = descendants(table, pid)
            matched = {p for p, (_, cmd) in table.items() if PATTERNS[name].search(cmd)}
            listening, endpoint, details = set(), "unknown", {}
            try:
                listening = listeners(port, deadline)
                if local:
                    endpoint, details = probe(name, deadline, manifest)
            except Refused as exc:
                errors.append(f"{name}: {exc}")
            unmanaged = (matched | listening) - owned
            managed = bool(matched & owned)
            owned_listener = bool(listening & owned)
            # A full accept queue can time out even at TCP connect. Only an
            # independently verified live listener makes this an availability issue.
            if (local and endpoint == "unknown" and state == "running" and managed
                    and owned_listener and not unmanaged):
                endpoint = "unavailable"
            if endpoint == "unknown":
                errors.append(f"{name} endpoint state unknown")
            active = bool(pid or matched or listening or endpoint not in ("closed", "unknown")
                          or state not in ("unloaded", "not running"))
            verified = bool(state == "running" and managed and not unmanaged
                            and (endpoint == "closed" or owned_listener))
            if name == "granite":
                details = {**granite.identity_fields(manifest), **details}
                if endpoint == "ready":
                    try:
                        granite.configured_snapshot(job, manifest)
                    except (Refused, granite.Invalid):
                        details["configuration_matches"] = False
                        endpoint = "unhealthy"
                    else:
                        details["configuration_matches"] = True
            else:
                details.setdefault("loaded_models", None)
            runtime = dict(launchd_state=state, pid=pid, managed=managed,
                           ownership_verified=verified, process_pids=sorted(owned | matched),
                           listener_pids=sorted(listening), unmanaged_pids=sorted(unmanaged),
                           endpoint=endpoint, port=port, active=active,
                           healthy=verified and endpoint == "ready", **details)
            runtimes[name] = runtime
        return runtimes, errors, set(table)


def memory():
    values = {}
    for key, sysctl in (("pressure", "kern.memorystatus_vm_pressure_level"),
                        ("swap", "vm.swapusage")):
        try:
            raw = output(["/usr/sbin/sysctl", "-n", sysctl]).strip()
            values[key] = ({"1": "normal", "2": "warning", "4": "critical"}.get(raw, raw)
                           if key == "pressure" else raw)
        except Refused:
            values[key] = None
    used = re.search(r"used\s*=\s*([0-9.]+)([KMGT]?)", values["swap"] or "")
    values["swap_used_bytes"] = (round(float(used[1]) * 1024 ** " KMGT".index(used[2] or " "))
                                 if used else None)
    return values
