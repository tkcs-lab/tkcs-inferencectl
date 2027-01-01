"""One-shot, manual TKCS runtime controller."""

import argparse
from datetime import datetime, timezone
import json
import os
import sys
import time

import granite
import runtime_manifest as rm

from macos import (Layout, Mac, RUNTIMES, Refused, bounded_state, check_private, memory,
                   output, state_text,
                   validate_executable, validate_runtime, worker_home, write_file)

MODES = {"coding": "ollama", "documents": "granite", "standby": None}
STOP_TIMEOUT = 60


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def active_mode(runtimes):
    """Report the verified owner independently of this sample's HTTP readiness."""
    active = [name for name, runtime in runtimes.items() if runtime["active"]]
    if len(active) > 1 or any(r["unmanaged_pids"] for r in runtimes.values()):
        return "inconsistent"
    if not active:
        return "standby"
    if not runtimes[active[0]]["ownership_verified"]:
        return "unknown"
    return "coding" if active[0] == "ollama" else "documents"


def observed(runtimes):
    owner = active_mode(runtimes)
    runtime = MODES.get(owner)
    if owner == "unknown" or (runtime and not runtimes[runtime]["healthy"]):
        return "unhealthy"
    return owner


def discover(mac, deadline=None):
    runtimes, errors, pids = mac.observe(deadline)
    if errors:
        raise Refused(", ".join(errors))
    return runtimes, pids


def no_pending(layout):
    if os.path.lexists(layout.pending):
        raise Refused("activation interrupted; use deploy.py recover-activation")


def validate_agents(layout):
    """Service identity and activation safety apply even when stopping a damaged runtime."""
    no_pending(layout)
    return {name: layout.plist(name) for name in RUNTIMES}


def recheck_start(layout, target):
    """Repeat static checks after preflight without importing the runtime again."""
    job = validate_agents(layout)[target]
    validate_executable(job)
    if target == "granite" and granite.inspect(job)["validation"] != "static_checks_passed":
        raise Refused("Granite package changed or unavailable after preflight")


class Journal:
    def __init__(self, layout):
        self.path = layout.current / "state.json"
        self.log = layout.current / "transitions.jsonl"

    def read(self, locked):
        if not self.path.exists():
            return dict(requested_mode=None, transition_state="idle", transition_timestamp=None,
                        last_transition_result=None, error=None, release_pids=[])
        check_private(self.path)
        try:
            state = json.loads(self.path.read_bytes())
            if (len(state) != 6 or state["requested_mode"] not in MODES or
                    state["transition_state"] not in ("idle", "in_progress") or
                    state["last_transition_result"] not in (None, "success", "failed") or
                    not isinstance(state["transition_timestamp"], str) or
                    not isinstance(state["release_pids"], list) or
                    not all(isinstance(p, int) for p in state["release_pids"]) or
                    not isinstance(state["error"], (str, type(None)))):
                raise ValueError
        except (ValueError, KeyError, TypeError):
            raise Refused("invalid controller state") from None
        if locked and state["transition_state"] == "in_progress":
            state.update(transition_state="interrupted", last_transition_result="interrupted",
                         error="transition interrupted; inspect both runtimes before recovery")
        return state

    def audit(self, mode, event, error=None):
        record = dict(timestamp=now(), mode=mode, event=event, error=error)
        fd = os.open(self.log, os.O_APPEND | os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "a") as stream:
            check_private(self.log)
            stream.write(json.dumps(record) + "\n")
            stream.flush()
            os.fsync(stream.fileno())

    def record(self, mode, result=None, error=None, release_pids=()):
        state = dict(requested_mode=mode, transition_timestamp=now(), release_pids=list(release_pids),
                     transition_state="idle" if result else "in_progress",
                     last_transition_result=result, error=error)
        write_file(self.path, json.dumps(state).encode())
        self.audit(mode, result or "started", error)


