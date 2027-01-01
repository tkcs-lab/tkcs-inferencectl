"""Read-only macOS observations and the three permitted launchctl operations."""

import fcntl
import hashlib
import ipaddress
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
from typing import NamedTuple, Optional

import granite
import runtime_manifest as rm


RUNTIMES = ("ollama", "granite")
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


def validate_site(site, home):
    if not isinstance(site, dict) or set(site) != {*RUNTIMES, "hub_cache"}:
        raise Refused("missing or unexpected site settings")
    cache = site["hub_cache"]
    if (not isinstance(cache, str) or not Path(cache).is_relative_to(home)
            or ".." in Path(cache).parts or Path(cache) == home
            or str(Path(cache)) != cache or not cache.isprintable()):
        raise Refused("use a canonical Hub cache path under the worker home")
    for name in RUNTIMES:
        ep = site[name]
        if (not isinstance(ep, dict) or set(ep) != {"bind", "probe", "port"}
                or type(ep["port"]) is not int or not 1 <= ep["port"] <= 65535
                or not isinstance(ep["bind"], str) or ep["probe"] != ep["bind"]):
            raise Refused(f"invalid or ambiguous {name} endpoint")
        try:
            ip = ipaddress.IPv4Address(ep["bind"])
            if (str(ip) != ep["bind"] or ip.packed[0] == 0
                    or ip.is_multicast or ip.is_reserved or ip.is_link_local):
                raise ValueError
        except ValueError:
            raise Refused(f"expected a concrete IPv4 address for {name}") from None
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
                sock.bind((str(ip), 0))
        except OSError:
            raise Refused(f"{name} address is not local") from None
    if site["ollama"]["port"] == site["granite"]["port"]:
        raise Refused("runtime ports must be distinct")
    return site


def check_endpoint(job, name, site):
    ep = site[name]
    env = job.get("EnvironmentVariables", {})
    if name == "ollama":
        expected = {"OLLAMA_HOST": f"{ep['bind']}:{ep['port']}"}
    else:
        expected = {"TKCS_BIND": ep["bind"], "TKCS_PORT": str(ep["port"]),
                    "HF_HUB_CACHE": site["hub_cache"]}
    if not isinstance(env, dict) or not expected.items() <= env.items():
        raise Refused(f"{name} LaunchAgent disagrees with site settings")


class Layout:
    def __init__(self, home, initial_site=None):
        self.initial_site = initial_site
        self.home = home
        self.root = home / "Library/Application Support/TKCS/inferencectl"
        self.releases = granite.releases(home)
        self.pending = self.root / "activation.plist"
        self.current = self.root / "current"
        self.agents = {name: home / "Library/LaunchAgents" / f"name.tkcs.{name}.plist"
                       for name in RUNTIMES}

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

    def site(self):
        if not self.current.exists():
            return validate_site(self.initial_site, self.home)
        path = self.current / "site.json"
        try:
            check_private(path)
            site = rm.read_json(path, self.installation()["site_sha256"])
        except (OSError, KeyError, rm.Invalid):
            raise Refused("missing or changed installed site configuration") from None
        if self.initial_site is not None and site != self.initial_site:
            raise Refused("site changes require offline replacement")
        return validate_site(site, self.home)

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
            check_endpoint(job, name, self.site())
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


def bounded_timeout(deadline, timeout):
    if deadline is not None:
        timeout = min(timeout, deadline - time.monotonic())
        if timeout <= 0:
            raise Refused("operation timed out")
    return timeout


def run(argv, deadline=None, timeout=5):
    timeout = bounded_timeout(deadline, timeout)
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


class Process(NamedTuple):
    parent: int
    command: str
    started: tuple
    uid: int


def processes(deadline):
    table = {}
    columns = "pid=,ppid=,uid=,lstart=,command="
    for line in output(["/bin/ps", "-axww", "-o", columns], deadline).splitlines():
        # LC_ALL=C lstart has five fields, including the space-padded day.
        fields = line.split(None, 8)
        if (len(fields) < 8 or not all(f.isdigit() for f in fields[:3])
                or not re.fullmatch(r"[A-Za-z]{3} [A-Za-z]{3} [0-9]{1,2} [0-9:]{8} [0-9]{4}",
                                    " ".join(fields[3:8]))):
            raise Refused("cannot parse process list")
        pid, parent, uid = map(int, fields[:3])
        if pid in table:
            raise Refused("duplicate pid in process list")
        table[pid] = Process(parent, fields[8] if len(fields) == 9 else "", tuple(fields[3:8]), uid)
    if os.getpid() not in table:
        raise Refused("incomplete process list")
    return table


# Match servers and model workers, not commands such as 'ollama list' or the CLI itself.
PATTERNS = {
    "ollama": re.compile(r"(?:^|[\s/])(?:ollama\s+(?:serve|runner)|ollama_llama_server)(?:\s|$)"),
    "granite": re.compile(r"(?:^|[\s/])(?:serve_granite\.py|start-model\.sh)(?:\s|$)"),
}


