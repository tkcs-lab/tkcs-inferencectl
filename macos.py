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

HOST = "192.168.121.102"
PORTS = {"ollama": 11434, "granite": 8095}
MODEL = "ibm-granite/granite-docling-v2-2b"
REVISION = "1188de9c73d1944d15bbd03ea8691fffe9d1ac09"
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
        self.current = self.root / "current"
        self.agents = {name: home / "Library/LaunchAgents" / f"name.tkcs.{name}.plist"
                       for name in PORTS}

    @contextmanager
    def lock(self, shared=False):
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

    def plist(self, name):
        path = self.agents[name]
        try:
            info = path.lstat()
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                    or info.st_mode & 0o022):
                raise Refused(f"unsafe {name} LaunchAgent permissions")
            data = path.read_bytes()
            manifest = json.loads((self.current / "manifest.json").read_bytes())
            if hashlib.sha256(data).hexdigest() != manifest[name]:
                raise Refused(f"{name} LaunchAgent changed since installation")
            job = plistlib.loads(data)
            if (job["Label"] != "name.tkcs." + name or job.get("KeepAlive")
                    or job.get("RunAtLoad")):
                raise ValueError
            return job
        except (OSError, ValueError, KeyError, TypeError, plistlib.InvalidFileException):
            raise Refused(f"missing or invalid {name} LaunchAgent") from None


def validate_runtime(job):
    name = job["Label"].split(".")[-1]
    executable = Path(job.get("Program", job["ProgramArguments"][0]))
    if not executable.is_absolute() or not executable.is_file() or not os.access(executable, os.X_OK):
        raise Refused(f"{name} executable missing or not executable")
    if name == "granite":
        with executable.open("rb") as launcher:
            if not launcher.readline(512).startswith(b"#!/"):
                raise Refused("Granite launcher needs an absolute shebang")
        directory = Path(job["WorkingDirectory"])
        cache = Path(job["EnvironmentVariables"]["HF_HUB_CACHE"])
        snapshot = cache / ("models--" + MODEL.replace("/", "--")) / "snapshots" / REVISION
        if not (directory / "serve_granite.py").is_file():
            raise Refused("Granite adapter missing")
        if not (snapshot / "config.json").is_file() or not any(
                f.is_file() for f in snapshot.glob("*.safetensors")):
            raise Refused("Granite revision not found in local Hub cache")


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


def probe(name, deadline):
    """Only a refused TCP connection counts as closed. Never follow redirects."""
    port = PORTS[name]
    timeout = 1 if deadline is None else min(1, max(0, deadline - time.monotonic()))
    try:
        with socket.create_connection((HOST, port), timeout=timeout):
            pass
    except ConnectionRefusedError:
        return "closed", []
    except OSError:
        return "unknown", []

    route = "/api/ps" if name == "ollama" else "/healthz"
    response = run(["/usr/bin/curl", "-q", "--noproxy", "*", "--silent", "--max-time", "2",
                    "--max-filesize", "1048576", "--write-out", "\\n%{http_code}",
                    f"http://{HOST}:{port}{route}"], deadline, timeout=3)
    body, _, code = response.stdout.rpartition("\n")
    if response.returncode or code != "200":
        return "unhealthy", []
    try:
        data = json.loads(body)
    except (ValueError, RecursionError):
        data = None
    if name == "granite":
        positive = ("ok", "healthy", "ready", "up")
        if isinstance(data, dict):
            flags = [data[key] for key in ("ok", "ready", "healthy") if key in data]
            if ((not flags and "status" not in data) or any(flag is not True for flag in flags)
                    or data.get("error") or str(data.get("status", "ok")).lower() not in positive
                    or any(data.get(key, MODEL) != MODEL for key in ("model_id", "model"))
                    or any(data.get(key, REVISION) != REVISION for key in ("revision", "model_revision"))):
                return "unhealthy", []
        elif body.strip().lower() not in positive:
            return "unhealthy", []
        return "ready", []
    if not isinstance(data, dict) or data.get("error") or not isinstance(data.get("models"), list):
        return "unhealthy", []
    models = []
    for model in data["models"]:
        if not isinstance(model, dict) or not isinstance(model.get("name"), str):
            return "unhealthy", []
        models.append({key: model[key] for key in ("name", "size", "size_vram", "expires_at")
                       if key in model and isinstance(model[key], (str, int))})
    return "ready", models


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

    def observe(self, deadline=None):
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

        runtimes = {}
        for name, port in PORTS.items():
            state, pid = jobs[name]
            owned = descendants(table, pid)
            matched = {p for p, (_, cmd) in table.items() if PATTERNS[name].search(cmd)}
            listening, endpoint, models = set(), "unknown", []
            try:
                listening = listeners(port, deadline)
                if local:
                    endpoint, models = probe(name, deadline)
            except Refused as exc:
                errors.append(f"{name}: {exc}")
            if endpoint == "unknown":
                errors.append(f"{name} endpoint state unknown")
            unmanaged = (matched | listening) - owned
            active = bool(pid or matched or listening or endpoint in ("ready", "unhealthy")
                          or state not in ("unloaded", "not running"))
            managed = bool(matched & owned)
            healthy = bool(state == "running" and managed and listening & owned
                           and not unmanaged and endpoint == "ready")
            runtime = dict(launchd_state=state, pid=pid, managed=managed,
                           process_pids=sorted(owned | matched),
                           listener_pids=sorted(listening), unmanaged_pids=sorted(unmanaged),
                           endpoint=endpoint, port=port, active=active, healthy=healthy)
            if name == "ollama":
                runtime["loaded_models"] = models if endpoint == "ready" else None
            else:
                runtime.update(configured_model=MODEL, configured_revision=REVISION)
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