def orphaned(state, runtimes, pids):
    # A descendant may change its command or get reparented during bootout.
    # Carry the original PID evidence through failures and interruptions.
    pending = set(state["release_pids"]) & pids
    for runtime in runtimes.values():
        pending.difference_update(runtime["process_pids"])
    return pending


def package_status(layout, errors):
    result = dict(selected=None, rollback=None, staged=[], incomplete=[],
                  manifest=dict(validation="unchecked", dependencies="unchecked", assets="unchecked"),
                  activation_pending=os.path.lexists(layout.pending))
    if result["activation_pending"]:
        errors.append("Granite activation pending")
    try:
        record = layout.installation()
        result.update(selected=rm.release(record["selected"]),
                      rollback=(record["previous"] or {}).get("release"))
        result["manifest"] = granite.inspect(layout.plist("granite"))
        if result["manifest"]["validation"] == "failed":
            errors.append("Granite static validation failed")
        for path in sorted(layout.releases.iterdir()):
            if path.name in (result["selected"], result["rollback"]):
                continue
            try:
                rm.release(path.name)
                granite.trusted(layout.home, path)
                check_private(path / "approved.json")
                receipt = rm.read_json(path / "approved.json")
                pin = rm.digest(receipt.get("sha256"))
                rm.require(rm.regular(path / "staging.sha256", 64).read_bytes() == pin.encode())
                manifest, _ = rm.load(path, pin)
                rm.require(manifest["release"] == path.name)
                result["staged"].append(path.name)
            except (OSError, rm.Invalid, Refused):
                result["incomplete"].append(path.name)
    except (KeyError, OSError, rm.Invalid, Refused, TypeError):
        errors.append("cannot inspect Granite package selection")
    return result


def mode_availability(mac, runtimes, controller_healthy, validation):
    """Advisory only. Never run activation or imports from a status request."""
    result = {}
    for mode, target in MODES.items():
        reason = None
        if not controller_healthy:
            reason = "controller_blocked"
        elif target == "granite" and validation != "static_checks_passed":
            reason = "package_unavailable"
        elif target and runtimes[target]["active"]:
            if not runtimes[target]["healthy"]:
                reason = "runtime_unready"
        elif target:
            try:
                mac.check_enabled(target)
                validate_executable(mac.layout.plist(target))
            except (Refused, OSError):
                reason = "start_check_failed"
        drain = any(name != target and runtime["active"] for name, runtime in runtimes.items())
        result[mode] = dict(available=reason is None, reason=reason,
                            requires_drain=drain if reason is None else None)
    return result


def status(mac):
    layout = mac.layout
    with layout.lock(shared=True) as locked:
        journal = Journal(layout)
        runtimes, errors, pids = mac.observe(include_config=True)
        try:
            state = journal.read(locked)
            if orphaned(state, runtimes, pids):
                errors.append("previous runtime PIDs still present outside expected process tree")
        except (Refused, OSError):
            state = dict(requested_mode=None, transition_state="unknown",
                         transition_timestamp=None, last_transition_result=None,
                         error="cannot read controller state", release_pids=[])
        actual = "unknown" if errors else observed(runtimes)
        owner = "unknown" if errors else active_mode(runtimes)
        for name in RUNTIMES:
            try:
                layout.plist(name)
            except Refused as exc:
                errors.append(str(exc))
        # Keep package eligibility, endpoint readiness and request history out
        # of the verdict on whether lifecycle observations are trustworthy.
        controller_healthy = (locked and not errors and owner in MODES
                              and state["transition_state"] == "idle"
                              and not os.path.lexists(layout.pending))
        active = MODES.get(owner)
        active_healthy = runtimes[active]["healthy"] if active else None
        if state["error"]:
            errors.append(state["error"])
        if not locked:
            errors.append("controller busy; snapshot may be changing")
        if actual == "inconsistent":
            errors.append("both runtimes active or unmanaged processes present")
        if actual == "unhealthy":
            if runtimes["granite"]["endpoint"] == "unavailable":
                errors.append("Granite readiness unavailable during a possible page request")
            elif runtimes["granite"]["configuration_matches"] is False:
                errors.append("Granite scripts or model.json disagree with the pinned configuration")
            elif runtimes["granite"]["identity_matches"] is False:
                errors.append("Granite identity missing or inconsistent")
            else:
                errors.append("active runtime is not ready or ownership is unverified")
        if actual != state["requested_mode"]:
            errors.append("observed mode differs from requested mode")
        packages = package_status(layout, errors)
        availability = mode_availability(mac, runtimes, controller_healthy,
                                         packages["manifest"]["validation"])
        for mode, details in availability.items():
            if details["reason"] == "start_check_failed":
                errors.append(f"{mode} start checks failed")
        for runtime in runtimes.values():
            runtime["launchd_state"] = bounded_state(runtime["launchd_state"])
        return dict(schema_version=1, controller_version="18.2g", granite_packages=packages,
                    controller_healthy=controller_healthy, active_runtime_healthy=active_healthy,
                    mode_availability=availability, **state, observed_mode=actual,
                    active_mode=owner, busy=not locked,
                    runtimes=runtimes, memory=memory(), errors=errors,
                    healthy=(controller_healthy and not errors
                             and state["last_transition_result"] == "success"))