# Workers count as activity but cannot establish a server identity.
SERVERS = {
    "ollama": re.compile(r"(?:^|[\s/])ollama\s+serve(?:\s|$)"),
    "granite": re.compile(r"(?:^|[\s/])serve_granite\.py(?:\s|$)"),
}


def descendants(table, pid):
    owned = {pid} if pid in table else set()
    while owned:
        children = {p for p, proc in table.items() if proc.parent in owned}
        if children <= owned:
            break
        owned.update(children)
    return owned


def listeners(ep, deadline, pid=None):
    port = ep["port"]
    scope = ["-iTCP", f"-p{pid}"] if pid else [f"-iTCP:{port}"]
    result = run(["/usr/sbin/lsof", "-nP", "-a", *scope, "-sTCP:LISTEN", "-Fpfn"], deadline)
    if result.returncode == 1 and not result.stdout and not result.stderr:
        return set()
    # Exactly one process, one descriptor and one concrete numeric listener.
    fields = result.stdout.splitlines()
    if (result.returncode or result.stderr or len(fields) != 3
            or not re.fullmatch(r"p[1-9][0-9]*", fields[0])
            or (pid and fields[0] != f"p{pid}")
            or not re.fullmatch(r"f[0-9]+", fields[1])
            or fields[2] != f"n{ep['bind']}:{port}"):
        raise Refused("unexpected or ambiguous listening socket")
    return {int(fields[0][1:])}


def probe(name, ep, deadline, manifest):
    """Only a refused TCP connection counts as closed. Never follow redirects."""
    host, port = ep["probe"], ep["port"]
    timeout = bounded_timeout(deadline, 1)
    try:
        with socket.create_connection((host, port), timeout=timeout):
            pass
    except ConnectionRefusedError:
        return "closed", {}
    except OSError:
        return "unknown", {}

    route = "/api/ps" if name == "ollama" else "/healthz"
    response = run(["/usr/bin/curl", "-q", "--noproxy", "*", "--silent", "--max-time", "2",
                    "--max-filesize", "1048576", "--write-out", "\\n%{http_code}",
                    f"http://{host}:{port}{route}"], deadline, timeout=3)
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


class Job(NamedTuple):
    state: str
    pid: Optional[int] = None
    runs: Optional[int] = None
    exit_code: Optional[int] = None


def parse_job(text, path):
    """Select direct service fields. Never search nested environments or coalitions."""
    lines = text.strip("\n").split("\n")
    if len(lines) < 3 or not lines[0].endswith(" = {") or lines[-1] != "}":
        raise Refused("incomplete launchd service dictionary")
    fields = {}
    indent = None
    nested = False
    for line in lines[1:-1]:
        if not line.strip():
            continue
        row = line.lstrip(" \t")
        prefix = line[:len(line) - len(row)]
        if indent is None:
            indent = prefix
        if nested:
            if line == indent + "}":
                nested = False
            continue
        if not indent or prefix != indent or row == "}":
            raise Refused("ambiguous launchd indentation")
        nested = row.endswith(" = {")
        match = re.match(r"(path|state|pid|runs|last exit code)(?=\s|=|$)", row)
        if not match:
            continue
        key = match[1]
        value = row[len(key) + 3:] if row.startswith(key + " = ") else ""
        if key in ("runs", "last exit code"):
            # Malformed or repeated counters supply no evidence, even if identical.
            fields[key] = value if key not in fields else None
        elif key in fields or not value.strip() or nested:
            raise Refused("ambiguous launchd service field")
        else:
            fields[key] = value
    if nested or fields.get("path") != str(path) or "state" not in fields:
        raise Refused("unrecognized launchd job or output")
    # Only a missing service can produce our internal absence sentinel.
    if fields["state"] == "unloaded":
        raise Refused("contradictory launchd registration")
    pid = fields.get("pid")
    if pid is not None and (not re.fullmatch(r"[1-9][0-9]{0,9}", pid) or not 1 < int(pid) <= 2147483647):
        raise Refused("invalid launchd pid")

    def number(key):
        value = fields.get(key)
        return int(value) if value and re.fullmatch(r"0|[1-9][0-9]{0,9}", value) else None

    return Job(fields["state"], int(pid) if pid else None, number("runs"), number("last exit code"))


def bounded_state(value):
    """Bound before JSON encoding. Never truncate values used for decisions."""
    return value if len(value) <= 96 else value[:93] + "..."


def state_text(value):
    value = bounded_state(value)
    return value if re.fullmatch(r"[a-zA-Z0-9 _.-]+", value) else json.dumps(value)