def plan(runtimes, target):
    if observed(runtimes) == "inconsistent":
        raise Refused("both runtimes active or unmanaged processes present")
    outgoing = next((name for name, r in runtimes.items() if r["active"]), None)
    if outgoing:
        job = runtimes[outgoing]
        if not job["ownership_verified"]:
            raise Refused("cannot verify launchd ownership of process and endpoint")
    if target == outgoing:
        if target and not runtimes[target]["healthy"]:
            raise Refused("runtime active but readiness unverified; retry later or drain to standby")
        return None, None
    return outgoing, target


def poll_delay(deadline):
    remaining = deadline - time.monotonic()
    if remaining > 0:
        time.sleep(min(0.5, remaining))


def wait_for_stop(mac, outgoing, old_pids, deadline, *, released=None):
    while time.monotonic() < deadline:
        runtimes, pids = discover(mac, deadline)
        if released and runtimes[released]["launchd_state"] != "unloaded":
            raise Refused("another runtime re-registered during startup")
        if any(r["active"] for name, r in runtimes.items() if name != outgoing):
            raise Refused("another runtime appeared during shutdown")
        if (runtimes[outgoing]["launchd_state"] == "unloaded"
                and runtimes[outgoing]["endpoint"] == "closed"
                and not runtimes[outgoing]["active"] and not old_pids & pids):
            return
        poll_delay(deadline)
    raise Refused(f"{outgoing} did not fully stop before timeout")


def startup_evidence(runtimes):
    """Bound and escape external state text without guessing launchd's vocabulary."""
    fields = []
    for name, runtime in runtimes.items():
        state = state_text(runtime["launchd_state"])
        owner = ("unattributed" if runtime["unmanaged_pids"] else
                 "managed" if runtime["managed"] else "unverified")
        fields.append(f"{name}(state={state} pid={runtime['pid']} owner={owner} "
                      f"listeners={runtime['listener_pids']} endpoint={runtime.get('endpoint', 'unchecked')})")
    return " ".join(fields)


class Startup:
    def __init__(self, mac, target, timeout, outgoing):
        self.mac = mac
        self.target = target
        self.other = next(name for name in RUNTIMES if name != target)
        self.outgoing = outgoing
        self.began = time.monotonic()
        self.deadline = self.began + timeout
        # A registered PID and observed birth constrain replacement immediately.
        # Neither establishes that the expected runtime has taken ownership.
        self.pid = self.started = None
        self.runtime_confirmed = False
        self.generation = None
        self.listener = None
        self.phase = "registration"
        self.kind = "unavailable"
        self.before = {}
        self.after = {}

    def failure(self, reason):
        now = time.monotonic()
        evidence = startup_evidence(self.before)
        if self.after:
            evidence += " recheck=" + startup_evidence(self.after)
        return Refused(f"{reason} [target={self.target} phase={self.phase} observation={self.kind} "
                       f"elapsed={now - self.began:.3f}s remaining={max(0, self.deadline - now):.3f}s "
                       f"outgoing={self.outgoing or 'none'} {evidence}]")

    def check_sample(self, runtimes, errors):
        if errors:
            raise Refused(", ".join(errors))
        self.kind = "unsafe"
        other = runtimes[self.other]
        if other["active"] or (self.outgoing and other["launchd_state"] != "unloaded"):
            raise Refused("another runtime appeared during startup")

    def inspect(self):
        """Return a reason to poll again, or None for verified readiness."""
        self.kind = "unavailable"
        self.after = {}
        self.before, errors, pids = self.mac.observe(self.deadline, starting=self.target)
        self.check_sample(self.before, errors)
        first = self.before[self.target]
        if first.get("identity_matches") is False or first.get("configuration_matches") is False:
            raise Refused("Granite identity or configuration inconsistent during startup")
        # A one-sided server/listener match remains provisional. Check both
        # edges for concrete replacements even when the response is discarded.
        generation, listener = self.check_identity(first, self.generation, self.listener)
        # A listener can precede its entry in ps. A PID already seen outside a
        # known tree cannot become ours just because it is later reparented.
        foreign = set(first["unmanaged_pids"])
        if first["pid"] in pids and foreign & pids:
            raise Refused(f"unmanaged {self.target} process or listener during startup")

        self.kind = "unavailable"
        self.after, _ = self.mac.ownership(self.deadline, errors, self.target, closing=True)
        self.check_sample(self.after, errors)
        last = self.after[self.target]
        generation, listener = self.check_identity(last, generation, listener)
        if last["unmanaged_pids"] or foreign - last["owned"]:
            raise Refused(f"unmanaged {self.target} process or listener during startup")
        seen = first["seen_listeners"] | last["seen_listeners"]
        if seen and (not last["generation"] or seen - {pid for pid, _ in last["servers"]}):
            raise Refused(f"cannot safely acquire {self.target} process with unidentified listener")

        if first["healthy"]:
            recheck_start(self.mac.layout, self.target)
        else:
            validate_agents(self.mac.layout)
        self.kind = "inconsistent"
        # Two matching runtime reads rule out a later proxy even if we
        # discard this response. Readiness still requires a consistent poll.
        if generation and first["generation"] == generation:
            self.runtime_confirmed = True
        if (listener and listener in first["servers"] and listener[0] in first["listener_pids"]
                and listener[0] in last["listener_pids"] and first["sockets_agree"]
                and last["sockets_agree"]):
            self.listener = listener
        for key in ("launchd_state", "pid", "generation", "listener_pids", "servers"):
            if first[key] != last[key]:
                return f"{key} changed across probe"
        if not first["sockets_agree"] or not last["sockets_agree"]:
            return "PID and port socket inspections disagree"
        if first["endpoint"] == "ready" and not first["listener_pids"]:
            return "ready without observed listener"
        # Only positive running evidence can complete acquisition. Unfamiliar
        # text cannot authorize readiness, erase identity or establish exit.
        if generation and first["launchd_state"] == "running":
            self.generation = generation
            self.phase = "readiness"
        self.kind = "unavailable"
        if first["endpoint"] == "unknown":
            return f"{self.target} endpoint state unknown"
        if not self.generation:
            return "waiting for running managed process"
        if not first["healthy"] or not last["ownership_verified"]:
            return "waiting for owned listener and readiness"
        return None

    def check_identity(self, runtime, expected, listener):
        """Keep PID/birth constraints across polls, independently of command recognition."""
        if runtime["launchd_state"] == "unloaded":
            raise Refused(f"cannot safely acquire {self.target} process: registration lost")
        pid, started = runtime["pid"], runtime["started"]
        generation = runtime["generation"]
        if (runtime["exited"] or (self.pid and pid != self.pid)
                or (self.started and started and started != self.started)
                or (self.runtime_confirmed and runtime["proxy"])
                or (expected and generation != expected)):
            raise Refused(f"{self.target} exited or ownership changed during startup")
        if started and not generation and not runtime["proxy"]:
            raise Refused(f"cannot safely acquire {self.target} process: unexpected process identity")
        self.pid = pid
        self.started = started or self.started
        if listener and (not generation or listener not in runtime["servers"]):
            raise Refused(f"{self.target} listener exited or ownership changed during startup")
        for server in runtime["servers"]:
            if server[0] in runtime["listener_pids"]:
                if listener and listener != server:
                    raise Refused(f"{self.target} listener ownership changed during startup")
                listener = server
        return generation, listener

    def run(self):
        mac, target, deadline = self.mac, self.target, self.deadline
        self.before, errors, _ = mac.observe(deadline)
        self.check_sample(self.before, errors)
        if observed(self.before) != "standby":
            raise Refused("host no longer idle before startup")
        # Never kickstart a registration inherited from login or a previous invocation.
        if self.before[target]["launchd_state"] == "not running":
            mac.change("bootout", target, deadline)
            wait_for_stop(mac, target, set(), deadline, released=self.outgoing)
        recheck_start(mac.layout, target)
        self.kind = "unavailable"
        mac.change("bootstrap", target, deadline)
        self.before, errors, _ = mac.observe(deadline)
        self.check_sample(self.before, errors)
        if observed(self.before) != "standby" or self.before[target]["launchd_state"] != "not running":
            raise Refused("unexpected state before kickstart")
        recheck_start(mac.layout, target)
        self.kind = "unavailable"
        self.phase = "kickstart"
        mac.change("kickstart", target, deadline)
        self.phase = "acquisition"
        pending = "deadline expired"
        while time.monotonic() < deadline:
            pending = self.inspect()
            if pending is None:
                if time.monotonic() < deadline:
                    return
                self.kind = "unavailable"
                pending = "late healthy sample"
                break
            poll_delay(deadline)
        raise Refused(f"{target} readiness timeout: {pending}")