def launch_proxy(command, name):
    # This is the command of the registered PID, independent of launchd's state text.
    parts = command.split()
    return (bool(parts) and parts[0] in ("xpcproxy", "/usr/libexec/xpcproxy")
            and parts[1:] in ([], ["name.tkcs." + name]))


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
                return Job("unloaded")
            raise Refused(f"cannot inspect {name} in worker GUI domain")
        return parse_job(result.stdout, self.layout.agents[name])

    def change(self, action, name, deadline):
        target = f"{self.domain}/name.tkcs.{name}"
        args = {"bootstrap": [self.domain, str(self.layout.agents[name])],
                "bootout": [target], "kickstart": [target]}
        output([LAUNCHCTL, action, *args[action]], deadline)

    def ownership(self, deadline, errors, starting=None, *, closing=False):
        """Read both trees and sockets. Reverse the order after startup probes."""
        try:
            site = self.layout.site()
        except Refused as exc:
            site = None
            errors.append(str(exc))

        def jobs():
            result = {}
            for name in RUNTIMES:
                try:
                    result[name] = self.job(name, deadline)
                except Refused as exc:
                    errors.append(str(exc))
                    result[name] = Job("unknown")
            return result

        def sockets(name, pid=None):
            if site:
                try:
                    return listeners(site[name], deadline, pid)
                except Refused as exc:
                    errors.append(f"{name}: {exc}")
            return None

        if closing:
            ports = {name: sockets(name) for name in RUNTIMES}
        else:
            labels = jobs()
        try:
            table = processes(deadline)
        except Refused as exc:
            errors.append(str(exc))
            table = {}
        if closing:
            labels = jobs()

        runtimes = {}
        for name, job in labels.items():
            state, pid = job.state, job.pid
            ep = site[name] if site else {}
            owned = descendants(table, pid)
            matched = {p for p, proc in table.items() if PATTERNS[name].search(proc.command)}
            root = table.get(pid)
            servers = {p for p in owned & matched if SERVERS[name].search(table[p].command)}
            roots = matched if name == "granite" else servers
            # The launchd PID must have no other listeners. Runner IPC is separate.
            direct = sockets(name, pid) if pid else set()
            port = ports[name] if closing else sockets(name)
            listening = port or set()
            worker = os.getuid()
            managed = bool(root and root.parent == 1 and root.uid == worker and pid in roots)
            unmanaged = (matched | listening) - owned
            # A socket may appear after ps sampled a proxy. The closing read
            # must attribute it to a worker-owned server before we can wait.
            unmanaged.update(p for p in matched & owned if table[p].uid != worker)
            inspected = port is not None and direct is not None
            active = bool(pid or matched or listening or state not in ("unloaded", "not running"))
            runtime = dict(inspected=inspected, launchd_state=state, pid=pid, managed=managed,
                           ownership_verified=(inspected and state == "running" and managed
                                                  and not unmanaged and listening <= servers),
                           process_pids=sorted(owned | matched), listener_pids=sorted(listening),
                           unmanaged_pids=sorted(unmanaged), port=ep.get("port"), active=active,
                           bind=ep.get("bind"), probe=ep.get("probe"))
            if starting == name:
                # Private startup evidence. Never expose commands or augment status v1.
                runtime["started"] = root.started if root else None
                runtime["generation"] = (pid, root.started) if managed else None
                runtime["proxy"] = bool(root and root.parent == 1 and not (owned & matched)
                                        and launch_proxy(root.command, name))
                runtime["seen_listeners"] = listening | (direct or set())
                runtime["exited"] = (state == "not running" and pid is None and not matched
                                     and not listening and job.runs == 1
                                     and job.exit_code is not None and job.exit_code <= 255)
                runtime["owned"] = owned
                runtime["servers"] = {(p, table[p].started) for p in servers}
                runtime["sockets_agree"] = direct == (listening & {pid})
            runtimes[name] = runtime
        return runtimes, set(table)

    def observe(self, deadline=None, *, include_config=False, starting=None):
        errors = []
        runtimes, pids = self.ownership(deadline, errors, starting)
        # A failed identity lookup can deny readiness, never erase PID evidence.
        manifest = None
        if include_config or starting == "granite" or runtimes["granite"]["pid"] is not None:
            try:
                job = self.layout.plist("granite")
                manifest, _ = granite.definition(job)
            except (Refused, granite.Invalid):
                if starting == "granite":
                    errors.append("cannot verify Granite configuration during startup")
        for name, runtime in runtimes.items():
            endpoint, details = "unknown", {}
            if runtime.pop("inspected"):
                try:
                    endpoint, details = probe(name, runtime, deadline, manifest)
                except Refused as exc:
                    errors.append(f"{name}: {exc}")
            listening = runtime["listener_pids"]
            if endpoint == "unknown":
                if runtime["ownership_verified"] and listening:
                    endpoint = "unavailable"
                elif starting != name:
                    errors.append(f"{name} endpoint state unknown")
            runtime["active"] |= endpoint not in ("closed", "unknown")
            runtime["ownership_verified"] &= endpoint == "closed" or bool(listening)
            if name == "granite":
                details = {**granite.identity_fields(manifest), **details}
                if endpoint == "ready" or (starting == name and manifest is not None):
                    try:
                        granite.configured_snapshot(job, manifest)
                    except (Refused, granite.Invalid):
                        details["configuration_matches"] = False
                        endpoint = "unhealthy"
                    else:
                        details["configuration_matches"] = True
            else:
                details.setdefault("loaded_models", None)
            runtime.update(endpoint=endpoint, healthy=runtime["ownership_verified"] and endpoint == "ready",
                           **details)
        return runtimes, errors, pids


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