def start(mac, target, timeout, outgoing=None):
    startup = Startup(mac, target, timeout, outgoing)
    try:
        startup.run()
    except Refused as exc:
        raise startup.failure(str(exc)) from None
    except OSError:
        raise startup.failure("local I/O failure") from None


def transition(mac, mode, drained=False, dry_run=False, timeout=180, recover=False):
    layout = mac.layout
    journal = Journal(layout)
    with layout.lock():
        try:
            previous = journal.read(locked=True)
            runtimes, pids = discover(mac)
            if orphaned(previous, runtimes, pids):
                raise Refused("previous runtime PIDs still present outside expected process tree")
            jobs = validate_agents(layout)
            outgoing, incoming = plan(runtimes, MODES[mode])
            if incoming:
                mac.check_enabled(incoming)
                validate_runtime(jobs[incoming])
            interrupted = previous["transition_state"] == "interrupted"
            if (not outgoing and not incoming and previous["requested_mode"] == mode
                    and previous["last_transition_result"] == "success"):
                return f"{mode} already verified"
            actions = []
            if outgoing:
                actions.append(f"stop {outgoing} and verify release (--drained required)")
            if incoming:
                if runtimes[incoming]["launchd_state"] == "not running":
                    actions.append(f"remove dormant {incoming} registration")
                actions.append(f"bootstrap and start {incoming} and verify readiness")
            if dry_run:
                prefix = "recovery requires --recover; " if interrupted else ""
                return prefix + ", ".join(actions + [f"record {mode}"])
            if interrupted and not recover:
                raise Refused("interrupted transition; inspect status and specify --recover")
            if outgoing and not drained:
                raise Refused("confirm outgoing workload drained with --drained")
            # A dependency check can take seconds. Never stop from an old PID snapshot.
            if incoming and outgoing:
                fresh, live = discover(mac)
                if (plan(fresh, incoming) != (outgoing, incoming)
                        or fresh[outgoing]["pid"] != runtimes[outgoing]["pid"]):
                    raise Refused("runtime changed during preflight")
                # Do not lose a still-live child that detached during preflight.
                prior = set(runtimes[outgoing]["process_pids"]) | set(previous["release_pids"])
                detached = (prior & live) - set(fresh[outgoing]["process_pids"])
                if detached:
                    message = "outgoing PIDs detached during preflight"
                    journal.record(mode, "failed", message, sorted(prior))
                    raise Refused(message)
                recheck_start(layout, incoming)
                runtimes = fresh
        except Refused as exc:
            if not dry_run:
                journal.audit(mode, "refused", str(exc))
            raise

        release = runtimes[outgoing]["process_pids"] if outgoing else []
        journal.record(mode, release_pids=release)
        try:
            if outgoing:
                deadline = time.monotonic() + STOP_TIMEOUT
                mac.change("bootout", outgoing, deadline)
                wait_for_stop(mac, outgoing, set(release), deadline)
                release = []
            if incoming:
                start(mac, incoming, timeout, outgoing)
        except (Refused, OSError) as exc:
            message = str(exc) if isinstance(exc, Refused) else "local I/O failure"
            journal.record(mode, "failed", message, release)
            raise
        journal.record(mode, "success")
        return f"{mode} verified"


def arguments(argv):
    parser = argparse.ArgumentParser(prog="tkcs-inferencectl", allow_abbrev=False)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("status", allow_abbrev=False).add_argument("--json", action="store_true")
    commands.add_parser("health")
    logs = commands.add_parser("logs")
    logs.add_argument("runtime", choices=RUNTIMES)
    mode = commands.add_parser("mode", allow_abbrev=False)
    mode.add_argument("mode", choices=MODES)
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--drained", action="store_true", help="confirm outgoing workload is drained")
    mode.add_argument("--recover", action="store_true", help="acknowledge an interrupted transition")
    mode.add_argument("--timeout", type=int, default=180, help="startup seconds (1-900)")
    args = parser.parse_args(argv)
    if args.command == "mode" and not 1 <= args.timeout <= 900:
        parser.error("--timeout must be 1-900 seconds")
    return args


def main(argv=None):
    args = arguments(argv)
    try:
        layout = Layout(worker_home())
        check_private(layout.current, directory=True)
        mac = Mac(layout)
        if args.command == "mode":
            print(transition(mac, args.mode, args.drained, args.dry_run, args.timeout, args.recover))
        elif args.command == "logs":
            job = layout.plist(args.runtime)
            for key in ("StandardOutPath", "StandardErrorPath"):
                print(output(["/usr/bin/tail", "-n", "100", job[key]]), end="")
        else:
            report = status(mac)
            if args.command == "status" and args.json:
                print(json.dumps(report, sort_keys=True))
            else:
                print(f"requested={report['requested_mode']} active={report['active_mode']} "
                      f"observed={report['observed_mode']} "
                      f"transition={report['transition_state']} healthy={report['healthy']}")
                for name, runtime in report["runtimes"].items():
                    print(f"{name}: {state_text(runtime['launchd_state'])} pid={runtime['pid']} "
                          f"endpoint={runtime['endpoint']} unmanaged={runtime['unmanaged_pids']}")
                for error in report["errors"]:
                    print(error)
            if args.command == "health" and not report["healthy"]:
                return 1
        return 0
    except (Refused, OSError) as exc:
        print(str(exc) if isinstance(exc, Refused) else "local I/O failure", file=sys.stderr)
        return 1
